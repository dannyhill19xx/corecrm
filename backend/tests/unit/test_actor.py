"""TENANT-04, механизм 1: тенант обязателен в типе.

Первый из четырёх независимых механизмов. По отдельности каждый обходится,
вместе — нет. Здесь проверяется самый дешёвый: код, забывший передать тенант,
не собирается и не запускается, вместо того чтобы молча работать на
«дефолтном» тенанте.

Статическая половина этого механизма — ``uv run mypy src``: ``Actor.tenant``
объявлен без значения по умолчанию, поэтому пропуск ловится типизацией ещё до
запуска. Рантайм-половина — здесь.
"""

from __future__ import annotations

import dataclasses
from uuid import UUID, uuid4

import pytest

from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId


def make_actor(**overrides: object) -> Actor:
    """Актор с заполненными обязательными полями. Значения не важны, важна форма."""
    base: dict[str, object] = {
        "kind": "human",
        "id": UserId(uuid4()),
        "tenant": TenantId(uuid4()),
        "capabilities": frozenset({"client:update"}),
    }
    base.update(overrides)
    return Actor(**base)  # type: ignore[arg-type]


def test_tenant_required() -> None:
    """Строка TENANT-04: ``Actor`` без тенанта не проходит типизацию.

    Здесь проверяется рантайм-следствие того же решения: поле объявлено без
    значения по умолчанию, поэтому вызов без него — ``TypeError``, а не актор
    с чужим или «нулевым» тенантом.
    """
    with pytest.raises(TypeError) as excinfo:
        Actor(  # type: ignore[call-arg]
            kind="human",
            id=UserId(uuid4()),
            capabilities=frozenset(),
        )
    assert "tenant" in str(excinfo.value)


def test_tenant_field_declares_no_default() -> None:
    """Ни ``default``, ни ``default_factory`` — иначе TypeError выше исчезнет тихо."""
    (tenant_field,) = [f for f in dataclasses.fields(Actor) if f.name == "tenant"]
    assert tenant_field.default is dataclasses.MISSING
    assert tenant_field.default_factory is dataclasses.MISSING


def test_tenant_is_typed_and_not_just_a_uuid() -> None:
    """Тенант хранится как есть: NewType не оборачивает значение в рантайме."""
    tenant = TenantId(uuid4())
    actor = make_actor(tenant=tenant)
    assert actor.tenant == tenant
    assert isinstance(actor.tenant, UUID)


def test_actor_is_frozen() -> None:
    """Актор нельзя «дописать» после проверки прав: подмена тенанта на лету исключена."""
    actor = make_actor()
    with pytest.raises(dataclasses.FrozenInstanceError):
        actor.tenant = TenantId(uuid4())  # type: ignore[misc]


def test_actor_has_slots_and_rejects_unknown_attributes() -> None:
    """``slots=True``: приписать актору произвольное поле нельзя.

    Важно именно отсутствие ``__dict__``: без слотов кто-нибудь припишет актору
    ``tenant_id`` рядом с ``tenant``, и дальше по коду начнут расходиться два
    источника правды о тенанте.
    """
    actor = make_actor()
    assert not hasattr(actor, "__dict__")
    assert set(Actor.__slots__) == {
        "kind",
        "id",
        "tenant",
        "capabilities",
        "on_behalf_of",
        "run_id",
        "depth",
    }
    # CPython на связке frozen+slots отдаёт TypeError вместо FrozenInstanceError
    # для НЕобъявленного имени: сгенерированный __setattr__ обращается к классу
    # до пересоздания под слоты. Отказ — это то, что проверяется; вид исключения
    # деталью реализации быть может, отсутствие отказа — нет.
    with pytest.raises((AttributeError, TypeError)):
        actor.tenant_id = uuid4()  # type: ignore[attr-defined]


def test_agent_fields_exist_now_so_phase_5_does_not_migrate_the_journal() -> None:
    """``run_id``/``depth``/``on_behalf_of`` объявлены заранее и имеют умолчания.

    Фазы 5–6 пишут их в журнал действий. Добавлять колонку в журнал, на который
    уже ссылаются выданные ответы, дороже, чем объявить поле пустым сейчас.
    """
    actor = make_actor()
    assert actor.on_behalf_of is None
    assert actor.run_id is None
    assert actor.depth == 0

    run = uuid4()
    initiator = UserId(uuid4())
    delegated = make_actor(kind="agent", on_behalf_of=initiator, run_id=run, depth=1)
    assert delegated.kind == "agent"
    assert delegated.on_behalf_of == initiator
    assert delegated.run_id == run
    assert delegated.depth == 1


def test_capabilities_are_an_immutable_set() -> None:
    """Права — уже посчитанное пересечение, а не изменяемый список."""
    actor = make_actor(capabilities=frozenset({"client:update"}))
    assert isinstance(actor.capabilities, frozenset)
    with pytest.raises(AttributeError):
        actor.capabilities.add("client:delete")  # type: ignore[attr-defined]
