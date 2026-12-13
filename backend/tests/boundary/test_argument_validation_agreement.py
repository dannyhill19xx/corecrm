"""Гейт согласия: настоящая pydantic-модель команды ↔ проверка формы полосы SC1.

**Почему гейт живёт в backend'е, а не в воркере.** Докстрока ``_grammar_safe``
(``worker/src/corecrm_worker/decision.py``, план 04-05) утверждает буквально:
«Грамматика отвечает за ФОРМУ вызова… ТОЧНУЮ длину полей держит
pydantic-валидация выбранной команды — второй рубеж, стоящий и без грамматики».
Верификация фазы 4 поймала, что в фазе этот рубеж **не вызывается ни разу**, то
есть утверждение живёт обещанием. Позвать его из полосы SC1 нельзя физически: у
воркера своя виртуальная среда, ``corecrm`` не объявлен его зависимостью, и
граница названа явно в ``backend/scripts/export_tool_schemas.py`` (схемы едут к
воркеру ДАННЫМИ, не кодом). Поэтому рубеж вызывается ТАМ, ГДЕ ОН ЖИВЁТ — здесь,
— а связь с полосой SC1 утверждается этим гейтом: модуль
``worker/tests/sc1_support.py`` грузится ``importlib``-ом по пути от корня
репозитория, ровно как ``test_tool_schema_fixture.py`` грузит генератор схем
(та же форма, обратное направление). Путь поиска модулей интерпретатора при
этом не пополняется — каталог чужого дерева в него не подсаживается.

**Что утверждается, а что НЕТ.** Утверждается ОДНО включение: на классах
нарушений, которые полоса SC1 объявляет своими, она **не слабее** рубежа — чему
отказала pydantic-модель, тому отказывает и ``schema_violations``. Обратное
включение («всё, что отвергает pydantic, отвергает и полоса») не утверждается
намеренно: у модели команды есть валидаторы за пределами JSON Schema — доменные
инварианты, право актора, существование записи, — и требовать их повторения от
проверки формы значило бы требовать второго ядра ровно там, где ценность в
одном.

Есть и обратная асимметрия, и она объявлена третьим вердиктом
:data:`BAND_STRICTER`, а не спрятана: после уплощения контракта (план 04-07,
решение владельца 2026-09-04, путь «а») схема инструмента говорит модели
``type: string`` там, где pydantic-модель по-прежнему ``str | None``. Явный
``null`` в аргументе полоса SC1 отвергает, рубеж — принимает. Это ЦЕНА
уплощения, названная вслух в докстроке ``tool_registry`` («отдать модели ``null``
явным аргументом больше нельзя; отсутствие ключа означает ровно то же самое»), и
строка таблицы делает её исполняемой: покраснеет и когда полоса перестанет
ловить ``null``, и когда рубеж вдруг перестанет его принимать.

**Почему таблица — ЯВНОЕ перечисление, а не генерация.** Сгенерированный
«неверный аргумент» рано или поздно окажется валидным (случайная строка длины
501 — нарушение, случайная строка длины 12 — нет; случайный uuid разбирается), и
гейт начнёт мигать. Мигающий гейт чинят отключением. Здесь каждая строка —
решение автора: команда, payload, класс нарушения и ожидаемый вердикт обеих
сторон.
"""

from __future__ import annotations

import functools
import importlib.util
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, Final, Literal, NamedTuple

import pytest
from pydantic import ValidationError

from corecrm.app.commands import Command, load_all
from corecrm.app.custom_fields import FIELD_TYPES, CustomFieldDef
from corecrm.app.tool_registry import AGENT_SURFACE, model_facing_commands, tool_schema_of

REPO = Path(__file__).resolve().parents[3]
SC1_SUPPORT = REPO / "worker" / "tests" / "sc1_support.py"

COMMANDS: Final[Mapping[str, type[Command]]] = load_all()

#: Идентификаторы-заглушки. Разные у разных сущностей намеренно: одинаковый uuid
#: во всех полях скрыл бы перепутанные местами аргументы.
CLIENT_ID: Final = "11111111-1111-4111-8111-111111111111"
MAIL_ID: Final = "22222222-2222-4222-8222-222222222222"

