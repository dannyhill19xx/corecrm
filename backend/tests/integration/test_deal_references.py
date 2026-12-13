"""Канарейки ссылок сделки: каждая — на свой способ соврать.

Предмет — ГРАНИЦЫ дома ``app.deal`` ревизии ``0036``, проверенные поведением
живой базы, а не чтением каталога (объявления читает ``test_deal_schema.py``).
Четыре канарейки, и у каждой своя пара «отказ + законный проход»: узел, знающий
только отказ, зелен и у схемы, которая запрещает больше, чем нужно.

Что именно ловится, по одному симптому на узел:

* **Сделка встала на стадию ЧУЖОЙ воронки.** Композитная ссылка
  ``(tenant_id, stage_id, pipeline_id)`` делает это невыразимым; ссылка по
  одному ``stage_id`` пропустила бы. Вторая половина — согласованная пара
  проходит: без неё узел зелен на любой сломанной схеме.
* **Сделка сослалась на карточку ЧУЖОГО тенанта.** ДВА рубежа, и они чинятся
  по-разному: RLS прячет строку (``USING``), композитная ссылка делает её
  невыразимой (``FOREIGN KEY``). Один узел на оба зелен, когда работает только
  один из них, — поэтому узлов два.
* **Единица суммы сместилась.** ``450000.50`` записывается и читается обратно
  РОВНО как ``Decimal("450000.50")``. Проба срывом названа заранее — домножить
  на 100 при записи, узел обязан покраснеть; без неё узел проверяет, что
  ``numeric`` умеет хранить число (``10-UI-SPEC § Задача Б``, «Форма
  доказательства»).
* **Сумма легла без валюты.** ``deal_amount_has_currency_ck`` отказывает по
  имени; валюта без суммы проходит — законное состояние Sheet «Новая сделка».

Все узлы — против ЖИВОЙ базы, ``@pytest.mark.db``; правило предпосылок
``07-16``: у каждого сравнения есть проверка, что предмет существует и непуст.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.integration.test_deal_schema import (
    _set_tenant,
    app_conn,
    client_of,
    deal_insert,
    owner,
    pipeline_with_stage,
    two_tenants,
)

__all__ = ["app_conn", "owner", "two_tenants"]

pytestmark = [pytest.mark.db]

#: Известное значение задачи Б контракта. С копейками намеренно: на целом
#: рубле смещение масштаба на два знака видно и без узла, на дробном оно даёт
#: «45 000 050» — число, которое выглядит суммой.
KNOWN_AMOUNT: Final = Decimal("450000.50")

#: Множитель пробы срывом. Объявлен константой, а не набран в узле: проба
#: гоняется руками, и читатель SUMMARY обязан найти это число здесь.
SABOTAGE_FACTOR: Final = Decimal(100)


def _deal_amount(conn: psycopg.Connection[TupleRow], deal_id: uuid.UUID) -> Decimal | None:
    row = conn.execute("select amount from app.deal where id = %s", (deal_id,)).fetchone()
    assert row is not None, "сделка не нашлась после записи — узел был бы вакуумным"
    value = row[0]
    assert value is None or isinstance(value, Decimal), f"psycopg отдал не Decimal: {type(value)}"
    return value


# ---------------------------------------------------------------------------
# Канарейка 1 — стадия чужой воронки
# ---------------------------------------------------------------------------


def test_a_deal_cannot_stand_on_a_stage_of_another_pipeline(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Воронка первая, стадия — второй: ``ForeignKeyViolation`` ПО ИМЕНИ ключа.

    Обе воронки — ОДНОГО тенанта: RLS здесь не рубеж, и проба идёт владельцем,
    чтобы узел мерил ключ, а не политику. Имя констрейнта утверждается, потому
    что команды будут ловить конфликт по ИМЕНИ (``custom_field_create.py:186``):
    отказ другим ключом — другой дефект.
    """
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_1, _stage_1 = pipeline_with_stage(owner, tenant_a, name="Продажи")
    _pipeline_2, stage_2 = pipeline_with_stage(owner, tenant_a, name="Аренда")

    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        deal_insert(owner, tenant_a, client_a, pipeline_1, stage_2)
    assert caught.value.diag.constraint_name == "deal_stage_same_pipeline_fk", (
        f"отказал не тот ключ: {caught.value.diag.constraint_name}"
    )


