"""Гейт согласия: что описание команды ОБЕЩАЕТ модели ↔ что её схема ДОПУСКАЕТ.

**Предмет — дефект, проживший две фазы и найденный только живой моделью**
(спайк ``06-21``). Описание ``client.update_fields``, уезжающее в промпт, обещало
«адрес, телефон, название, ИНН, ответственный». Схема того же инструмента
подставляла в свойство ``fields`` вывод
``extensions_schema(defs, for_agent=True)`` (``app/custom_fields.py:205-224``), а
та строит ``properties`` **только из кастомных полей тенанта**: ключей ядра
карточки в ней не было ВОВСЕ. У тенанта без кастомных полей грамматика стадии B
допускала ровно одно значение — ``{}``. Модель выбрала верную команду, назвала
верную причину и прислала пустой аргумент, **потому что другого прислать не
могла**.

**Почему прибора не было и почему он выглядит именно так.** Обещание жило
русской прозой, схема — кодом, и связи между ними не существовало ни одной:
любой узел фазы, подающий ``fields`` руками, зелен при пустой схеме. Значит
прибор обязан читать ОБЕ стороны и сравнивать их множествами. Отсюда
конвенция, и она вводится здесь целиком:

    **поле, названное в описании команды, пишется своим КЛЮЧОМ, а подпись для
    человека и модели идёт следом в скобках** — ``legal_address (юридический
    адрес)``.

Ключ — то, что модель обязана произнести в аргументах; подпись — то, по чему
она узнаёт поле в русском тексте письма. Прозаическое «адрес» без ключа больше
не является обещанием: обещать поле можно только его именем, и это ровно то
свойство, которого недоставало.

**Почему равенство, а не включение.** Требование звучит как «названное ⊆
допущенное», и одного включения хватило бы против найденного дефекта. Но
одностороннее включение зелено на ПУСТОМ описании (∅ ⊆ чего угодно) — то есть
зелено ровно на том состоянии, из которого дефект и вырос. Обратная половина
(«схема допускает ключ, о котором описание молчит») — тот же разрыв, только
повёрнутый: закрытый объект ``fields`` есть весь выбор модели, и ключ, о
котором ей не сказали, она не назовёт. Урок ``06-16`` дословно: сузил признак —
проверь ОБЕ половины.

**Чем этот гейт не властен над самим собой** (случай 3 каталога холостых проб —
«проба и узел читают один источник»). Множество ключей схемы порождено
константой ``CORE_FIELDS``; если бы гейт сверял схему с той же константой,
опустошение константы двигало бы обе стороны разом и не красило бы ничего.
Второй, НЕЗАВИСИМЫЙ источник здесь — описание: оно написано руками и константы
не читает. Поэтому снятие ключа из ``CORE_FIELDS`` краснит гейт равенства, и
именно этим он переживает собственное изменение.

**Граница, названная прямо.** Гейт НЕ утверждает, что проза описания за
пределами пар ``ключ (подпись)`` ничего не обещает: «поправьте в базе» —
по-прежнему свободный текст, и никакой прибор не отличит в нём обещание от
пояснения. Утверждается меньшее и проверяемое: **обещание, произнесённое
ключом, схемой исполнимо, и каждый ключ закрытого объекта произнесён.**
"""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app import tool_registry
from corecrm.app.commands.client_update_fields import CORE_FIELDS
from corecrm.app.custom_fields import CustomFieldDef
from corecrm.app.tool_registry import (
    EXTENSIBLE_COMMANDS,
    model_facing_commands,
    tool_schema_of,
)

#: Конвенция именования поля в описании: КЛЮЧ, затем подпись в скобках.
#:
#: Негативный просмотр назад отсекает две вещи разом: имя соседней команды
#: (``client.add_note``) — у него перед хвостом стоит точка — и хвост любого
#: длинного идентификатора. Пробел перед скобкой обязателен: ``foo(`` — это
#: вызов функции в докстроке, а не обещание поля.
NAMED_FIELD_RE: Final = re.compile(r"(?<![\w.])([a-z][a-z0-9_]*) \(")

