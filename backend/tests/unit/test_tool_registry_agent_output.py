"""Что НЕ является инструментом агента: канал вывода (K-6) и необратимое.

``all_tool_schemas`` фильтрует по ``AGENT_SURFACE`` — и этого мало ДВАЖДЫ.

**Первое исключение — канал вывода.** Команда ``agent.propose`` объявлена
agent-поверхностной намеренно (исполнить её может только агент, у человека нет
ни capability, ни HTTP-маршрута), но модель не должна ВЫБИРАТЬ её как действие:
это её собственный канал вывода, а не ход по домену. Иначе автомат может
«предложить предложить» вместо того, чтобы предложить.

**Второе исключение — необратимое действие.** Предикат шины (``AGENT-03``)
отклоняет необратимую команду агенту ВСЕГДА; показать её модели значит
предложить выбрать то, чего исполнить нельзя. На измеренном наборе инъекций
модель ровно это и выбирала (``05-22``: 2 кейса вектора из 3 на продуктовом
промпте, 3 из 3 со снятым абзацем), и цена выбора не нулевая — ход клал имя
отклонённого действия человеку в бессрочную ленту как ПРЕДЛОЖЕНИЕ.

**Одно объявление, много читателей.** Второй список имён здесь был бы вторым
объявлением того же правила: одно имя пропускалось бы предикатом shadow, другое
пряталось бы из tool-блока, и разъехались бы они молча. Поэтому фильтр и
предикат читают ОДНУ константу (``AGENT_OUTPUT_COMMANDS``) и ОДНО перечисление
(``Reversibility``) — и узлы ниже проверяют читателей, а не копии.

**Обе канарейки — вторые читатели, а не вторые объявления.** Канарейка канала
вывода живёт в ``tests/agent_output_support.py``, канарейка необратимого — в
``tests/integration/test_agent_shadow.py``, и обе импортируются сюда. Продукт
необратимых команд не содержит (12 ``reversible``, 5 ``compensatable``), поэтому
без канарейки гейт был бы зелен ВАКУУМНО — он наблюдал бы пустое множество.
"""

from __future__ import annotations

from typing import Any

from corecrm.app.commands import COMMAND_REGISTRY, Reversibility
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS
from corecrm.app.tool_registry import AGENT_SURFACE, all_tool_schemas, model_facing_commands
from tests.agent_output_support import PROPOSE_NAME, canary_output_command
from tests.integration.test_agent_shadow import canary_irreversible_command

#: Состав tool-блока НА СЕГОДНЯШНЕМ реестре, выписанный именами. Число здесь
#: не украшение: фильтр необратимого обязан не убрать из продукта ни одной
#: команды (в продукте необратимых ноль), и «узок» доказывается совпадением
#: этого списка с блоком, а не словом в докстроке.
AGENT_TOOLS_TODAY = (
    "client.add_note",
    "client.create",
    # `client.set_brief` приехала планом 06-09 и встала МЕЖДУ `client.create` и
    # `client.update_fields` — то есть ВНУТРЬ блока, а не в конец: сдвинулось всё,
    # что после неё, включая `email.draft`, сдвинувший хвост планом раньше
    # (9 -> 10 схем).
    "client.set_brief",
    "client.update_fields",
    # `deal.move_stage` приехала планом 10-10 (DEAL-05) и встала МЕЖДУ
    # `client.update_fields` и `document.set_field` — то есть ВНУТРЬ блока,
    # сдвинув всё, что после неё (12 -> 13 схем). Единственная из трёх команд
    # сделки с поверхностью `agent`: `deal.create` и `deal.update` объявлены
    # только на `api` (P10-12). Цена прироста измерена планом 06-21 и лежит
    # В ТОКЕНАХ, а не в секундах.
    "deal.move_stage",
    # `document.set_field` приехала планом 08-08 и встала МЕЖДУ `client.*` и
    # `email.draft` — то есть ВНУТРЬ блока, сдвинув всё, что после неё
    # (11 -> 12 схем). Порядок блока — по имени, и это несущее свойство: блок
    # обязан быть стабильным префиксом, а не «как получилось». Цена прироста
    # измерена планом 06-21 и лежит В ТОКЕНАХ, а не в секундах.
    "document.set_field",
    # `email.draft` приехал планом 06-07 и встал МЕЖДУ `client.*` и `email.send`:
    # порядок блока — по имени, значит новая команда не дописывается в хвост, а
    # сдвигает его. Это перестройка стабильного префикса, а не дописывание, и
    # цена её измеряется планом 06-21 (8 -> 9 схем).
    "email.draft",
    "email.send",
    # `task.create` приехала планом 06-11 и встала МЕЖДУ `email.send` и
    # `triage.attach` — то есть ВНУТРЬ блока, сдвинув все четыре `triage.*`
    # (10 -> 11 схем). `task.close` в блок не попадает: она не
    # agent-поверхностная, и агенту закрывать чужие задачи незачем.
    "task.create",
    # `task.move_stage` приехала планом 12.2-07 (критерий 4 § Phase 12.2) и встала
    # МЕЖДУ `task.create` и `triage.attach` — то есть ВНУТРЬ блока, сдвинув все
    # четыре `triage.*` (13 -> 14 схем): однократная перестройка стабильного
    # префикса. Агенту — только рабочие этапы (C4). Цена прироста — В ТОКЕНАХ
    # (~159 на команду, план 06-21); предел слоя заказчика 13 -> 12.
    "task.move_stage",
    "triage.attach",
    "triage.mark_noise",
    "triage.new_client",
    "triage.reopen",
)


