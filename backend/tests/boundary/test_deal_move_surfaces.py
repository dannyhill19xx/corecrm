"""Гейт РАСХОЖДЕНИЯ поверхностей: ссылка на факт обязательна агенту и не обязательна человеку.

Расхождение принято ревью уровня фазы при закрытии **``D-10-12``** и опирается
на текст роадмапа, а не на вкус:

* критерий 3 фазы 10 адресован АКТОРУ — «**Агент** двигает сделку по стадиям
  **с обязательной ссылкой на наблюдённый факт**»; то же в ``DEAL-05``;
* критерий 1 описывает человеческий путь ЦЕЛИКОМ и ссылки не просит —
  «Пользователь видит доску стадий, **перетаскивает сделку**, видит её сумму и
  сколько дней она висит на текущей стадии».

ПОЧЕМУ ГЕЙТ ОДИН, А НЕ ДВА
--------------------------

Расхождение живёт в ДВУХ артефактах — ``required`` tool-схемы агента и
``required`` схемы тела HTTP-запроса, — и ни один из них не краснеет от
изменения другого. Два независимых узла («агенту обязательно» и «человеку
необязательно») были бы зелены и у продукта, где половины разъехались: скажем,
поле обязательно ОБЕИМ (перенос с доски снова не уходит — ровно ``D-10-12``) или
не обязательно НИ ОДНОЙ (агент предлагает перенос без провенанса — ``DEAL-05``
держится «не должен» вместо «не может»). Поэтому обе половины утверждаются
ЗДЕСЬ, рядом, и сверх них утверждается ТРЕТЬЕ: что различие между ними — ровно
:attr:`~corecrm.app.commands.base.CommandMeta.agent_required`, одно объявление
на оба читателя.

ТРИ ЧИТАТЕЛЯ ОДНОГО ОБЪЯВЛЕНИЯ, И ВСЕ ТРИ ПОД УЗЛОМ
---------------------------------------------------

1. ``tool_registry.tool_schema_of`` — дописывает имена в ``required``
   tool-схемы: модель физически не может предложить перенос без ссылки;
2. ``CommandBus.execute`` — отклоняет актора-агента, собравшего команду без
   них, **до открытия транзакции**. Рубеж нужен потому, что ``required`` схемы
   держит только МОДЕЛЬ: вызов мимо грамматики схемой не остановлен;
3. ``openapi.json`` / ``api-types.d.ts`` — человеческая поверхность, где поля в
   ``required`` НЕТ, и доска отправляет перенос без него.

ПРОБЫ СРЫВОМ — ДВЕ, И ОНИ РАЗВЕДЕНЫ ПО ПОВЕРХНОСТЯМ
---------------------------------------------------

* сделать ``span_id`` обязательным на ``api`` (вернуть полю тип ``uuid.UUID``
  без ``None``) — краснеет узел ДОСКИ ``StageBoard.test.tsx`` («перенос уходит»)
  и :func:`test_the_human_surface_does_not_demand_the_fact` здесь;
* снять ``span_id`` из ``Meta.agent_required`` — краснеют ОБЕ функции гейта
  ``test_deal_move_provenance.py`` (схема и журнал) и
  :func:`test_the_agent_surface_demands_the_fact` здесь.

Ни одна из двух не красит вторую поверхность — это и есть доказательство, что
половины разведены по предмету.

ГРАНИЦА ГЕЙТА
-------------

Он доказывает ФОРМУ расхождения, а не поведение: что перенос человека без
ссылки доезжает до домена, пишет строку журнала и откатывается тем же путём,
утверждает ``tests/integration/test_deal_move_stage.py`` живым контуром.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

import pytest

from corecrm.api.app import create_app
from corecrm.app.bus import agent_required_missing
from corecrm.app.commands import load_all
from corecrm.app.commands.base import (
    Command,
    CommandContractError,
    CommandMeta,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.deal_move_stage import MoveDealStage
from corecrm.app.tool_registry import tool_schema_of
from corecrm.domain.ids import ClientId

MOVE: Final = "deal.move_stage"
FACT_FIELD: Final = "span_id"


def _api_required(name: str) -> list[str]:
    """``required`` схемы ТЕЛА HTTP-запроса — из документа приложения, а не из модели.

    Человеческая поверхность — это то, что уезжает в ``openapi.json`` и дальше в
    ``api-types.d.ts``: браузер читает документ, а не pydantic. Спросить модель
    напрямую было бы проверкой источника вместо проверки поверхности.
    """
    document = create_app().openapi()
    operation = document["paths"][f"/api/commands/{name}"]["post"]
    reference = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    schema: dict[str, Any] = document["components"]["schemas"][reference.rsplit("/", 1)[-1]]
    return list(schema.get("required", []))


def _tool_required(name: str) -> list[str]:
    """``required`` tool-схемы — из реестра, а не грепом по исходнику."""
    return list(tool_schema_of(load_all()[name])["parameters"].get("required", []))


# ---------------------------------------------------------------------------
# Две половины расхождения — рядом, в одном месте
# ---------------------------------------------------------------------------


def test_the_agent_surface_demands_the_fact() -> None:
    """Агенту ``span_id`` обязателен: он стоит в ``required`` tool-схемы."""
    required = _tool_required(MOVE)
    assert FACT_FIELD in required, (
        f"{FACT_FIELD} ушёл из required tool-схемы {MOVE}: модель МОЖЕТ предложить перенос "
        f"без ссылки на наблюдённый факт, и DEAL-05 держится «не должна» вместо «не может». "
        f"required: {required}"
    )


def test_the_human_surface_does_not_demand_the_fact() -> None:
    """Человеку ``span_id`` необязателен: его НЕТ в ``required`` тела HTTP-запроса.

    Это первый критерий фазы: у карточки доски нечем взять ссылку на факт
    (``origin_event_id`` не пишет ни одна команда фазы, ``D-10-06``), и
    обязательность на этой поверхности означала бы, что перенос с доски не
    уходит вовсе — состояние, в котором фаза прожила от ``10-10`` до ``D-10-12``.
    """
    required = _api_required(MOVE)
    assert FACT_FIELD not in required, (
        f"{FACT_FIELD} вернулся в required HTTP-контракта {MOVE}: человек, перетаскивающий "
        f"карточку, обязан назвать документ-основание, а взять его на доске негде — перенос "
        f"не уходит вовсе (D-10-12). required: {required}"
    )
    # Остальные три поля обязательны ОБЕИМ: расходится объём обязательного, а не
    # состав команды. Без этой строки узел был бы зелен и у пустого required.
    assert required == ["deal_id", "client_id", "to_stage_id"], required


def test_the_difference_between_the_two_surfaces_is_exactly_the_declaration() -> None:
    """Разница двух ``required`` — РОВНО ``Meta.agent_required``, в обе стороны.

    Третье утверждение, без которого два первых зелены и у продукта с двумя
    независимыми источниками правды: строгое равенство множеств ловит и поле,
    ужесточённое агенту мимо объявления, и поле, объявленное, но до схемы не
    доехавшее.
    """
    declared = MoveDealStage.Meta.agent_required
    assert declared == frozenset({FACT_FIELD}), declared

    tool = _tool_required(MOVE)
    api = _api_required(MOVE)
    assert set(tool) - set(api) == set(declared), (
        f"tool-схема ужесточена не тем, что объявлено: {sorted(set(tool) - set(api))} "
        f"против {sorted(declared)}"
    )
    assert set(api) - set(tool) == set(), (
        f"HTTP-контракт требует того, чего не требует tool-схема: {sorted(set(api) - set(tool))}"
    )
    # Порядок — часть стабильного префикса tool-блока (`CLAUDE.md` § 1): поле,
    # дописанное в required, обязано встать по порядку полей модели, а не в
    # начало и не по алфавиту.
    assert tool == ["deal_id", "client_id", "to_stage_id", FACT_FIELD], tool


def test_the_bus_rubicon_reads_the_same_declaration_as_the_schema() -> None:
    """Рубеж шины и ``required`` схемы держатся ОДНОГО множества имён.

    ``required`` видит только модель. Вызов, собранный мимо грамматики или мимо
    воркера, схемой не остановлен — его останавливает
    :func:`~corecrm.app.bus.agent_required_missing`, и узел утверждает, что
    останавливает он ровно по объявленному списку.
    """
    without = MoveDealStage(
        deal_id=uuid.uuid4(), client_id=ClientId(uuid.uuid4()), to_stage_id=uuid.uuid4()
    )
    with_fact = MoveDealStage(
        deal_id=uuid.uuid4(),
        client_id=ClientId(uuid.uuid4()),
        to_stage_id=uuid.uuid4(),
        span_id=uuid.uuid4(),
    )
    assert agent_required_missing(without, MoveDealStage.Meta) == (FACT_FIELD,)
    assert agent_required_missing(with_fact, MoveDealStage.Meta) == ()

    # Канарейка: команда БЕЗ объявления не получает рубежа ни при каких полях —
    # иначе предикат «пусто ⇒ пропускаем» был бы доказан на единственном случае.
    assert agent_required_missing(without, load_all()["deal.update"].Meta) == ()


# ---------------------------------------------------------------------------
# Объявление не может быть декоративным: три отказа регистрации
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "surfaces", "expected"),
    [
        pytest.param(
            "span_id", frozenset({"api", "agent"}), "которых\nу команды нет", id="имени-поля-нет"
        ),
        pytest.param(
            "client_id", frozenset({"api", "agent"}), "обязательны ТИПОМ", id="обязательно-типом"
        ),
        pytest.param(
            "note", frozenset({"api"}), "без поверхности агента", id="нет-поверхности-агента"
        ),
    ],
)
def test_a_decorative_declaration_does_not_register(
    field: str, surfaces: frozenset[str], expected: str
) -> None:
    """Опечатка, украшение и сторож без охраняемого — падающий импорт, а не код-ревью.

    Три способа сделать ``agent_required`` бессмысленным, и каждый молчалив по
    природе: ни один не покраснел бы ни в одном узле продукта — в ``required``
    уехало бы несуществующее свойство, либо объявление изобразило бы расхождение
    там, где его нет, либо не было бы прочитано ни разу. Проверка стоит в
    ``register()``, то есть падает ИМПОРТ модуля команды, а не первый её вызов.
    """

    class Canary(Command):
        """Канарейка."""

        client_id: uuid.UUID
        note: str | None = None

        class Meta(CommandMeta):
            name = f"canary.agent_required.{uuid.uuid4().hex}"
            capability = "client:update"
            authorize = None
            reversibility = Reversibility.REVERSIBLE
            subject = Subject("client", "client_id")
            agent_required = frozenset({field})

    Canary.Meta.surfaces = surfaces  # type: ignore[misc]

    with pytest.raises(CommandContractError) as refusal:
        register(Canary)
    text = " ".join(str(refusal.value).split())
    assert all(part in text for part in expected.split("\n")), text