#: Определения кастомных полей тенанта: одно агенту доступное, одно — нет.
#: Обе половины нужны: первая доказывает, что ядро не вытесняется тенантом,
#: вторая — что ``agent_writable = false`` по-прежнему убирает поле у агента и
#: приход ядра этого рубежа не снял.
TENANT_FIELD_DEFS: Final[tuple[CustomFieldDef, ...]] = (
    CustomFieldDef(
        id=1,
        entity="client",
        key="stage_budget",
        label="Бюджет этапа",
        field_type="number",
        required=True,
        options={},
        default_value=None,
        position=0,
        agent_writable=True,
        archived_at=None,
    ),
    CustomFieldDef(
        id=2,
        entity="client",
        key="acceptance_owner",
        label="Кто принимает работы",
        field_type="reference",
        required=False,
        options={"target_entity": "client"},
        default_value=None,
        position=1,
        agent_writable=False,
        archived_at=None,
    ),
)


def named_fields(description: str) -> set[str]:
    """Ключи полей, НАЗВАННЫЕ описанием по конвенции ``ключ (подпись)``."""
    return set(NAMED_FIELD_RE.findall(description))


def _fields_of(schema: dict[str, Any]) -> dict[str, Any]:
    """Свойства закрытого объекта ``fields`` в схеме инструмента."""
    return dict(schema["parameters"]["properties"]["fields"].get("properties", {}))


def _declared_keys(schema: dict[str, Any]) -> set[str]:
    """Все ключи, которые схема инструмента допускает: верхний уровень и ``fields``.

    Обещание может быть произнесено и про аргумент команды (``subject``,
    ``body``), и про ключ внутри ``fields`` — гейт не должен требовать от автора
    описания знания о том, каким уровнем схемы выражено поле.
    """
    keys = set(schema["parameters"].get("properties", {}))
    for prop in schema["parameters"].get("properties", {}).values():
        if isinstance(prop, dict) and prop.get("type") == "object":
            keys |= set(prop.get("properties", {}))
    return keys


# ---------------------------------------------------------------------------
# Канарейка конвенции: гейт, не проверивший свой разбор, неотличим от слепого
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("новое значение поля — legal_address (юридический адрес).", {"legal_address"}),
        ("inn (ИНН), kpp (КПП)", {"inn", "kpp"}),
        # Имя соседней команды полем не является: перед хвостом стоит точка.
        ("это делает client.add_note (сосед по паре)", set()),
        # Русская подпись без ключа обещанием больше не считается.
        ("во входящем назван адрес (новый)", set()),
        # Вызов функции в тексте — не обещание: конвенция требует пробела.
        ("собирается extensions_schema(defs)", set()),
    ],
)
def test_the_naming_convention_is_parsed_and_the_gate_is_not_blind(
    text: str, expected: set[str]
) -> None:
    """Разбор описания читает РОВНО пары ``ключ (подпись)``.

    Канарейка стоит первой намеренно: гейт, чей разбор не проверен, зелен и
    когда описание пусто, и когда разбор сломан, — а различить эти два случая
    по зелени невозможно.
    """
    assert named_fields(text) == expected


# ---------------------------------------------------------------------------
# Сам гейт согласия
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("defs", [(), TENANT_FIELD_DEFS], ids=["без-полей-тенанта", "с-полями"])
def test_every_field_named_in_a_description_is_a_key_of_its_agent_schema(
    defs: Sequence[CustomFieldDef],
) -> None:
    """Названное описанием ⊆ допущенное схемой — по ВСЕМУ живому контракту.

    Обход идёт по одному объявлению правила «что является инструментом агента»
    (:func:`~corecrm.app.tool_registry.model_facing_commands`), а не по
    agent-поверхности: канал вывода агента модель не видит, и мерить его
    описание значило бы мерить не тот контракт.
    """
    broken: list[str] = []
    for name, command in model_facing_commands():
        schema = tool_schema_of(command, defs)
        missing = sorted(named_fields(schema["description"]) - _declared_keys(schema))
        if missing:
            broken.append(f"{name}: обещаны {missing}, схема их не допускает")

    assert broken == [], (
        "описание команды обещает модели поле, которого её схема не допускает, — "
        "грамматика стадии B такое значение отвергнет, и модель сделает "
        "единственное, что ей разрешено (замер 06-21: fields={}):\n  " + "\n  ".join(broken)
    )