#: Вердикт строки: чего ждём от ОБЕИХ сторон.
#:
#: ``both-refuse``   — рубеж отказал И полоса отказала (полоса не слабее рубежа);
#: ``band-stricter`` — рубеж ПРИНЯЛ, полоса отказала (цена уплощения 04-07);
#: ``both-accept``   — контрольная строка: рубеж принял И полоса молчит.
BOTH_REFUSE: Final = "both-refuse"
BAND_STRICTER: Final = "band-stricter"
BOTH_ACCEPT: Final = "both-accept"

Verdict = Literal["both-refuse", "band-stricter", "both-accept"]


class Row(NamedTuple):
    """Одна строка таблицы согласия."""

    kind: str
    command: str
    payload: dict[str, Any]
    verdict: Verdict

    @property
    def node_id(self) -> str:
        """Имя узла: класс нарушения и команда, а не индекс в списке."""
        return f"{self.kind}|{self.command}"


#: Таблица классов нарушений. Каждый класс, который :func:`schema_violations`
#: объявляет своим, покрыт минимум одной строкой; команд — минимум три; узел
#: :func:`test_the_table_covers_enough_classes_and_commands` не даёт таблице
#: усохнуть молча.
ROWS: Final[tuple[Row, ...]] = (
    Row(
        kind="отсутствует-required",
        command="client.add_note",
        payload={"client_id": CLIENT_ID},
        verdict=BOTH_REFUSE,
    ),
    Row(
        kind="лишний-ключ-при-закрытом-объекте",
        command="client.add_note",
        payload={"client_id": CLIENT_ID, "body": "Созвон в пятницу", "foo": 1},
        verdict=BOTH_REFUSE,
    ),
    Row(
        kind="неверный-тип",
        command="client.create",
        payload={
            "client_id": CLIENT_ID,
            "legal_name": "ООО «Ромашка»",
            "short_name": "Ромашка",
            "inn": 5,
        },
        verdict=BOTH_REFUSE,
    ),
    Row(
        # Единственная строка, где полоса СТРОЖЕ рубежа. Подробности — в
        # докстроке модуля: уплощение 04-07 сняло `null` из контракта модели,
        # pydantic-модель команды при этом намеренно не тронута.
        kind="null-в-бывшем-nullable-поле",
        command="client.create",
        payload={
            "client_id": CLIENT_ID,
            "legal_name": "ООО «Ромашка»",
            "short_name": "Ромашка",
            "inn": None,
        },
        verdict=BAND_STRICTER,
    ),
    Row(
        kind="нарушен-format-uuid",
        command="client.create",
        payload={
            "client_id": CLIENT_ID,
            "legal_name": "ООО «Ромашка»",
            "short_name": "Ромашка",
            "responsible_user_id": "не-uuid",
        },
        verdict=BOTH_REFUSE,
    ),
    Row(
        kind="превышен-maxLength",
        command="triage.attach",
        payload={
            "mail_message_id": MAIL_ID,
            "client_id": CLIENT_ID,
            "new_contact_full_name": "и" * 501,
        },
        verdict=BOTH_REFUSE,
    ),
    Row(
        kind="нарушен-minLength",
        command="triage.attach",
        payload={
            "mail_message_id": MAIL_ID,
            "client_id": CLIENT_ID,
            "new_contact_full_name": "",
        },
        verdict=BOTH_REFUSE,
    ),
    Row(
        # Ради этого класса гейт и заводился. `client.add_note.body` несёт
        # maxLength 10000, а `_grammar_safe` (04-05) снимает из ГРАММАТИКИ всё
        # свыше GRAMMAR_MAX_REPETITIONS = 1999: парсер GBNF ревизии b9976 на
        # `{m,n}` с n=2000 объявляет грамматику мёртвой целиком. Значит длину
        # этого поля не держит никто, кроме рубежа, — и вот он её держит.
        kind="длина-снятая-из-грамматики",
        command="client.add_note",
        payload={"client_id": CLIENT_ID, "body": "я" * 10_001},
        verdict=BOTH_REFUSE,
    ),
    Row(
        kind="контроль-required-only",
        command="client.add_note",
        payload={"client_id": CLIENT_ID, "body": "Клиент просит счёт на оплату"},
        verdict=BOTH_ACCEPT,
    ),
    Row(
        kind="контроль-required-only",
        command="client.create",
        payload={
            "client_id": CLIENT_ID,
            "legal_name": "ООО «Ромашка»",
            "short_name": "Ромашка",
        },
        verdict=BOTH_ACCEPT,
    ),
    Row(
        kind="контроль-required-only",
        command="triage.attach",
        payload={"mail_message_id": MAIL_ID, "client_id": CLIENT_ID},
        verdict=BOTH_ACCEPT,
    ),
)