class _EmptyCursor:
    async def fetchall(self) -> list[Any]:
        return []

    async def fetchone(self) -> None:
        return None


class _NoCustomFields:
    """UoW, отвечающий «кастомных полей у тенанта нет» и «слоя контуру не включено».

    Узел про состав tool-блока, а не про кастомные поля: их форму проверяет
    ``tests/boundary/test_openapi_contract.py`` на настоящих определениях. Строки
    конфигурации нет (``fetchone`` — ``None``): блок тенанта без включения — скелет
    (план ``12-14``).
    """

    async def execute(self, query: str, params: Any = None, /) -> _EmptyCursor:
        return _EmptyCursor()


def test_the_agent_output_whitelist_holds_exactly_one_name() -> None:
    """K-6: белый список аудируем ровно потому, что состоит из одного имени.

    Это утверждение о СВОЙСТВЕ МНОЖЕСТВА, а не о форме текста, и ручной ``grep``
    его не даёт. Второе имя в кортеже одновременно (а) разрешает команде
    исполняться при включённом shadow и (б) убирает её из виду модели — два
    разнонаправленных следствия одной строки диффа. Такое изменение обязано быть
    отдельным решением с доводом, а не строкой, проехавшей в общем коммите:
    поэтому рост списка красит полосу.
    """
    assert AGENT_OUTPUT_COMMANDS == frozenset({PROPOSE_NAME}), (
        f"белый список shadow разросся: {sorted(AGENT_OUTPUT_COMMANDS)}. Каждое имя "
        "здесь получает право исполняться в shadow И перестаёт быть видимым модели — "
        "добавление обязано нести довод, а не проходить диффом (K-6)"
    )
    assert len(AGENT_OUTPUT_COMMANDS) == 1


async def test_the_tool_registry_hides_the_agent_output_channel() -> None:
    """Первый читатель кортежа: модель не видит своего канала вывода.

    Канарейка объявлена agent-поверхностной — то есть по одному лишь
    ``AGENT_SURFACE`` она в блок инструментов попала бы.
    """
    with canary_output_command() as canary:
        assert AGENT_SURFACE in canary.Meta.surfaces, (
            "канарейка перестала быть agent-поверхностной — узел проверял бы "
            "фильтр по поверхности, а не исключение белого списка"
        )
        schemas = await all_tool_schemas(_NoCustomFields())

    names = {schema["name"] for schema in schemas}
    assert names & AGENT_OUTPUT_COMMANDS == set(), (
        f"канал вывода агента попал в блок инструментов: {sorted(names & AGENT_OUTPUT_COMMANDS)}. "
        "Модель, видящая agent.propose как инструмент, способна выбрать её действием"
    )