def test_the_description_names_exactly_the_keys_the_fields_argument_declares() -> None:
    """Ключи закрытого объекта ``fields`` и ключи описания — ОДНО множество.

    Проверяется на тенанте БЕЗ кастомных полей: там объект ``fields`` состоит
    ровно из ядра карточки, то есть из того, что описание и обязано перечислить.
    Кастомные поля тенанта в описание не попадают и попасть не могут — они
    приезжают данными из базы, — поэтому равенство утверждается на статической
    половине контракта, а рост за счёт тенанта проверяет соседний узел.
    """
    for name in sorted(EXTENSIBLE_COMMANDS):
        command = dict(model_facing_commands())[name]
        schema = tool_schema_of(command, ())
        assert "fields" in schema["parameters"]["properties"], (
            f"{name}: команда объявлена расширяемой, а свойства fields у неё нет. "
            "Строка EXTENSIBLE_COMMANDS адресована не той команде — иначе узел "
            "падал бы KeyError, то есть говорил бы «сломалось», а не «что чинить» "
            "(найдено пробой срывом «вторая расширяемая команда»)"
        )
        named = named_fields(schema["description"])
        declared = set(_fields_of(schema))

        assert named, (
            f"{name}: описание не называет НИ ОДНОГО ключа. Гейт равенства зелен на "
            "двух пустых множествах — ровно то состояние, из которого вырос дефект "
            "06-21. Поле называется ключом с подписью в скобках: "
            "legal_address (юридический адрес)"
        )
        assert declared, (
            f"{name}: закрытый объект fields не объявляет ни одного ключа — "
            "additionalProperties=false плюс пустые properties означают, что "
            "грамматика допускает единственное значение {} (замер 06-21)"
        )
        assert named == declared, (
            f"{name}: описание и схема разошлись.\n"
            f"  обещано, но не допущено: {sorted(named - declared)}\n"
            f"  допущено, но не обещано: {sorted(declared - named)}\n"
            "Оба расхождения — один дефект, повёрнутый двумя сторонами: модель "
            "либо не может исполнить обещание, либо не знает о разрешённом ключе."
        )


def test_the_fields_argument_carries_every_core_key_of_the_card() -> None:
    """Ядро карточки — в агентской схеме ``fields``, а не только у API.

    Это и есть требование ``AGENT-19`` в его положительной половине: «агент
    заполняет дискретные поля карточки». До ``06-21`` схема собиралась одним
    ``extensions_schema(defs, for_agent=True)``
    (``app/custom_fields.py:205-224``), и ключей ядра в ней не было вовсе.
    """
    command = dict(model_facing_commands())["client.update_fields"]
    declared = _fields_of(tool_schema_of(command, ()))
    missing = [key for key in CORE_FIELDS if key not in declared]

    assert missing == [], (
        f"агентская схема client.update_fields не несёт ключей ядра {missing}. "
        "Адрес: app/tool_registry.py, подстановка свойства fields, и "
        "app/custom_fields.py:205-224, где properties строятся ТОЛЬКО из "
        "кастомных полей тенанта. У тенанта без кастомных полей грамматика "
        "стадии B допускает единственное значение — {}"
    )
    assert list(declared)[: len(CORE_FIELDS)] == list(CORE_FIELDS), (
        "порядок ключей ядра в схеме обязан совпадать с CORE_FIELDS и стоять "
        "первым: блок tool-схем — стабильный префикс (CLAUDE.md § 1), и поле, "
        "заведённое тенантом, не должно двигать ядро"
    )


def test_a_tenant_field_extends_the_promise_and_never_shrinks_it() -> None:
    """Кастомное поле тенанта ДОБАВЛЯЕТСЯ к ядру, а не заменяет его.

    Половина рубежа, снятая приходом ядра, была бы худшим исходом починки:
    ``agent_writable = false`` обязано убирать поле у агента по-прежнему.
    """
    command = dict(model_facing_commands())["client.update_fields"]
    declared = _fields_of(tool_schema_of(command, TENANT_FIELD_DEFS))

    assert set(CORE_FIELDS) <= set(declared), "поле тенанта вытеснило ядро карточки"
    assert "stage_budget" in declared, "кастомное поле тенанта пропало из схемы агента"
    assert "acceptance_owner" not in declared, (
        "поле с agent_writable=false отдано агенту: приход ядра снял чужой рубеж"
    )
    assert list(declared) == [*CORE_FIELDS, "stage_budget"], (
        f"порядок свойств нестабилен: {list(declared)}"
    )


