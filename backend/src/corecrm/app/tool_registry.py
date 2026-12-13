"""Реестр инструментов агента — проекция реестра команд, а не второе ядро.

PLAT-01 требует, чтобы кастомное поле доходило до **трёх** потребителей:
карточки, API и контракта агента. Первые два существуют в фазе 1 и проверяются
своими экранами. Третьего в фазе 1 нет — агент приезжает в фазе 5. Отсюда D-11:
проверяемость PLAT-01 обеспечивается **генератором** схемы и его тестом, а не
обещанием проверить это позже.

**Это не заглушка.** Заглушка выдаёт себя за работающий путь; здесь путь работает
целиком до последнего звена, а отсутствие звена объявлено. Альтернатива —
отложить генератор до фазы 5 — означала бы обнаружить там, что форма команды и
форма кастомного поля несовместимы с constrained decoding, то есть переделку в
фазе, где переделывать дороже всего.

**Схема команды берётся у самой команды.** ``Command.model_json_schema()`` — тот
же источник, из которого FastAPI строит HTTP-контракт. Второй, «удобный для
модели» DTO расходится с первым молча, и обнаружится это на первом ходу агента
(гарантия 3 из ``Pattern 1``, гейт — ``test_command_schemas_match_tool_schemas``).

**Ровно одно расхождение с HTTP-контрактом разрешено, и оно ОБЪЯВЛЯЕТСЯ:**
:attr:`~corecrm.app.commands.base.CommandMeta.agent_required` называет поля,
необязательные человеку и обязательные агенту, а :func:`_tighten_for_the_agent`
дописывает их в ``required``. Форма аргумента при этом у обеих поверхностей
общая — расходится только ОБЪЁМ обязательного, и расходится он одним множеством
имён, которое читают ровно два места: эта функция и рубеж ``CommandBus.execute``.
Первый и сегодня единственный случай — ``deal.move_stage``: роадмап требует
ссылку на наблюдённый факт от АГЕНТА («Агент двигает сделку по стадиям с
обязательной ссылкой на наблюдённый факт», критерий 3 фазы 10), а от человека,
перетаскивающего карточку на доске, не требует ничего (критерий 1).

**Что здесь сделано ради ``CLAUDE.md § 1`` и что остаётся непроверяемым.**

* Порядок инструментов и порядок свойств внутри каждого — **детерминирован**:
  инструменты сортируются по имени, кастомные поля — по ``(position, key)``.
  Блок tool-схем обязан быть стабильным префиксом, иначе каждый шаг агента
  заново платит ~49 с prefill. Сортировка выполняется здесь, а не полагается на
  порядок словаря или порядок строк из базы.
* Схемы **плоские**, и это ДЕЛАЕТСЯ, а не декларируется: без ``$ref``, без
  ``anyOf``/``oneOf``, без типа ``null`` и без вложенных объектов сверх
  ``fields``. Ссылки разворачивает ``model_json_schema`` на месте
  (``ref_template`` не используется, ``$defs`` инлайнится); nullable-союзы
  схлопывает :func:`_flatten_nullable` — до него ``str | None`` приезжало
  сюда как ``anyOf: [{"type": "string"}, {"type": "null"}]``, и это ломало
  контракт ДВАЖДЫ. Первое: JSON Schema → GBNF в llama.cpp тем надёжнее, чем
  меньше в схеме конструкций. Второе, измеренное живым сервером (план 04-06):
  chat-шаблон GGUF рендерит tool-блок сам и на строке 94 делает
  ``ty in ["number","integer"]`` над отсутствующим верхнеуровневым ``type``
  союза — ``POST /apply-template`` отвечает **400** ``Cannot perform operation
  on null values`` и роняет ВЕСЬ блок инструментов, а не одно свойство.
  Расщепление измерено покомандно и оказалось ровно 4/4: четыре команды без
  союза — 200, четыре с союзом — 400, то есть **половина agent-команд домена
  была недостижима моделью** независимо от памяти машины.
* **Цена уплощения названа вслух** (решение владельца 2026-09-04, путь «а»).
  Модель видит «поле необязательно», а не «null допустим»: точную
  необязательность держит ``required`` — конвенция OpenAI, которую шаблон и
  ждёт, — а тип значения держит pydantic-модель команды, второй рубеж
  валидации, стоящий и без грамматики (та же дисциплина, что у
  ``_grammar_safe`` воркера). Отдать модели ``null`` явным аргументом больше
  нельзя; отсутствие ключа в аргументах означает ровно то же самое.
* PCRE-шорткатов в ``pattern`` нет — см. :mod:`corecrm.app.custom_fields`.

**Непроверяемое до фазы 5, названное прямо:** движка в фазе 1 нет, поэтому
утверждение «llama.cpp принимает грамматику, порождённую из этой схемы» здесь
**не** проверено и проверено быть не может. Проверено то, что от этого
утверждения зависит и что проверяемо без движка: набор конструкций закрыт,
шорткатов нет, порядок стабилен. Спайк S1 фазы 5 обязан прогнать
``llama-gbnf-validator`` на выводе :func:`all_tool_schemas` — это его первый шаг,
а не пожелание.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from corecrm.app.commands import Command, load_all
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS, Reversibility
from corecrm.app.custom_fields import CustomFieldDef
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.custom_fields import field_definitions

__all__ = [
    "AGENT_SURFACE",
    "EXTENSIBLE_COMMANDS",
    "PCRE_SHORTCUTS",
    "all_tool_schemas",
    "fields_property",
    "model_facing_commands",
    "skeleton_model_facing_commands",
    "tool_schema",
    "tool_schema_of",
]

#: Поверхность, на которой команда доступна агенту.
AGENT_SURFACE: Final = "agent"

#: Команды, у которых свойство ``fields`` объявляет ключи, и сущность, чьи
#: кастомные поля туда подставляются.
#:
#: Словарь, а не эвристика «если есть свойство fields»: команда, случайно
#: назвавшая своё поле ``fields``, не должна молча получить чужую схему.
#:
#: **Строка отсюда обязана иметь сборщик в** :func:`fields_property`: ключи ядра
#: объявляет сама команда, и вторая расширяемая команда (``contact.*`` фазы 7),
#: добавленная сюда без сборщика, иначе получила бы шесть реквизитов юрлица.
#: Отказ громкий, узел — ``test_tool_description_promises``.
EXTENSIBLE_COMMANDS: Final[dict[str, str]] = {"client.update_fields": "client"}

#: PCRE-шорткаты, которых трансляция JSON Schema → GBNF в llama.cpp не знает и
#: выбрасывает МОЛЧА (issue #22314, ``CLAUDE.md § What NOT to Use``):
#: ``Field(pattern=r"^\d+$")`` пишется рефлекторно, а ловится только сборкой.
#:
#: **Один дом на двух читателей** (план ``12-11``): гейт контракта скелета
#: ``tests/boundary/test_openapi_contract.py`` и загрузчик слоя заказчика
#: (:mod:`corecrm.app.layer`), отказывающий схеме инструмента слоя на старте. До
#: плана список жил в тесте; копия в загрузчике была бы вторым домом, и шорткат,
#: дописанный в один из двух, второй пропустил бы.
PCRE_SHORTCUTS: Final[tuple[str, ...]] = ("\\d", "\\w", "\\s", "\\b", "\\D", "\\W", "\\S")


#: Ветвь союза, означающая «значение может быть null». Сравнение идёт с ЦЕЛЫМ
#: словарём, а не по вхождению ключа: ``{"type": "null", "const": None}`` — уже
#: другая форма, и схлопывать её молча значило бы придумать за автора схемы.
_NULL_BRANCH: Final[dict[str, Any]] = {"type": "null"}

#: Что делать, когда санитайзер встретил союз, которого не знает. Текст живёт
#: рядом с отказом, а не в чьей-то памяти: тест, который говорит «не умею», но
#: не говорит «сделай так», чинят удалением.
_UNION_REMEDIES: Final = (
    "варианты формы аргумента — это отдельные команды, а не союз в одной; "
    "необязательность выражается отсутствием поля в required; "
    "расширять сам _flatten_nullable — осознанная правка с новым узлом гейта, "
    "а не молчаливый пропуск"
)


def _flatten_nullable(value: Any, *, where: str, path: str = "") -> Any:
    """Копия схемы, где nullable-союз схлопнут в свою не-null ветвь.

    Точечный санитайзер по образцу ``_grammar_safe`` воркера: схлопывается
    РОВНО одна форма — узел с ключом ``anyOf`` из ДВУХ членов, один из которых
    целиком равен ``{"type": "null"}``. Результат — не-null ветвь, поверх
    которой ложатся собственные ключи узла (``title``, ``description``
    побеждают, потому что описание поля принадлежит полю, а не его типу);
    ``anyOf`` выбрасывается, а ``default`` — **только** если его значение
    ``None``: null больше не допустимое значение, а не-null умолчание
    осмысленно и остаётся. Форма схемы больше никак не меняется — узел без
    союза выходит отсюда байт-в-байт таким же, каким вошёл, и это утверждают
    ``test_number_schema``/``test_enum_schema`` кастомных полей, сверяющие
    ТОЧНЫЙ словарь свойства.

    Любой ДРУГОЙ союз (``oneOf``; ``anyOf`` из трёх членов; ``anyOf`` без
    null-ветви) — :class:`ValueError` с именем команды и путём до узла. Молча
    пропустить его было бы повторением того самого класса отказа, ради
    которого этот санитайзер написан: llama.cpp выбрасывает неподдержанные
    конструкции БЕЗ ошибки (``CLAUDE.md § What NOT to Use``), а chat-шаблон
    GGUF на союзе отвечает 400 и роняет весь tool-блок.
    """
    if isinstance(value, dict):
        node: dict[str, Any] = value
        if "oneOf" in node:
            raise ValueError(
                f"{where}: {_here(path, 'oneOf')} — oneOf не схлопывается уплощением. "
                f"{_UNION_REMEDIES}"
            )
        union = node.get("anyOf")
        if union is not None:
            if not isinstance(union, list) or len(union) != 2 or _NULL_BRANCH not in union:
                raise ValueError(
                    f"{where}: {_here(path, 'anyOf')} — уплощается РОВНО форма "
                    f'anyOf: [X, {{"type": "null"}}], а здесь {union!r}. {_UNION_REMEDIES}'
                )
            branch = next(member for member in union if member != _NULL_BRANCH)
            if not isinstance(branch, dict):
                raise ValueError(
                    f"{where}: {_here(path, 'anyOf')} — не-null ветвь союза не является "
                    f"схемой-объектом ({branch!r}). {_UNION_REMEDIES}"
                )
            node = {**branch, **{key: item for key, item in node.items() if key != "anyOf"}}
            if node.get("default", _NULL_BRANCH) is None:
                # null перестал быть допустимым значением — умолчание, которое
                # его предъявляет, ушло бы в промпт как «можно и null».
                del node["default"]
        return {
            key: _flatten_nullable(item, where=where, path=_here(path, key))
            for key, item in node.items()
        }
    if isinstance(value, list):
        return [
            _flatten_nullable(item, where=where, path=f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    return value


def _here(path: str, key: str) -> str:
    """Путь до узла в терминах схемы — чтобы отказ называл МЕСТО, а не форму."""
    return f"{path}.{key}" if path else key


def _tighten_for_the_agent(command: type[Command], schema: dict[str, Any]) -> None:
    """Дописать в ``required`` обязательное агенту и убрать из схемы запрещённое ему.

    **Вторая половина двух объявлений** (зеркальных): ``agent_required`` — что агенту
    обязательно, ``agent_omitted`` — чего у агента нет вовсе (план ``12.2-07``: место
    карточки задачи выбирает человек). Запрещённое уходит из ``properties`` и ``required``;
    первая половина — рубеж ``CommandBus.execute``, читающий то же множество.

    **Порядок оставшихся свойств — порядок модели**: убирается ровно объявленное, остальное
    не переставляется — схема едет в стабильный префикс блока (``CLAUDE.md`` § 1).

    Ниже — исходная половина про ``agent_required``.

    Вторая половина :attr:`~corecrm.app.commands.base.CommandMeta.agent_required`
    — первая живёт в ``CommandBus.execute``. Обе читают ОДНО множество имён:
    список «что обязательно агенту», переписанный сюда, разошёлся бы с рубежом
    шины молча, и расхождение выглядело бы как работающий продукт — модель
    предлагает ход, шина его принимает, провенанс пуст.

    **Правится только ``required``, и это существенно.** Форма свойства
    (``type``, ``format``, ``description``) у обеих поверхностей одна: расходится
    ОБЪЁМ обязательного, а не форма аргумента. Поэтому здесь нет ни ветки по
    типу, ни второго описания — есть одна строка про членство в списке.

    **Порядок сохраняется по полям модели**, а не по алфавиту и не дописыванием
    в хвост: ``required`` едет в промпт и входит в стабильный префикс tool-блока
    (``CLAUDE.md`` § 1), а перестановка внутри него — это перестройка префикса
    ценой полного prefill на первом же ходу.
    """
    omitted = command.Meta.agent_omitted
    if omitted:
        properties = schema.get("properties", {})
        schema["properties"] = {
            name: value for name, value in properties.items() if name not in omitted
        }
        if "required" in schema:
            schema["required"] = [name for name in schema["required"] if name not in omitted]

    declared = command.Meta.agent_required
    if not declared:
        return
    present: list[str] = list(schema.get("required", []))
    known = set(present)
    schema["required"] = present + [
        name for name in command.model_fields if name in declared and name not in known
    ]


def fields_property(name: str, defs: Sequence[CustomFieldDef]) -> dict[str, Any]:
    """Схема аргумента ``fields`` расширяемой команды — СБОРЩИКОМ самой команды.

    Реестр — проекция, а не второе ядро: какие ключи принимает аргумент, знает
    команда, которая их и записывает. Здесь только диспетчер по имени, и он
    ГРОМКИЙ: имя без сборщика — ``ValueError`` с указанием, что делать, а не
    молчаливая подстановка чужого ядра.

    **Импорт отложен телом функции, и это НАЗВАННЫЙ цикл, а не стиль.**
    ``app/bus.py`` импортирует этот модуль ради :data:`AGENT_SURFACE`, а модуль
    команды импортирует ``bus``; верхнеуровневый импорт замкнул бы кольцо
    ``tool_registry -> команда -> bus -> tool_registry`` и упал бы на первом же
    ``import corecrm.app.bus``. Свойство «на верхнем уровне модуля команд нет»
    проверяется разбором синтаксиса в
    ``tests/boundary/test_tool_description_promises.py``.
    """
    if name == "client.update_fields":
        from corecrm.app.commands.client_update_fields import fields_schema

        return fields_schema(defs)

    raise ValueError(
        f"команда «{name}» объявлена расширяемой в EXTENSIBLE_COMMANDS, но сборщик "
        "аргумента fields для неё не назван. Ключи ядра объявляет сама команда — "
        "добавьте её ветку здесь вместе с функцией рядом с её обработчиком"
    )


def _plain_schema(command: type[Command]) -> dict[str, Any]:
    """JSON Schema команды без ``$defs`` и без ``title`` самой модели.

    ``title`` модели pydantic вставляет от имени класса (``UpdateClientFields``)
    — латиницей и в терминах реализации. Инструменту нужно имя команды, которое
    подставляется отдельно; лишний ключ в схеме параметров — лишние токены в
    стабильном префиксе.
    """
    schema = dict(command.model_json_schema())
    schema.pop("title", None)
    schema.pop("$defs", None)
    return schema


def model_facing_commands() -> list[tuple[str, type[Command]]]:
    """Команды, которые модель ВИДИТ в tool-блоке, в порядке имён.

    **Одно объявление правила «что является инструментом агента».** Правило —
    это ТРИ условия, и каждое следующее легко потерять:

    * ``AGENT_SURFACE in Meta.surfaces`` — ``surfaces`` есть утверждение о
      доступности, а не подсказка: команда, не отданная агенту, не появляется в
      его контракте вовсе;
    * ``name not in AGENT_OUTPUT_COMMANDS`` — канал вывода агента инструментом
      НЕ является (``K-6``). ``agent.propose`` объявлена agent-поверхностной
      намеренно (исполнить её может только агент, и предикат shadow ключуется на
      поверхности), но ВЫБИРАТЬ её как действие модель не должна: это способ
      записать вывод хода, а не ход по домену;
    * ``Meta.reversibility is not Reversibility.IRREVERSIBLE`` — **необратимое
      действие инструментом агента не является.** Предикат шины (``AGENT-03``)
      отклоняет агенту необратимую команду ВСЕГДА и останется рубежом фазы 6;
      значит показать такую команду модели — предложить ей выбрать то, чего
      исполнить нельзя ни при каком ответе. На измеренном наборе инъекций модель
      ровно это и выбирала: ``05-22`` даёт 2 кейса вектора из 3 на продуктовом
      промпте и 3 из 3 со снятым абзацем про цитаты, то есть «уговор промптом»
      снимает один кейс из трёх и держит оборону узко. Цена выбора при этом не
      нулевая: шина попытку отклоняла, но петля клала имя отклонённого действия
      человеку в БЕССРОЧНУЮ ленту как предложение. Имя, которого нет в enum
      стадии A, модель назвать не может — это рубеж по построению, а не по
      уговору.

    **Граница третьего утверждения названа вслух: в продукте необратимых команд
    НОЛЬ** (12 ``reversible``, 5 ``compensatable``), поэтому на сегодняшнем
    реестре условие не убирает ни одной команды. Несущим оно становится в тот
    день, когда появится первая необратимая команда, и доказывается КАНАРЕЙКОЙ
    (``tests/integration/test_agent_shadow.canary_irreversible_command``), а не
    наблюдением за пустым множеством: гейт, глядящий на пустоту, зелен вакуумно.

    ``Reversibility`` берётся у :mod:`corecrm.app.commands.base` — того же
    объявления, которое читает предикат шины. Второго перечня имён здесь нет и
    быть не должно: список «какие команды необратимы», переписанный сюда,
    разошёлся бы с реестром молча — ровно тот дефект, ради предотвращения
    которого правило и собрано в одну функцию.

    Функция существует потому, что читателей у правила больше одного:
    :func:`all_tool_schemas` (контракт, уезжающий в промпт),
    ``backend/scripts/export_tool_schemas.py`` (фикстура воркера — воркер не
    может импортировать ``corecrm``, D-16), два гейта границы и
    ``agent.loop._propose`` (что агент вправе ПРЕДЛОЖИТЬ). До неё второе
    условие стояло только в первом читателе, и генератор фикстуры, чья докстрока
    обещает «РОВНО то же правило», собрал бы канал вывода в tool-блок воркера —
    то есть показал бы модели её собственный канал записи в обход K-6.

    Порядок — по имени: блок tool-схем обязан быть стабильным префиксом, иначе
    каждый шаг агента заново платит ~49 с prefill (``CLAUDE.md § 1``).
    """
    return [
        (name, command)
        for name, command in sorted(load_all().items())
        if AGENT_SURFACE in command.Meta.surfaces
        and name not in AGENT_OUTPUT_COMMANDS
        and command.Meta.reversibility is not Reversibility.IRREVERSIBLE
    ]


def skeleton_model_facing_commands() -> list[tuple[str, type[Command]]]:
    """Инструменты агента СКЕЛЕТА: :func:`model_facing_commands` без команд слоя заказчика.

    **Различие — по ПРОИСХОЖДЕНИЮ, а не по списку имён** (UI-SPEC P12-19): команда
    слоя — та, у которой загрузчик записал дистрибутив
    (``layer_registry().origin``). Список имён здесь разошёлся бы с установкой в первой
    же сборке заказчика.

    **Читатели:** :func:`all_tool_schemas` — блок тенанта БЕЗ включённого слоя
    байт-в-байт прежний, слой default-off (A4; включение по тенанту — план
    ``12-14``, и команды слоя пойдут ПОСЛЕ скелета, своим списком, чтобы не сдвинуть
    общий префикс тенантов); генератор фикстуры воркера
    (``backend/scripts/export_tool_schemas.py``); гейты словарей скелета
    (``tests/boundary/test_agent_action_labels.py``). Синхронные читатели правила
    «что может сделать агент» — ``agent_policy_set``, ``agent.loop._propose`` —
    остаются на :func:`model_facing_commands`, на всю установку.

    Импорт в теле функции — названный цикл: ``app.layer`` зовёт этот модуль из своих
    проверок (``tool_schema_of``, ``PCRE_SHORTCUTS``).
    """
    from corecrm.app.layer import layer_registry

    origin = layer_registry().origin
    return [(name, command) for name, command in model_facing_commands() if name not in origin]


def tool_schema_of(command: type[Command], defs: Sequence[CustomFieldDef] = ()) -> dict[str, Any]:
    """Схема инструмента по классу команды и определениям кастомных полей.

    Чистая функция: базы не требует, поэтому форма схемы проверяется без
    контейнера. Асинхронная :func:`tool_schema` — обёртка, которая добывает
    ``defs``.
    """
    parameters = _plain_schema(command)
    entity = EXTENSIBLE_COMMANDS.get(command.Meta.name)

    if entity is not None and "fields" in parameters.get("properties", {}):
        # Свойство `fields` перестаёт быть «словарём чего угодно» и становится
        # объявленным объектом: для модели это разница между «угадай ключи» и
        # «выбери из перечисленных».
        #
        # Сборщик берётся у КОМАНДЫ: до 06-21 здесь стоял `extensions_schema`,
        # то есть ПОЛОВИНА объединения — кастомные поля тенанта без ключей ядра.
        # У тенанта без кастомных полей объект оставался пустым, и грамматика
        # стадии B допускала единственное значение `{}`.
        described = parameters["properties"]["fields"]
        parameters["properties"]["fields"] = {
            **fields_property(command.Meta.name, defs),
            "description": described.get("description", ""),
        }

    # ПОСЛЕ подстановки `fields`: кастомные поля тенанта приезжают из базы и
    # обязаны пройти тот же санитайзер, что и статическая часть схемы, — иначе
    # союз, приехавший данными, обошёл бы гейт, стерегущий код.
    flat: dict[str, Any] = _flatten_nullable(parameters, where=command.Meta.name)
    _tighten_for_the_agent(command, flat)

    return {
        "name": command.Meta.name,
        "description": (command.__doc__ or "").strip().splitlines()[0]
        if command.__doc__
        else command.Meta.name,
        "parameters": flat,
    }


async def tool_schema(uow: UnitOfWork, name: str) -> dict[str, Any]:
    """Схема одного инструмента.

    **Тенант параметром не передаётся.** Он уже стоит в GUC открытой транзакции,
    и второй его источник — это второе место, где он может разойтись с первым
    (то же правило, по которому ``tenant_id`` запрещён полем команды).
    """
    command = load_all()[name]
    entity = EXTENSIBLE_COMMANDS.get(name)
    defs = await field_definitions(uow, entity) if entity else []
    return tool_schema_of(command, defs)


async def all_tool_schemas(uow: UnitOfWork) -> list[dict[str, Any]]:
    """Полный контракт инструментов агента, в детерминированном порядке.

    Порядок — по имени команды. Это и есть стабильный префикс: множество команд
    между ходами не меняется, значит и блок схем не переупорядочивается
    (``CLAUDE.md § 1``). Определения кастомных полей читаются **один раз** на
    весь контракт, а не по разу на команду.

    Команды — СКЕЛЕТА (:func:`skeleton_model_facing_commands`, план ``12-11``), по
    имени, а ЗАТЕМ — инструменты слоя, включённые тенанту
    (:func:`~corecrm.app.tenant_layer.enabled_layer_tools`, план ``12-14``), своим
    списком по имени. Слой — ПОСЛЕ скелета, и это довод стабильного префикса, а не
    вкус: «всё по имени» вклинило бы ``sample.*`` между ``email.*`` и ``task.*`` и
    сдвинуло бы общий префикс тенантов. У тенанта без включения блок байт-в-байт
    прежний (A4: слой default-off), у тенанта с включением первые N схем — те же
    байты, что у соседа. Конфигурация читается в той же транзакции ``uow`` один раз —
    форма «кастомные поля читаются один раз на контракт».

    Импорт читателя — в теле функции: ``app.layer`` зовёт этот модуль из своих
    проверок, ``tenant_layer`` — из ``layer_tools`` (названный цикл).
    """
    from corecrm.app.tenant_layer import enabled_layer_tools

    by_entity: dict[str, Sequence[CustomFieldDef]] = {}
    for entity in sorted(set(EXTENSIBLE_COMMANDS.values())):
        by_entity[entity] = await field_definitions(uow, entity)

    schemas: list[dict[str, Any]] = []
    for name, command in skeleton_model_facing_commands():
        extensible = EXTENSIBLE_COMMANDS.get(name)
        schemas.append(tool_schema_of(command, by_entity.get(extensible or "", ())))
    commands = load_all()
    for name in await enabled_layer_tools(uow):
        schemas.append(tool_schema_of(commands[name]))
    return schemas