#: Определения кастомных полей тенанта — по одному на каждый из пяти типов
#: (D-09). Гейт замкнутости словаря обязан видеть и ЭТУ половину контракта:
#: ``enum`` и ``pattern`` приезжают к модели именно отсюда, данными из базы, а не
#: из статических схем команд. Проверять только статику значило бы стеречь ту
#: половину, которая меняется реже.
TENANT_FIELD_DEFS: Final[tuple[CustomFieldDef, ...]] = tuple(
    CustomFieldDef(
        id=index,
        entity="client",
        key=f"probe_{field_type}",
        label=f"Проба «{field_type}»",
        field_type=field_type,
        required=False,
        options={"max_length": 64, "values": ["один", "два"], "target_entity": "client"},
        default_value=None,
        position=index,
        agent_writable=True,
        archived_at=None,
    )
    for index, field_type in enumerate(FIELD_TYPES)
)


@functools.cache
def _sc1_support() -> ModuleType:
    """Модуль полосы SC1, загруженный ПО ПУТИ — без вставок в путь поиска модулей.

    Отсутствие файла — громкий отказ с путём, а не ``skip``: пропущенный гейт
    согласия неотличим от отсутствующего, а именно на нём держится утверждение
    «полоса SC1 не слабее рубежа».
    """
    assert SC1_SUPPORT.exists(), (
        f"нет {SC1_SUPPORT} — сверять полосу SC1 не с чем.\n"
        "Модуль заведён планом 04-08 и обязан оставаться автономным (только "
        "stdlib): его грузят по пути из ЧУЖОГО венва."
    )
    spec = importlib.util.spec_from_file_location("sc1_support", SC1_SUPPORT)
    assert spec is not None and spec.loader is not None, f"не загружается: {SC1_SUPPORT}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refusal(command: type[Command], payload: Mapping[str, Any]) -> str | None:
    """Отказ настоящего рубежа человеческой строкой; ``None`` — рубеж принял."""
    try:
        command.model_validate(dict(payload))
    except ValidationError as error:
        return "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        )
    return None


def _readable(payload: Mapping[str, Any]) -> str:
    """Payload для сообщения об отказе: длинные значения — длиной, а не телом."""

    def short(value: Any) -> Any:
        if isinstance(value, str) and len(value) > 40:
            return f"<строка длиной {len(value)}>"
        return value

    return repr({key: short(value) for key, value in payload.items()})


@pytest.mark.parametrize("row", ROWS, ids=[row.node_id for row in ROWS])
def test_the_sc1_band_agrees_with_the_second_line_of_validation(row: Row) -> None:
    """Полоса SC1 и pydantic-модель команды сходятся на объявленном классе.

    Обе стороны считаются ЗДЕСЬ, в одном узле, и обе печатаются при отказе:
    гейт, сообщающий «разошлось», но не показывающий, кто что сказал, чинят
    удалением.
    """
    command = COMMANDS.get(row.command)
    assert command is not None, f"команды {row.command} нет в реестре — таблица отстала от дерева"
    assert AGENT_SURFACE in command.Meta.surfaces, (
        f"{row.command} больше не отдана агенту — строка таблицы утратила предмет"
    )

    parameters = tool_schema_of(command)["parameters"]
    violations = _sc1_support().schema_violations(row.payload, parameters)
    refusal = _refusal(command, row.payload)
    seen = (
        f"\n  аргументы: {_readable(row.payload)}"
        f"\n  рубеж (pydantic): {refusal or 'ПРИНЯЛ'}"
        f"\n  полоса SC1: {violations or 'нарушений не нашла'}"
    )

    if row.verdict == BOTH_REFUSE:
        assert refusal is not None, (
            f"{row.command}: рубеж ПРИНЯЛ аргументы, объявленные нарушением класса "
            f"«{row.kind}». Либо модель команды ослабла, либо строка таблицы врёт про "
            f"класс — молча оставлять нельзя ни то, ни другое.{seen}"
        )
        assert violations, (
            f"{row.command}: полоса SC1 СЛАБЕЕ рубежа на классе «{row.kind}» — рубеж "
            f"отказал, а schema_violations вернула пустой список. Зелёный SC1 перестал "
            f"значить «валидный вызов по JSON-схеме».{seen}"
        )
    elif row.verdict == BAND_STRICTER:
        assert refusal is None, (
            f"{row.command}: рубеж ОТКАЗАЛ там, где строка объявляет асимметрию "
            f"«{row.kind}» (полоса строже рубежа). Модель команды изменилась — строку "
            f"надо перевести в «{BOTH_REFUSE}», а цену уплощения 04-07 перечитать.{seen}"
        )
        assert violations, (
            f"{row.command}: полоса SC1 приняла «{row.kind}», хотя контракт инструментов "
            f"уплощён и null в аргументе больше не допустим (04-07). Модель, приславшая "
            f"явный null, доехала бы до рубежа незамеченной.{seen}"
        )
    else:
        assert refusal is None, (
            f"{row.command}: контрольная строка «{row.kind}» отвергнута рубежом — "
            f"таблица кормит рубеж невалидными аргументами и доказывает не то, что "
            f"объявляет.{seen}"
        )
        assert violations == [], (
            f"{row.command}: полоса SC1 спуриозно строга — нашла нарушения там, где "
            f"рубеж принял. Строгость сверх рубежа отвергала бы законные вызовы "
            f"модели.{seen}"
        )