def test_a_deal_on_a_stage_of_its_own_pipeline_is_accepted(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Вторая половина: согласованная пара проходит.

    Без неё узел отказа зелен на любой сломанной схеме — например, на ключе,
    который отвергает ВСЁ.
    """
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_1, stage_1 = pipeline_with_stage(owner, tenant_a)

    deal_id = deal_insert(owner, tenant_a, client_a, pipeline_1, stage_1)
    stored = owner.execute(
        "select pipeline_id, stage_id from app.deal where id = %s", (deal_id,)
    ).fetchone()
    assert stored is not None, "согласованная пара не записалась"
    assert (stored[0], stored[1]) == (pipeline_1, stage_1)


# ---------------------------------------------------------------------------
# Канарейка 2 — клиент чужого тенанта: ДВА рубежа, два узла
# ---------------------------------------------------------------------------


def test_a_client_of_another_tenant_is_invisible_to_a_select(
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Рубеж первый — RLS (``USING``): под GUC тенанта A карточки тенанта B нет.

    Пробу кладёт владелец, и отдельно утверждается, что она В БАЗЕ ЕСТЬ.
    """
    tenant_a, tenant_b = two_tenants
    client_b = client_of(owner, tenant_b)
    planted = owner.execute(
        "select count(*) from public.client where id = %s", (client_b,)
    ).fetchone()
    assert planted is not None and int(planted[0]) == 1, "проба не легла"

    _set_tenant(app_conn, tenant_a)
    try:
        visible = app_conn.execute(
            "select count(*) from public.client where id = %s", (client_b,)
        ).fetchone()
        assert visible is not None
        assert int(visible[0]) == 0, "карточка тенанта B видна под GUC тенанта A"
    finally:
        app_conn.rollback()


def test_a_reference_to_a_client_of_another_tenant_is_inexpressible(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Рубеж второй — ``FOREIGN KEY``: ссылка на чужую карточку невыразима ВЛАДЕЛЬЦЕМ.

    Владельцем намеренно: RLS его не держит, и отказ здесь может дать ТОЛЬКО
    композитный ключ ``(tenant_id, client_id)``. Под прикладной ролью узел мерил
    бы политику — а она предмет узла выше, и чинится иначе.
    """
    tenant_a, tenant_b = two_tenants
    client_b = client_of(owner, tenant_b)
    pipeline_a, stage_a = pipeline_with_stage(owner, tenant_a)

    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        deal_insert(owner, tenant_a, client_b, pipeline_a, stage_a)
    assert caught.value.diag.constraint_name == "deal_client_same_tenant_fk", (
        f"отказал не тот ключ: {caught.value.diag.constraint_name}"
    )


# ---------------------------------------------------------------------------
# Канарейка 3 — единица суммы: круг «записал — прочитал»
# ---------------------------------------------------------------------------


def test_the_known_amount_reads_back_exactly(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """450 000,50 читается обратно РОВНО как ``Decimal("450000.50")``.

    Это исполнение «Формы доказательства» задачи Б ``10-UI-SPEC``. **Проба
    срывом:** домножить ``amount`` на :data:`SABOTAGE_FACTOR` при записи —
    узел обязан покраснеть с ``45000050.00``. Гоняется руками, вывод — в
    SUMMARY плана ``10-03``; без предъявленного красного узел неотличим от
    узла, проверяющего работоспособность PostgreSQL.

    Утверждается и строковое представление: ``Decimal`` сравнивает
    ``450000.5 == 450000.50`` как равные, а экран печатает второе.
    """
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_a, stage_a = pipeline_with_stage(owner, tenant_a)

    deal_id = deal_insert(
        owner, tenant_a, client_a, pipeline_a, stage_a, amount=KNOWN_AMOUNT, currency="RUB"
    )
    stored = _deal_amount(owner, deal_id)
    assert stored is not None, "сумма не записалась"
    assert stored == KNOWN_AMOUNT, f"единица суммы сместилась: {stored} против {KNOWN_AMOUNT}"
    assert str(stored) == "450000.50", f"масштаб суммы потерян: {stored!s}"
    assert stored != KNOWN_AMOUNT * SABOTAGE_FACTOR, "сумма прочиталась в копейках"


def test_zero_reads_back_as_zero_and_not_as_absence(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """``0`` и ``NULL`` — разные значения и в базе: «0 ₽» против «суммы нет»."""
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_a, stage_a = pipeline_with_stage(owner, tenant_a)

    zero = deal_insert(
        owner, tenant_a, client_a, pipeline_a, stage_a, amount=Decimal(0), currency="RUB"
    )
    absent = deal_insert(owner, tenant_a, client_a, pipeline_a, stage_a)
    assert _deal_amount(owner, zero) == Decimal("0.00"), "ноль не сохранился нулём"
    assert _deal_amount(owner, absent) is None, "отсутствие суммы стало числом"


# ---------------------------------------------------------------------------
# Канарейка 4 — сумма без валюты
# ---------------------------------------------------------------------------


def test_an_amount_without_a_currency_is_refused_by_name(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """``CheckViolation`` с именем ``deal_amount_has_currency_ck``.

    Число без знака экран не напечатает ничем; ``CHECK`` отказывает раньше,
    чем экран успеет. Имя — потому что команда будет ловить его по имени.
    """
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_a, stage_a = pipeline_with_stage(owner, tenant_a)

    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        deal_insert(
            owner, tenant_a, client_a, pipeline_a, stage_a, amount=Decimal("1"), currency=None
        )
    assert caught.value.diag.constraint_name == "deal_amount_has_currency_ck", (
        f"отказал не тот CHECK: {caught.value.diag.constraint_name}"
    )


def test_a_currency_without_an_amount_is_accepted(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Вторая половина: валюта, выбранная до суммы, — законное состояние.

    Sheet «Новая сделка» даёт выбрать валюту раньше, чем набрать сумму; схема,
    запрещающая и это, была бы зелена у узла, знающего только отказ.
    """
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_a, stage_a = pipeline_with_stage(owner, tenant_a)

    deal_id = deal_insert(
        owner, tenant_a, client_a, pipeline_a, stage_a, amount=None, currency="EUR"
    )
    stored = owner.execute(
        "select amount, currency from app.deal where id = %s", (deal_id,)
    ).fetchone()
    assert stored is not None, "сделка с валютой без суммы не записалась"
    assert (stored[0], stored[1]) == (None, "EUR")


def test_a_currency_off_the_form_is_refused_by_name(
    owner: psycopg.Connection[TupleRow], two_tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Тот же образец, что ``CURRENCY_PATTERN`` в ``deal.py``, — и в базе.

    «rub» и «руб» отвергаются ОДНИМ именем: команда, пропустившая проверку
    формы, упрётся в тот же ``CHECK``, что и приложение, — база отказывает
    вообще всегда.
    """
    tenant_a, _ = two_tenants
    client_a = client_of(owner, tenant_a)
    pipeline_a, stage_a = pipeline_with_stage(owner, tenant_a)

    for code in ("rub", "руб"):
        with pytest.raises(psycopg.errors.CheckViolation) as caught:
            deal_insert(
                owner, tenant_a, client_a, pipeline_a, stage_a, amount=Decimal("1"), currency=code
            )
        assert caught.value.diag.constraint_name == "deal_currency_form_ck", (
            f"«{code}» отказан не тем CHECK: {caught.value.diag.constraint_name}"
        )