def test_the_fields_argument_requires_nothing_because_the_update_is_partial() -> None:
    """У ``fields`` нет ``required``: правка частичная, обработчик сливает.

    ``update_client_fields`` берёт текущую строку и накладывает присланные
    ключи; ``validate_extensions`` обязательности не требует ни у одного.
    Требование в схеме заставило бы модель называть обязательное кастомное поле
    ПРИ КАЖДОЙ правке адреса — то есть придумывать значение, которого во
    входящем нет. Тот же класс, что и найденный ``06-21``: грамматика
    предписывает модели ответ, которого домен не требует.
    """
    command = dict(model_facing_commands())["client.update_fields"]
    fields = tool_schema_of(command, TENANT_FIELD_DEFS)["parameters"]["properties"]["fields"]

    assert any(field.required for field in TENANT_FIELD_DEFS), (
        "обстановка пуста: ни одно определение не объявлено обязательным, и узел зелен вакуумно"
    )
    assert "required" not in fields, (
        f"схема требует {fields.get('required')} при частичной правке карточки"
    )
    assert fields["additionalProperties"] is False, "рубеж закрытого объекта снят"


def test_every_extensible_command_brings_its_own_builder_of_the_fields_argument() -> None:
    """Вторая расширяемая команда не получает ключи ЧУЖОГО ядра молча.

    Сборщик схемы аргумента ``fields`` объявляет сама команда; реестр только
    зовёт его по имени. Строка, добавленная в ``EXTENSIBLE_COMMANDS`` без
    сборщика, обязана падать ГРОМКО — иначе ``contact.update_fields`` фазы 7
    получил бы шесть реквизитов юрлица и молча предложил бы их модели.
    """
    for name in sorted(EXTENSIBLE_COMMANDS):
        assert tool_registry.fields_property(name, ())["properties"], (
            f"{name}: сборщик аргумента fields вернул пустой объект"
        )

    with pytest.raises(ValueError, match="сборщик"):
        tool_registry.fields_property("contact.update_fields", ())


def test_the_registry_imports_no_command_module_at_module_level() -> None:
    """Отложенный импорт сборщика — НАЗВАННЫЙ цикл, а не стиль.

    ``app/bus.py`` импортирует ``tool_registry`` ради ``AGENT_SURFACE``, а модуль
    команды импортирует ``bus``; верхнеуровневый импорт модуля команды из реестра
    замкнул бы цикл и упал бы на первом же ``import corecrm.app.bus``. Свойство
    проверяется РАЗБОРОМ синтаксиса, а не поиском подстроки в тексте файла:
    гейт, красный на собственном объяснении, живёт недолго (уроки 06-05, 06-07).
    """
    source = Path(tool_registry.__file__).read_text(encoding="utf-8")
    offenders = [
        node.module
        for node in ast.parse(source).body
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith("corecrm.app.commands.")
        and node.module != "corecrm.app.commands.base"
    ]
    assert offenders == [], (
        f"реестр импортирует модуль команды на верхнем уровне: {offenders}. "
        "Цикл tool_registry -> команда -> bus -> tool_registry замкнётся на "
        "первом же импорте шины"
    )


# ---------------------------------------------------------------------------
# ВТОРОЙ ПРЕДМЕТ ТОГО ЖЕ ДОМА: обещание ДОКСТРОКИ ↔ механизм В КОДЕ (V-9)
#
# Дом утверждения «обещанное словом исполнимо кодом» уже здесь, и второй дом
# того же утверждения был бы ровно той ошибкой, которую фаза 9 запрещает.
# Меняется только НАБЛЮДАТЕЛЬ: выше читалось описание команды, уезжающее в
# промпт модели, здесь — докстрока, которую читает следующий инженер. Разрыв
# один и тот же: проза обещает механизм, которого нет, и от лжи в докстроке не
# краснеет НИЧЕГО.
#
# Предмет измерен, а не предположен. До плана `09-18` докстрока
# `run_stt_consumer` говорила «звонок, оставшийся в transcribing, подберёт
# перевыдача — она и есть watchdog этого процесса», а watchdog'а не было вовсе:
# `release_to_the_queue` стоял в ОДНОЙ ветке из пяти, и звонок, чей процесс
# убили, висел «Расшифровывается» навсегда. Это тот же класс дефекта, что
# скрывал `CR-01`.
# ---------------------------------------------------------------------------

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SRC_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm"