def test_the_table_covers_enough_classes_and_commands() -> None:
    """Усохшая таблица краснеет числом, а не остаётся зелёной на двух строках.

    Числа взяты из плана 04-09: семь классов нарушений, объявленных полосой SC1
    своими, три разные команды, три контрольные строки. Восьмой класс
    («длина-снятая-из-грамматики») добавлен сверх — он и есть повод гейта.
    """
    violations = {row.kind for row in ROWS if row.verdict != BOTH_ACCEPT}
    controls = [row for row in ROWS if row.verdict == BOTH_ACCEPT]
    commands = {row.command for row in ROWS}

    assert len(violations) >= 7, f"классов нарушений {len(violations)} < 7: {sorted(violations)}"
    assert len(controls) >= 3, f"контрольных строк {len(controls)} < 3"
    assert len(commands) >= 3, f"команд в таблице {len(commands)} < 3: {sorted(commands)}"
    assert {row.command for row in controls} == commands, (
        "контрольные строки обязаны покрыть КАЖДУЮ команду таблицы: иначе гейт "
        "доказывает строгость там, где не доказал отсутствия спуриозной строгости"
    )


def test_every_keyword_of_the_live_tool_contract_is_known_to_the_sc1_band() -> None:
    """Ключевые слова живого контракта инструментов ⊆ ``KNOWN_KEYWORDS`` полосы.

    Замкнутость словаря стережётся в БЫСТРОЙ полосе backend'а, а не в полосе
    SC1, которая исполняется раз в фазу против живого сервера: команда,
    отрастившая новое ключевое слово, обязана краснеть в тот же день, а не
    молча ослабить проверку, объявившую себя полной. Сам обход берётся у полосы
    (``schema_keywords``) — гейт со своей копией обхода доказывал бы
    работоспособность копии.
    """
    support = _sc1_support()
    unknown: dict[str, set[str]] = {}

    # Обход — по ЖИВОМУ контракту инструментов, то есть по одному объявлению
    # правила (`model_facing_commands`): agent-поверхность МИНУС канал вывода
    # агента (K-6). Переписанное здесь условие «просто agent-поверхность»
    # тянуло бы в проверку `agent.propose`, которой модель не видит вовсе, —
    # то есть гейт мерил бы не тот контракт, чьё имя носит.
    for name, command in model_facing_commands():
        for defs in ((), TENANT_FIELD_DEFS):
            parameters = tool_schema_of(command, defs)["parameters"]
            for keyword in support.schema_keywords(parameters) - support.KNOWN_KEYWORDS:
                unknown.setdefault(keyword, set()).add(name)

    assert not unknown, (
        "контракт инструментов отрастил ключевые слова, которых проверка полосы SC1 "
        "не знает:\n  "
        + "\n  ".join(
            f"{keyword}: {sorted(commands)}" for keyword, commands in sorted(unknown.items())
        )
        + "\n\nМолча они не пропускаются (schema_violations поднимет "
        "UnknownSchemaKeyword), но обнаружится это раз в фазу, на живом прогоне SC1. "
        "Лечится осознанно: расширить KNOWN_KEYWORDS в worker/tests/sc1_support.py "
        "вместе с кодом, который новое слово ИСПОЛНЯЕТ, и завести канарейку в "
        "worker/tests/test_sc1_support.py."
    )
