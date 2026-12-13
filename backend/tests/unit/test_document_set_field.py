"""``document.set_field``: значение без ссылки невозможно — в СХЕМЕ, а не в обработчике.

Предмет модуля — D-18 и его несущая половина: **отказ приходит от МОДЕЛИ**.
Разница с проверкой в обработчике наблюдаемая, а не стилистическая. Валидатор
модели уезжает в ``model_json_schema()``, то есть в HTTP-контракт И в tool-схему
агента (``tool_registry.tool_schema_of``); проверка в обработчике показала бы
модели схему, РАЗРЕШАЮЩУЮ поле без ссылки, и отказала бы уже после того, как
ход хода потратился на аргументы.

Отсюда форма узлов: они спрашивают СХЕМУ (``required``, ``enum``) и ТИП ОШИБКИ
(``missing`` против ``value_error``), а не только факт отказа. Узел «команда без
``span_id`` отвергнута» зелен и тогда, когда поле стало необязательным, а
отвергает его парный валидатор, — то есть ровно в состоянии, ради которого
проверка и написана.

БД здесь не участвует. Обработчик проверяется fake-UoW по образцу
``tests/unit/test_messenger_contract.py``: узлы читают ПОСЛЕДОВАТЕЛЬНОСТЬ
вызовов одного uow, то есть контракт цепочки, а не строки в таблицах (их
проверяет ``tests/integration/test_document_fields.py`` против настоящего
Postgres).

**Чего этот файл не доказывает.** Что SQL исполним: fake-UoW примет любую
строку, включая ту, на которой PostgreSQL упадёт. Что ``span_id not null``
стоит в схеме базы — это вторая половина D-18, и её утверждает интеграционный
модуль по ``information_schema.columns``. Объявление стоит здесь, а не в чьей-то
памяти, и проверяется узлом
:func:`test_the_module_declares_the_boundary_of_its_own_proof`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest
from pydantic import ValidationError

from corecrm.app.bus import SubjectNotFound
from corecrm.app.commands import load_all
from corecrm.app.commands.base import CommandRejected, FeedFacts, Reversibility
from corecrm.app.commands.document_set_field import (
    DOCUMENT_UNKNOWN,
    SPAN_NOT_OF_THIS_DOCUMENT,
    VALUE_AND_SOURCE_ARE_ONE_PAIR,
    SetDocumentField,
    set_document_field,
)
from corecrm.app.documents import fields as registry
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.domain.records import RecordClass

COMMAND_NAME: Final = "document.set_field"

TENANT = uuid.UUID(int=0x7E)
CLIENT = uuid.UUID(int=0xC1)
DOCUMENT = uuid.UUID(int=0xD0)
INTERACTION = uuid.UUID(int=0x1A)
SPAN = uuid.UUID(int=0x5A)

#: Страница ГЛУБЖЕ первой. Единица совпала бы со значением по умолчанию любой
#: реализации, которая «что-нибудь подставила», и узел на равенстве остался бы
#: зелёным.
PAGE: Final = 4


def _command(**overrides: Any) -> SetDocumentField:
    """Команда с вменяемыми умолчаниями; узел меняет только своё."""
    values: dict[str, Any] = {
        "client_id": ClientId(CLIENT),
        "document_id": DOCUMENT,
        "field_key": "contract_amount",
        "value": "2400000",
        "span_id": SPAN,
    }
    values.update(overrides)
    return SetDocumentField(**values)


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


@dataclass
class FakeUoW:
    """Записывает каждый вызов; отвечает ровно тем, что настроено узлом."""

    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    client_visible: bool = True
    document_of_client: bool = True
    span_of_document: bool = True

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append((flat, tuple(params or ())))
        if flat.startswith("select short_name from public.client"):
            return _Cursor(("Ветропарк",) if self.client_visible else None)
        if flat.startswith("select interaction_id, filename from app.document"):
            return _Cursor((str(INTERACTION), "Договор.pdf") if self.document_of_client else None)
        if flat.startswith("select page from public.content_span"):
            return _Cursor((PAGE,) if self.span_of_document else None)
        return _Cursor(None)

    def writes(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (query, params)
            for query, params in self.calls
            if query.startswith(("insert", "update", "delete"))
        ]


@dataclass(frozen=True, slots=True)
class _Ctx:
    """Ровно то, что обработчик берёт у контекста, и ничего сверх."""

    actor: Actor
    uow: FakeUoW
    action_id: int = 1


def _ctx(uow: FakeUoW) -> Any:
    return _Ctx(
        actor=Actor(
            kind="human",
            id=UserId(uuid.UUID(int=0xAA)),
            tenant=TenantId(TENANT),
            capabilities=frozenset(),
        ),
        uow=uow,
    )


# ---------------------------------------------------------------------------
# D-18: отказ приходит от МОДЕЛИ, и он виден в схеме
# ---------------------------------------------------------------------------


def test_the_schema_of_the_command_requires_the_source_of_the_value() -> None:
    """``span_id`` стоит в ``required`` схемы команды — то есть в OpenAPI."""
    schema = SetDocumentField.model_json_schema()
    assert "span_id" in schema["required"], (
        "span_id перестал быть обязательным в схеме команды: HTTP-контракт "
        "теперь принимает значение без ссылки на источник (D-18)"
    )


def test_the_tool_schema_of_the_agent_requires_the_source_too() -> None:
    """То же утверждение на ВТОРОЙ поверхности — там, где его читает модель.

    Отдельный узел, а не следствие предыдущего: схема инструмента проходит через
    ``_plain_schema`` и ``_flatten_nullable``, и оба умеют менять форму. Проверка
    одной поверхности оставила бы вторую без прибора — ровно тот дефект, ради
    которого ``tool_schema_of`` сверяется с контрактом FastAPI отдельным гейтом.
    """
    schema = tool_schema_of(SetDocumentField)
    assert "span_id" in schema["parameters"]["required"], (
        "tool-схема агента перестала требовать ссылку: модель получила контракт, "
        "разрешающий записать факт без источника"
    )


def test_the_refusal_of_a_missing_source_is_a_missing_field_and_not_a_pair_error() -> None:
    """Отказ приходит ТИПОМ ``missing``, а не прозой парного валидатора.

    Это и есть различитель «проверка живёт в схеме» против «проверка живёт в
    валидаторе». Узел, утверждающий только факт отказа, остался бы зелёным и
    тогда, когда поле стало необязательным: парный валидатор отверг бы команду
    всё равно — но схема к этому моменту УЖЕ пообещала бы модели, что ссылку
    можно не давать.
    """
    with pytest.raises(ValidationError) as refusal:
        SetDocumentField(
            client_id=ClientId(CLIENT),
            document_id=DOCUMENT,
            field_key="contract_amount",
            value="2400000",
        )  # type: ignore[call-arg]
    kinds = {(error["type"], error["loc"]) for error in refusal.value.errors()}
    assert ("missing", ("span_id",)) in kinds, (
        f"отказ пришёл не как отсутствие обязательного поля, а как {kinds}. "
        "Значит проверка переехала из схемы в валидатор, и tool-схема агента "
        "больше не требует ссылку"
    )


def test_a_source_without_a_value_is_refused_by_the_pair_validator() -> None:
    """Вторая половина пары: пробельное значение — это отсутствие значения.

    ``min_length=1`` ловит пустую строку и НЕ ловит пробел: строка из одного
    пробела длиннее нуля. Ссылка при этом есть, и без валидатора на полке встала
    бы строка «Сумма договора» с пустым местом под ней — то есть ровно «поле
    есть, но пустое», запрещённое ``P8-19``.
    """
    with pytest.raises(ValidationError) as refusal:
        _command(value="   ")
    assert VALUE_AND_SOURCE_ARE_ONE_PAIR in str(refusal.value)


# ---------------------------------------------------------------------------
# Закрытый перечень ключей — ТИПОМ, а не проверкой в обработчике
# ---------------------------------------------------------------------------


def test_an_unknown_field_key_is_refused_and_the_refusal_names_its_kind() -> None:
    """Неизвестный ключ — отказ МОДЕЛИ вида ``literal_error``, а не строка в базе."""
    with pytest.raises(ValidationError) as refusal:
        _command(field_key="revenue_forecast")
    kinds = {(error["type"], error["loc"]) for error in refusal.value.errors()}
    assert ("literal_error", ("field_key",)) in kinds, (
        f"ключ вне реестра отвергнут не перечислением, а {kinds}: значит модель "
        "видит в схеме свободную строку и узнает об отказе только после хода"
    )


def test_the_closed_set_of_keys_reaches_the_tool_schema_as_an_enum() -> None:
    """Перечень приезжает модели ``enum``'ом — рубеж по ПОСТРОЕНИЮ, а не по уговору.

    ``CLAUDE.md § 1`` дословно: имя, которого нет в enum стадии A, модель
    назвать не может. Здесь то же самое на стадии B: ключ поля выбирается из
    перечисления, а не пишется свободным текстом.
    """
    parameters = tool_schema_of(SetDocumentField)["parameters"]
    assert parameters["properties"]["field_key"]["enum"] == list(registry.FIELD_KEYS)


def test_the_command_is_offered_to_the_model_at_all() -> None:
    """Команда стоит в tool-блоке. Без этого узла все утверждения выше вакуумны."""
    assert COMMAND_NAME in {name for name, _ in model_facing_commands()}


# ---------------------------------------------------------------------------
# Декларация: derived ЯВНО, обе поверхности, откатываемость
# ---------------------------------------------------------------------------


def test_the_record_class_is_derived_and_it_is_declared_out_loud() -> None:
    """Ш-7: умолчание ``observed`` работает в ОПАСНУЮ сторону.

    Вывод модели, записанный молча, прочитается как наблюдённый факт. Узел
    смотрит на ЗНАЧЕНИЕ, а не на наличие параметра: значение — это то, что
    доедет до колонки ``record_class`` и до рельса строки.
    """
    assert SetDocumentField.Meta.feed.record_class is RecordClass.DERIVED


def test_the_feed_row_of_the_field_carries_no_source_address() -> None:
    """``source_kind`` остался ``action``, значит адреса у строки нет и быть не может.

    Проверяется ВИД, а не отсутствие поля: заполненный ``source_id`` у действия
    немедленно сделал бы его фрагменты разрешимыми по ``?span=`` — ровно тот
    дефект, который ``base.FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS`` объявляет
    вслух.
    """
    assert SetDocumentField.Meta.feed.source_kind == "action"


def test_both_surfaces_are_declared_and_the_command_is_reversible() -> None:
    """D-20: человек и агент пишут поле ОДНИМ путём, и путь откатываем."""
    assert SetDocumentField.Meta.surfaces == frozenset({"api", "agent"})
    assert SetDocumentField.Meta.reversibility is Reversibility.REVERSIBLE
    assert SetDocumentField.Meta.idempotency == "required"


def test_the_command_is_in_the_registry_under_its_name() -> None:
    assert load_all()[COMMAND_NAME] is SetDocumentField


# ---------------------------------------------------------------------------
# Обработчик: три проверки провенанса в объявленном порядке
# ---------------------------------------------------------------------------


async def test_an_invisible_client_is_a_subject_that_does_not_exist() -> None:
    """Сначала видимость: иначе отказ рассказал бы о существовании чужой карточки."""
    uow = FakeUoW(client_visible=False)
    with pytest.raises(SubjectNotFound):
        await set_document_field(_command(), _ctx(uow))
    assert uow.writes() == [], "отказ по видимости оставил запись"


async def test_a_document_of_another_client_is_refused() -> None:
    """Документ чужой карточки того же тенанта виден по RLS — и отвергается здесь."""
    uow = FakeUoW(document_of_client=False)
    with pytest.raises(CommandRejected) as refusal:
        await set_document_field(_command(), _ctx(uow))
    assert str(refusal.value) == DOCUMENT_UNKNOWN
    assert uow.writes() == []


async def test_a_span_that_belongs_to_another_document_is_refused() -> None:
    """Ссылка мимо названного документа ломает ровно то, ради чего ссылка есть.

    Один узел на ОБЕ подмены — чужой документ и письмо: предикат у них один
    (``source_kind = 'document'`` И ``source_id`` названного документа), и
    fake-UoW отвечает на него одним «строки нет». Что предикат называет ОБА
    условия, утверждает узел ниже, читающий текст запроса.
    """
    uow = FakeUoW(span_of_document=False)
    with pytest.raises(CommandRejected) as refusal:
        await set_document_field(_command(), _ctx(uow))
    assert str(refusal.value) == SPAN_NOT_OF_THIS_DOCUMENT
    assert uow.writes() == []


async def test_the_span_predicate_names_the_kind_and_the_document_and_the_page() -> None:
    """Три условия в одном предикате — прочитаны в ТЕКСТЕ запроса.

    Узел на исходе (`строки нет`) не различает предикат из трёх условий и
    предикат из одного: fake-UoW ответит «нет» на любой. Поэтому условия
    утверждаются текстом — так же, как гейт фрагментов утверждает литерал
    ``'document'`` разбором исходника.
    """
    uow = FakeUoW()
    await set_document_field(_command(), _ctx(uow))
    span_query = next(
        query for query, _ in uow.calls if query.startswith("select page from public.content_span")
    )
    assert "source_kind = 'document'" in span_query
    assert "source_id = %s" in span_query
    assert "page is not null" in span_query


async def test_the_page_comes_from_the_span_and_not_from_the_caller() -> None:
    """Страница НЕ поле команды: второй дом одного числа соврал бы провенансом.

    Проверяется значением: в записанную строку уехала страница, которую вернул
    спан. Реализация, взявшая число у вызывающего, прошла бы проверку «страница
    не пуста» и увела бы человека на другую страницу того же договора.
    """
    uow = FakeUoW()
    await set_document_field(_command(), _ctx(uow))
    assert "page" not in SetDocumentField.model_fields, (
        "у команды появилось поле page — это второй дом числа, которое уже "
        "лежит у спана, и разойтись они могут молча"
    )
    _, params = uow.writes()[0]
    assert params[-1] == PAGE


async def test_one_write_and_it_replaces_the_previous_value() -> None:
    """Одна запись, ``on conflict`` по ключу поля: у клиента ОДНО значение (D-72).

    Накопление версий дало бы полку, на которой «Сумма договора» стоит трижды.
    История значения при этом не теряется — её держат ``app.action_log`` и
    ``audit.change_log``, и обе спрашиваются лентой.
    """
    uow = FakeUoW()
    await set_document_field(_command(), _ctx(uow))
    writes = uow.writes()
    assert len(writes) == 1, f"обработчик написал не одну строку: {writes}"
    query, params = writes[0]
    assert "on conflict (tenant_id, client_id, field_key) do update" in query
    assert str(TENANT) in params, "тенант не приехал параметром из актора"


async def test_the_stored_value_is_canonical_and_not_the_shape_of_the_display() -> None:
    """Хранится ``2400000``, а не «2 400 000 ₽»: по показу нельзя ни сравнить, ни считать."""
    uow = FakeUoW()
    await set_document_field(_command(value="2 400 000".replace(" ", "")), _ctx(uow))
    _, params = uow.writes()[0]
    assert "2400000" in params


async def test_the_handler_returns_facts_without_the_value_itself() -> None:
    """Проза модели не уезжает в БЕССРОЧНУЮ ленту второй копией.

    Значение целиком лежит в ``app.action_log.params``; вторая его копия в
    ленте была бы вторым домом одной прозы — дословный довод
    ``client_set_brief``.
    """
    uow = FakeUoW()
    facts = await set_document_field(_command(), _ctx(uow))
    assert isinstance(facts, FeedFacts)
    assert facts.source_id is None, "у строки вида action адреса быть не может"
    assert "2400000" not in str(facts.payload)
    assert facts.payload is not None and facts.payload["field_key"] == "contract_amount"


# ---------------------------------------------------------------------------
# Реестр определений: подписи, порядок, форма значения
# ---------------------------------------------------------------------------


def test_the_registry_agrees_with_its_closed_type_at_import_time() -> None:
    """Перечень и определения — два объявления одного множества, сверенные ПРИ ИМПОРТЕ.

    Узел проверяет не согласие (его обеспечил импорт), а ФАКТ сверки: снятый
    ``_agreed`` оставил бы оба списка в дереве, и разошлись бы они молча.
    """
    assert registry.FIELD_KEYS == tuple(item.key for item in registry.DEFINITIONS)
    with pytest.raises(RuntimeError) as refusal:
        registry._agreed(("a", "b"), ("a",), "проба")
    assert "лишние" in str(refusal.value)


def test_the_order_of_the_rail_is_the_order_of_the_definitions() -> None:
    """Порядок строк — порядок кортежа. Второго мнения о порядке в продукте нет."""
    assert [registry.POSITION[item.key] for item in registry.DEFINITIONS] == [
        0,
        1,
        2,
    ]


@pytest.mark.parametrize(
    ("key", "stored", "shown"),
    [
        ("contract_amount", "2400000", "2 400 000 ₽"),
        ("contract_amount", "2400000.5", "2 400 000,50 ₽"),
        ("contract_deadline", "2025-12-31", "31.12.2025"),
        ("contract_parties", "ООО «Ветропарк» — ООО «Северэнергомонтаж»", None),
    ],
)
def test_the_display_form_is_built_by_the_server(key: str, stored: str, shown: str | None) -> None:
    """Формат живёт рядом с типом, который его выбирает. Один дом на продукт."""
    assert registry.format_value(key, stored) == (stored if shown is None else shown)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("contract_amount", "около двух миллионов"),
        ("contract_amount", "2 400 000 ₽"),
        ("contract_amount", "-1"),
        ("contract_amount", "inf"),
        ("contract_amount", "2.4e6"),
        ("contract_deadline", "31.12.2025"),
        ("contract_deadline", "20251231"),
        ("contract_deadline", "2025-12-31T00:00:00"),
        ("contract_deadline", "когда-нибудь"),
    ],
)
def test_a_value_whose_shape_misses_its_kind_is_refused_at_write(key: str, value: str) -> None:
    """Форма проверяется ПРИ ЗАПИСИ, иначе решать пришлось бы выдаче.

    Полка, собирая строку, обязана была бы выбрать между «показать как есть»
    (соврав про тип), «показать прочерк» (соврав про наличие) и падением
    (унеся полку целиком — измерено планом ``07-15``). Проверка на входе
    оставляет чтению ровно одно поведение.
    """
    with pytest.raises(ValidationError):
        _command(field_key=key, value=value)


def test_the_labels_of_the_registry_are_industry_words_and_not_a_vocabulary() -> None:
    """D-24: подпись общеотраслевая. Непустота — предпосылка, а не проверка.

    Полноту сторожит сканер ``tests/boundary/test_vocabulary.py``, читающий
    весь ``backend/src/corecrm``; здесь утверждается только то, что подписи
    вообще есть и что дом у них один — этот кортеж.
    """
    assert all(item.label.strip() for item in registry.DEFINITIONS)
    assert len({item.label for item in registry.DEFINITIONS}) == len(registry.DEFINITIONS)


def test_an_unknown_key_asked_of_the_registry_is_loud() -> None:
    """Ключ, ушедший из перечня, обязан уронить выдачу, а не исчезнуть с экрана."""
    with pytest.raises(KeyError) as refusal:
        registry.definition_of("contract_penalty")
    assert "реестре определений" in str(refusal.value)


# ---------------------------------------------------------------------------
# Граница собственного доказательства
# ---------------------------------------------------------------------------


def test_the_module_declares_the_boundary_of_its_own_proof() -> None:
    """Объявление, оставшееся прозой, выпадает вместе с первым рефакторингом.

    Тот же приём и тот же довод, что у
    ``test_messenger_contract.test_the_contract_declares_the_boundary_of_its_own_proof``.
    """
    source = Path(__file__).read_text(encoding="utf-8")
    assert "Чего этот файл не доказывает" in source
    assert "information_schema.columns" in source