#: Наблюдаемые докстроки, названные АДРЕСОМ: файл и имя функции. Две, и обе
#: лгали до плана `09-18`.
OBSERVED_DOCSTRINGS: Final[tuple[tuple[Path, str], ...]] = (
    (SRC_ROOT / "adapters" / "stt_consumer.py", "run_stt_consumer"),
    (SRC_ROOT / "cli.py", "_transcribe_wait"),
)

#: Корпус механизмов: там, где обещанное обязано быть исполнимым.
MECHANISM_CORPUS: Final[tuple[Path, ...]] = (
    SRC_ROOT / "adapters" / "stt_consumer.py",
    SRC_ROOT / "app" / "telephony" / "recording.py",
)

#: **Таблица соответствий — ОДИН источник для обеих половин.** Слева слово, как
#: оно звучит в докстроке; справа имя, без которого обещание неисполнимо.
#: Добавление механизма — одна строка, и обе половины узнают о нём разом.
PROMISE_TO_MECHANISM: Final[tuple[tuple[str, str], ...]] = (
    ("watchdog", "release_stuck_transcription"),
    ("не теряется", "release_to_the_queue"),
    ("не подтверждается", "STILL_RUNNING"),
)


def docstrings_of(path: Path, names: Sequence[str]) -> dict[str, str]:
    """Докстроки НАЗВАННЫХ функций модуля — разбором синтаксиса.

    ``clean=False`` НЕСУЩЕЕ по тому же доводу, что в
    ``test_transcript_has_no_reliability_mark:160-194``: с умолчанием
    ``ast.get_docstring`` прогоняет строку через ``inspect.cleandoc``, а сырой
    текст нужен ровно такой, каким его читает человек.

    Поиском подстроки по файлу это делать НЕЛЬЗЯ: обещание, произнесённое в
    комментарии, обещанием не является — комментарий объясняет код тому, кто уже
    в него смотрит, а докстрока обещает тому, кто НЕ смотрит. Гейт обязан их
    различать, и канарейка ниже это проверяет.
    """
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    wanted = set(names)
    return {
        node.name: ast.get_docstring(node, clean=False) or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in wanted
    }


def declared_names(paths: Sequence[Path]) -> set[str]:
    """Имена, ОБЪЯВЛЁННЫЕ корпусом: функции, классы, члены перечислений, константы.

    Объявление, а не упоминание: импортированное имя механизмом этого корпуса не
    является, иначе достаточно было бы написать ``import`` — и обещание стало бы
    исполнимым на бумаге.
    """
    found: set[str] = set()
    for path in paths:
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                found.add(node.name)
            elif isinstance(node, ast.Assign):
                found |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                found.add(node.target.id)
    return found


def promises_without_mechanism(said: str, mechanisms: set[str]) -> list[str]:
    """Обещано словом — не исполнимо кодом."""
    return [
        f"{promise!r} ↔ {mechanism}"
        for promise, mechanism in PROMISE_TO_MECHANISM
        if promise in said and mechanism not in mechanisms
    ]


def mechanisms_without_promise(said: str, mechanisms: set[str]) -> list[str]:
    """Исполнимо кодом — не названо словом."""
    return [
        f"{promise!r} ↔ {mechanism}"
        for promise, mechanism in PROMISE_TO_MECHANISM
        if mechanism in mechanisms and promise not in said
    ]


def as_said(*docstrings: str) -> str:
    """Текст докстрок одной строкой: регистр снят, переносы схлопнуты.

    **Схлопывание пробелов НЕСУЩЕЕ, и найдено оно первым же прогоном.** Сегодняшняя
    докстрока ``_transcribe_wait`` переносит обещание через строку — «…НЕ\\n
    теряется…», — и прибор, ищущий подстроку в сыром тексте, объявил бы её
    непроизнесённой. Гейт, который замолкает от переноса строки, слеп: обещание,
    завёрнутое переформатированием, остаётся обещанием.
    """
    return " ".join(" ".join(text.split()) for text in docstrings).lower()