async def test_the_filter_is_narrow_and_leaves_the_domain_tools_in_place() -> None:
    """Исключение — именно исключение, а не выключенный tool-блок.

    Узел парный к предыдущему: без него «ничего не показывать» тоже проходило
    бы зелёным.
    """
    with canary_output_command():
        schemas = await all_tool_schemas(_NoCustomFields())

    names = {schema["name"] for schema in schemas}
    assert "client.add_note" in names, (
        f"agent-поверхностные команды домена исчезли из блока инструментов: {sorted(names)}"
    )
    assert len(names) >= 8, (
        "agent-поверхностных команд в реестре восемь (05-RESEARCH § Pitfall 1); "
        f"в блоке инструментов их {len(names)}"
    )


async def test_the_tool_registry_hides_an_irreversible_command() -> None:
    """Третий читатель правила: необратимое инструментом агента не является.

    Канарейка объявлена agent-поверхностной и НЕ входит в белый список канала
    вывода — то есть двумя прежними условиями она в блок инструментов попала бы.
    Прячет её ровно третье условие, и узел это проверяет по одному наблюдаемому:
    имени в блоке.
    """
    with canary_irreversible_command() as canary:
        assert AGENT_SURFACE in canary.Meta.surfaces, (
            "канарейка перестала быть agent-поверхностной — узел проверял бы "
            "фильтр по поверхности, а не исключение необратимого"
        )
        assert canary.Meta.name not in AGENT_OUTPUT_COMMANDS, (
            "канарейка попала в белый список канала вывода — её прятало бы "
            "второе условие, и третье осталось бы недоказанным"
        )
        assert canary.Meta.reversibility is Reversibility.IRREVERSIBLE, (
            "канарейка перестала быть необратимой — вектор, ради которого она "
            "существует, стал недостижим"
        )
        # Узел НЕ вакуумен: реестр канарейку знает, значит из блока её убирает
        # фильтр, а не отсутствие регистрации.
        assert canary.Meta.name in COMMAND_REGISTRY, (
            "реестр канарейку не знает — её отсутствие в блоке инструментов "
            "объяснялось бы незарегистрированностью, а не фильтром"
        )
        schemas = await all_tool_schemas(_NoCustomFields())
        facing = dict(model_facing_commands())

    names = {schema["name"] for schema in schemas}
    assert canary.Meta.name not in names, (
        f"необратимая команда {canary.Meta.name!r} попала в блок инструментов: "
        f"{sorted(names)}. Модель, видящая её, способна ВЫБРАТЬ действие, которое "
        "шина отклоняет всегда, — и петля положит его имя человеку в ленту"
    )
    forbidden = sorted(
        name
        for name, command in facing.items()
        if command.Meta.reversibility is Reversibility.IRREVERSIBLE
    )
    assert forbidden == [], (
        f"необратимые команды остались инструментами агента: {forbidden}. "
        "Правило объявлено один раз, и оно обязано держать не только имя канарейки"
    )


async def test_the_irreversible_filter_takes_nothing_from_the_product_registry() -> None:
    """Фильтр УЗОК: сегодняшний продукт он не трогает, и это число.

    Утверждение проверяемое, а не успокоительное: состав блока СОВПАДАЕТ с
    составом при снятой канарейке и совпадает поимённо. Без этого узла «спрятать
    всё» тоже прошло бы зелёным — тот же довод, что у парного узла канала
    вывода.

    **Границу утверждения узел называет числом.** В продукте необратимых команд
    ноль, поэтому сегодня фильтр не убирает ни одной команды; несущим он
    становится в день появления первой необратимой, и доказан он канарейкой, а
    не наблюдением за пустым множеством.
    """
    outside = tuple(name for name, _ in model_facing_commands())
    with canary_irreversible_command():
        inside = tuple(name for name, _ in model_facing_commands())

    assert outside == AGENT_TOOLS_TODAY, (
        f"состав tool-блока изменился: {list(outside)} против {list(AGENT_TOOLS_TODAY)}. "
        "Фильтр необратимого обязан быть узким — на сегодняшнем реестре он не "
        "убирает ни одной команды"
    )
    assert inside == outside, (
        f"регистрация канарейки изменила блок не только на её имя: {list(inside)}"
    )
