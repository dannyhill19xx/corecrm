"""Правила стадий воронки — арифметика, и она проверяется списком словарей.

Ни одного контейнера в файле нет и не будет: форма порядка и инвариант состава
проверяются на списках, а платить поднятием PostgreSQL за сложение единицы —
это ровно то, от чего отказался ``app/custom_fields.py:13-16`` («форма схемы —
арифметика, и проверять её на живом PostgreSQL значило бы платить контейнером за
то, что проверяется списком словарей»). Живая база в этом плане проверяет
ДРУГОЕ — тотальность порядка констрейнтом (``tests/integration/
test_pipeline_order.py``), и это другое утверждение.

Что именно ловится, по одному симптому на узел:

* **Обмен СОСЕДНИХ позиций посчитан неверно.** Кнопки «Выше»/«Ниже» Экрана 36
  порождают ровно транспозицию соседей и ничего больше; узел, написанный на
  обмене крайних строк четырёхэлементного списка, проверял бы операцию, которой
  на экране нет.
* **У крайней строки «двигать некуда» вернулось ОТКАЗОМ, а не пустым набором.**
  Кнопки у крайней строки на экране НЕТ вовсе (``10-UI-SPEC § Данные``,
  ``can_move_up``/``can_move_down``), значит пустой исход законен, и превращать
  его в исключение значило бы заставить обработчик ловить норму.
* **Название стадии прошло с переводом строки внутри.** Это не косметика:
  доступное имя кнопки Экрана 36 собирается как «Поднять стадию „{name}“», и
  управляющий символ внутри разрывает подпись, которую читает скринридер.
* **Последняя живая стадия убрана.** ``stages[]`` доски «пустым не бывает»
  (P10-16), и это инвариант ПО МНОЖЕСТВУ строк — ``CHECK`` его не выражает.
* **Модуль пошёл в инфраструктуру.** Канарейка разбирает исходник на импорты;
  у самой канарейки есть своя проба обеими половинами — читатель, ослепший на
  подсаженном ``import psycopg``, молча объявил бы чистым что угодно.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.deals.stages import (
    LAST_STAGE_STAYS,
    NAME_CONTROL_CHARACTER,
    NAME_EMPTY,
    NAME_TOO_LONG,
    STAGE_NAME_MAX,
    StageInvariantError,
    can_archive,
    receiving_stage_required,
    reorder,
    validate_name,
)

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/unit``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

STAGES_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "app" / "deals" / "stages.py"

#: Чего в чистом модуле быть не может. Имена ПОЛНЫЕ и сверяются префиксом:
#: ``from corecrm.adapters.uow import …`` обязан ловиться так же, как
#: ``import psycopg``, иначе запрет держался бы только на верхнем уровне пакета.
FORBIDDEN_IMPORTS: Final[frozenset[str]] = frozenset(
    {"psycopg", "pydantic", "corecrm.adapters", "corecrm.api"}
)

#: Четыре стадии с говорящими идентификаторами. Читаемые, а не случайные:
#: отказ узла обязан называть, КАКАЯ стадия встала не туда, — случайный UUID в
#: тексте отказа не отличим от другого случайного UUID.
STAGE_1: Final = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
STAGE_2: Final = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
STAGE_3: Final = uuid.UUID("00000000-0000-0000-0000-0000000000a3")
STAGE_4: Final = uuid.UUID("00000000-0000-0000-0000-0000000000a4")

FOUR: Final[tuple[uuid.UUID, ...]] = (STAGE_1, STAGE_2, STAGE_3, STAGE_4)


# ---------------------------------------------------------------------------
# Порядок: таблица случаев
# ---------------------------------------------------------------------------

#: Случаи перестановки. Список СЛОВАРЕЙ, а не кортежей: имя случая печатается в
#: идентификаторе узла, и «reorder_case3» в отчёте не сообщает, что сломалось.
REORDER_CASES: Final[list[dict[str, Any]]] = [
    {
        "case": "вверх у ВТОРОЙ — обмен ПЕРВОЙ и ВТОРОЙ",
        "positions": FOUR,
        "moved": STAGE_2,
        "direction": "up",
        "expected": ((STAGE_2, 1), (STAGE_1, 2), (STAGE_3, 3), (STAGE_4, 4)),
    },
    {
        "case": "вниз у ПЕРВОЙ — тот же обмен с другой стороны",
        "positions": FOUR,
        "moved": STAGE_1,
        "direction": "down",
        "expected": ((STAGE_2, 1), (STAGE_1, 2), (STAGE_3, 3), (STAGE_4, 4)),
    },
    {
        "case": "вниз у ПРЕДПОСЛЕДНЕЙ — обмен ПРЕДПОСЛЕДНЕЙ и ПОСЛЕДНЕЙ",
        "positions": FOUR,
        "moved": STAGE_3,
        "direction": "down",
        "expected": ((STAGE_1, 1), (STAGE_2, 2), (STAGE_4, 3), (STAGE_3, 4)),
    },
    {
        "case": "вверх у ПОСЛЕДНЕЙ — тот же обмен с другой стороны",
        "positions": FOUR,
        "moved": STAGE_4,
        "direction": "up",
        "expected": ((STAGE_1, 1), (STAGE_2, 2), (STAGE_4, 3), (STAGE_3, 4)),
    },
    {
        "case": "вверх у ПЕРВОЙ — двигать некуда, и это законный исход",
        "positions": FOUR,
        "moved": STAGE_1,
        "direction": "up",
        "expected": (),
    },
    {
        "case": "вниз у ПОСЛЕДНЕЙ — двигать некуда, и это законный исход",
        "positions": FOUR,
        "moved": STAGE_4,
        "direction": "down",
        "expected": (),
    },
    {
        "case": "единственная стадия, вверх — двигать некуда",
        "positions": (STAGE_1,),
        "moved": STAGE_1,
        "direction": "up",
        "expected": (),
    },
    {
        "case": "единственная стадия, вниз — двигать некуда",
        "positions": (STAGE_1,),
        "moved": STAGE_1,
        "direction": "down",
        "expected": (),
    },
    {
        "case": "две стадии — обмен соседних и он же обмен всего списка",
        "positions": (STAGE_1, STAGE_2),
        "moved": STAGE_2,
        "direction": "up",
        "expected": ((STAGE_2, 1), (STAGE_1, 2)),
    },
]


@pytest.mark.parametrize("case", REORDER_CASES, ids=lambda item: str(item["case"]))
def test_reorder_answers_the_declared_case(case: dict[str, Any]) -> None:
    """Перестановка считается списком идентификаторов и ничем больше."""
    got = reorder(case["positions"], case["moved"], case["direction"])
    assert got == case["expected"], f"{case['case']}: получено {got}, ожидалось {case['expected']}"


def test_reorder_returns_the_whole_set_and_not_the_pair() -> None:
    """Отдаётся ПОЛНЫЙ новый набор пар, а не «поменяй эти две».

    «Поменяй две» заставило бы команду знать, КАКИЕ именно две, и превратило бы
    перестановку в две операции — то есть в два действия и два отката (дословный
    довод ``triage_attach.py:9-15``). Полный набор едет одним
    ``UPDATE … from (values …)`` и даёт один обратный дифф.

    Утверждается и длина, и состав: длина зелена на наборе, где два
    идентификатора подменены одним и тем же.
    """
    got = reorder(FOUR, STAGE_2, "up")
    assert len(got) == len(FOUR), f"набор неполон: {got}"
    assert {stage for stage, _ in got} == set(FOUR), f"состав разошёлся со входом: {got}"
    assert [position for _, position in got] == [1, 2, 3, 4], (
        f"позиции обязаны быть плотными и начинаться с единицы: {got}"
    )


def test_reorder_refuses_a_stage_that_is_not_in_the_list() -> None:
    """Стадия не из списка — отказ, а не пустой кортеж.

    Пустой кортеж здесь означал бы «двигать некуда», то есть НОРМУ, и команда
    молча не сделала бы ничего на запрос, адресованный чужой воронке.
    """
    with pytest.raises(StageInvariantError):
        reorder(FOUR, uuid.uuid4(), "up")


def test_reorder_refuses_a_list_with_a_repeated_stage() -> None:
    """Повтор во входе — отказ: порядок на мультимножестве не определён."""
    with pytest.raises(StageInvariantError):
        reorder((STAGE_1, STAGE_2, STAGE_2), STAGE_1, "down")


# ---------------------------------------------------------------------------
# Название
# ---------------------------------------------------------------------------

#: Отвергаемые названия: значение → причина отказа. Причина сверяется ТЕКСТОМ, а
#: не фактом исключения: три разных дефекта с одним текстом «неверно» человеку
#: не сообщают, что править.
NAME_REJECTED: Final[list[dict[str, Any]]] = [
    {"case": "пустая строка", "value": "", "reason": NAME_EMPTY},
    {"case": "имя из одних пробелов", "value": "   ", "reason": NAME_EMPTY},
    {"case": "имя на 61 знак", "value": "я" * (STAGE_NAME_MAX + 1), "reason": NAME_TOO_LONG},
    {
        "case": "перевод строки внутри имени",
        "value": "Пере\nговоры",
        "reason": NAME_CONTROL_CHARACTER,
    },
    {
        "case": "табуляция внутри имени",
        "value": "Пере\tговоры",
        "reason": NAME_CONTROL_CHARACTER,
    },
]


@pytest.mark.parametrize("case", NAME_REJECTED, ids=lambda item: str(item["case"]))
def test_validate_name_rejects_with_the_declared_reason(case: dict[str, Any]) -> None:
    """Каждый отказ называет СВОЮ причину."""
    with pytest.raises(StageInvariantError) as raised:
        validate_name(case["value"])
    assert str(raised.value) == case["reason"], (
        f"{case['case']}: получено «{raised.value}», ожидалось «{case['reason']}»"
    )


#: Принимаемые названия: значение → что обязано вернуться.
NAME_ACCEPTED: Final[list[dict[str, Any]]] = [
    {"case": "пробелы по краям обрезаются", "value": "  Переговоры  ", "expected": "Переговоры"},
    {
        "case": "ровно предел — граница включительно",
        "value": "я" * STAGE_NAME_MAX,
        "expected": "я" * STAGE_NAME_MAX,
    },
    {
        "case": "предел считается ПОСЛЕ обрезки краёв",
        "value": "  " + "я" * STAGE_NAME_MAX + "  ",
        "expected": "я" * STAGE_NAME_MAX,
    },
    {
        "case": "внутренний пробел сохраняется",
        "value": "Первый контакт",
        "expected": "Первый контакт",
    },
]


@pytest.mark.parametrize("case", NAME_ACCEPTED, ids=lambda item: str(item["case"]))
def test_validate_name_accepts_and_normalises(case: dict[str, Any]) -> None:
    """Принятое возвращается ОБРЕЗАННЫМ — второй нормализации в обработчике нет."""
    assert validate_name(case["value"]) == case["expected"], case["case"]


def test_the_stage_has_no_machine_key() -> None:
    """У стадии НЕТ ``key``, и это названное отличие от кастомного поля.

    ``app/custom_fields.py`` держит ``KEY_PATTERN`` и сортирует по
    ``(position, key)``. Ключ там машинный и человеком не меняется, поэтому
    тай-брейк устойчив. У стадии есть только ``name``, который человек
    переименовывает: сортировка ``(position, name)`` меняла бы порядок колонок
    доски при переименовании. Тотальность порядка поэтому обеспечивается
    уникальностью позиции (ревизия ``0035``), а не тай-брейком.

    Узел утверждает ОТСУТСТВИЕ: имя, приехавшее в модуль «за компанию»,
    краснеет здесь, а не через план, когда на него обопрутся.
    """
    from corecrm.app.deals import stages

    assert not hasattr(stages, "KEY_PATTERN"), (
        "в модуле стадий появился KEY_PATTERN: у стадии нет машинного ключа, и "
        "тай-брейк по нему был бы копией чужого решения"
    )


# ---------------------------------------------------------------------------
# Инварианты состава
# ---------------------------------------------------------------------------


def test_the_last_live_stage_cannot_be_archived() -> None:
    """``can_archive(1) is False``, ``can_archive(2) is True`` (P10-16).

    ``is False`` / ``is True``, а не истинность: функция, вернувшая ``0``
    вместо ``False``, прошла бы утверждение на истинность и разошлась бы с
    контрактом ответа, который уезжает в JSON булевым.
    """
    assert can_archive(1) is False
    assert can_archive(2) is True
    assert can_archive(0) is False, (
        "у воронки без живых стадий убирать нечего: 0 — это не «тем более можно»"
    )
    assert LAST_STAGE_STAYS, "причина отказа обязана быть непустой строкой"


def test_a_non_empty_stage_requires_a_receiver() -> None:
    """Непустая стадия требует приёмника, пустая — нет (Экран 36).

    Обе половины проверяются порознь: узел, знающий только «требует», был бы
    зелёным у функции, которая требует ВСЕГДА, — а это диалог, который просит
    выбрать приёмник для пустой стадии.
    """
    assert receiving_stage_required(3) is True
    assert receiving_stage_required(1) is True
    assert receiving_stage_required(0) is False


# ---------------------------------------------------------------------------
# Канарейка чистоты
# ---------------------------------------------------------------------------


def imported_modules(source: str) -> set[str]:
    """Полные имена модулей, которые импортирует исходник.

    Разбор AST, а не греп: докстрока, называющая ``psycopg`` словом, красить
    гейт не имеет права — иначе гейт сначала сузят, потом выключат (два
    прецедента фазы 6). Относительные импорты (``level > 0``) пропускаются
    намеренно: внутри пакета ``deals`` инфраструктуры нет по построению, а
    ``.``-имя не разрешается без знания пакета.
    """
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def infrastructure_in(source: str) -> set[str]:
    """Запрещённые импорты исходника — сверка ПРЕФИКСОМ, а не равенством."""
    return {
        name
        for name in imported_modules(source)
        for forbidden in FORBIDDEN_IMPORTS
        if name == forbidden or name.startswith(f"{forbidden}.")
    }


def test_the_rules_module_is_pure() -> None:
    """Ни ``psycopg``, ни ``pydantic``, ни адаптеров, ни поверхностей.

    Утверждается РАЗБОРОМ ИСХОДНИКА, а не доверием к докстроке: модуль,
    объявивший себя чистым и импортирующий ``UnitOfWork``, читается как чистый
    ровно до первого прогона узлов без базы.
    """
    found = infrastructure_in(STAGES_SOURCE.read_text(encoding="utf-8"))
    assert found == set(), (
        f"чистый модуль правил пошёл в инфраструктуру: {sorted(found)}. Чтение "
        f"стадий живёт в app/queries/pipeline.py (план 10-05), SQL — там же"
    )


def test_the_purity_reader_is_not_blind() -> None:
    """Обе половины читателя: подсаженное ловится, законное проходит.

    Односторонняя проба слепа. Читатель, промахнувшийся мимо ``ast.Import``,
    вернул бы пустое множество и объявил бы чистым модуль с ``import psycopg``;
    читатель, ловящий по подстроке, покрасил бы законный ``from uuid import
    UUID``, и гейт «починили» бы сужением.
    """
    planted = "import psycopg\nfrom corecrm.adapters.uow import UnitOfWork\n"
    assert infrastructure_in(planted) == {"psycopg", "corecrm.adapters.uow"}, (
        "читатель не увидел подсаженные импорты — он больше ничего не стережёт"
    )

    lawful = "from collections.abc import Sequence\nfrom uuid import UUID\nimport re\n"
    assert infrastructure_in(lawful) == set(), (
        "читатель покрасил законные импорты stdlib: сужение, после которого гейт "
        "выключают, начинается именно так"
    )