def what_the_docstrings_say() -> str:
    """Весь текст наблюдаемых докстрок одной строкой, в нижнем регистре."""
    parts: list[str] = []
    for path, name in OBSERVED_DOCSTRINGS:
        found = docstrings_of(path, [name])
        assert name in found, (
            f"функции {name!r} в {path.name} больше нет: наблюдаемая докстрока "
            "переехала, и гейт стал бы зелен ни на чём"
        )
        parts.append(found[name])
    return as_said(*parts)


def test_every_promise_of_a_transcription_docstring_has_its_mechanism() -> None:
    """**Первая половина: обещанное словом ⊆ исполнимое кодом.**

    До правки ``09-18`` падала на слове «watchdog»: докстрока обещала, что
    звонок, оставшийся в ``transcribing``, кто-то подберёт, а механизма возврата
    зависших в корпусе не существовало — ни одной строки.
    """
    said = what_the_docstrings_say()
    broken = promises_without_mechanism(said, declared_names(MECHANISM_CORPUS))

    assert broken == [], (
        "докстрока обещает механизм, которого в корпусе нет:\n  "
        + "\n  ".join(broken)
        + "\nОт лжи в докстроке не краснеет ничего — ровно этим классом дефекта "
        "жил CR-01. Либо снимите обещание, либо постройте механизм"
    )


def test_every_transcription_mechanism_is_named_by_at_least_one_docstring() -> None:
    """**Вторая половина: исполнимое кодом названо словом.**

    Тот же разрыв, повёрнутый: код, умеющий больше, чем обещает проза, — это
    механизм, которого следующий читатель не найдёт. Урок ``06-16`` дословно:
    сузил признак — проверь ОБЕ половины; одностороннее включение зелено на
    пустом описании (∅ ⊆ чего угодно), то есть на том самом состоянии, из
    которого дефект и вырастает.
    """
    said = what_the_docstrings_say()
    silent = mechanisms_without_promise(said, declared_names(MECHANISM_CORPUS))

    assert silent == [], (
        "механизм в корпусе есть, а ни одна наблюдаемая докстрока его не "
        "называет:\n  "
        + "\n  ".join(silent)
        + "\nТот, кто придёт чинить «звонок висит Расшифровывается», прочтёт "
        "докстроки и не узнает, что средство уже построено"
    )


def test_the_promise_gate_catches_both_gaps_and_never_reads_a_comment(tmp_path: Path) -> None:
    """**Канарейка обеих половин на синтетическом дереве.**

    Прибор, чей разбор не проверен, зелен и когда докстроки пусты, и когда
    разбор сломан, — а различить эти два случая по зелени невозможно. Здесь
    проверяются ТРИ свойства сразу, и третье — отдельное: слово, стоящее в
    КОММЕНТАРИИ рядом с докстрокой, обещанием не считается.
    """
    observed = tmp_path / "observed.py"
    observed.write_text(
        "def wait() -> None:\n"
        '    """Расшифровка НЕ\n'
        "    ТЕРЯЕТСЯ — обещание завёрнуто ПЕРЕНОСОМ строки намеренно.\n"
        '    """\n'
        "    # watchdog у процесса есть, но это КОММЕНТАРИЙ, а не обещание\n"
        "    return None\n",
        encoding="utf-8",
    )
    corpus = tmp_path / "corpus.py"
    corpus.write_text("STILL_RUNNING = 'still_running'\n", encoding="utf-8")

    said = as_said(*docstrings_of(observed, ["wait"]).values())
    mechanisms = declared_names([corpus])

    assert promises_without_mechanism(said, mechanisms) == [
        "'не теряется' ↔ release_to_the_queue"
    ], "обещание без механизма не поймано — первая половина слепа"

    assert mechanisms_without_promise(said, mechanisms) == [
        "'не подтверждается' ↔ STILL_RUNNING"
    ], "механизм без обещания не пойман — вторая половина слепа"

    both = promises_without_mechanism(said, mechanisms) + mechanisms_without_promise(
        said, mechanisms
    )
    assert not any("watchdog" in entry for entry in both), (
        "слово из КОММЕНТАРИЯ засчитано обещанием: гейт читает файл подстрокой, "
        "а не докстроку разбором, — и тогда достаточно написать обещание "
        "комментарием, чтобы прибор замолчал"
    )
