"""Инварианты клиента и единственный текст ошибки реквизитов. Только stdlib.

Модуль отвечает на два вопроса, и оба — про границу, а не про удобство.

**Что обязано быть истинным у любого клиента.** Юрлицо и короткое имя непусты,
ответственный есть, реквизиты либо отсутствуют, либо проходят контрольную сумму.
`short_name` — **хранимое поле**, а не CSS-обрезка: «Общество с ограниченной
ответственностью „Производственное объединение Северный Стандарт"», обрезанное
многоточием, не идентифицирует клиента (UI-SPEC § 0.2).

**Почему текст ошибки один на две разные причины.** Уникальность ИНН
проверяется НИЖЕ RLS: конфликт возникает и со строкой, которой спрашивающий не
видит. Значит сообщение «Клиент с таким ИНН уже существует» позволяет
перечислить всю базу, не видя ни одной записи, — подставляя ИНН и глядя на текст
(Pitfall 6, UI-SPEC § Экран 8 правило 8). Поэтому «занято» и «не сходится
контрольная сумма» отвечают **дословно одинаково**: различие двух текстов само
является оракулом.

Строка продублирована во фронтенде (`frontend/src/lib/copy.ts`, `INVALID_TAX_ID`)
и сверяется тестом с обеих сторон.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from corecrm.domain.ids import UserId
from corecrm.domain.ru_identifiers import validate_inn, validate_kpp, validate_ogrn

__all__ = [
    "INVALID_TAX_ID",
    "TAX_ID_CONSTRAINT",
    "ClientCore",
    "ClientInvariantError",
    "is_tax_id_conflict",
]

#: Нейтральный текст ошибки реквизитов. Один на две причины — см. докстроку.
INVALID_TAX_ID: Final = "Проверьте ИНН — значение не подходит."

#: Имя уникального индекса из ревизии `0003_domain_shape`. Обработчик отличает
#: «занятый ИНН» от любого другого конфликта только по нему, поэтому имя
#: объявлено здесь, а не набрано строкой в месте перехвата.
TAX_ID_CONSTRAINT: Final = "client_tenant_inn_uq"


class ClientInvariantError(ValueError):
    """Нарушение инварианта клиента.

    Сообщение — то, что можно показать человеку: для реквизитов это
    :data:`INVALID_TAX_ID`, для имён — указание, какое поле пусто. Поле, в
    котором произошла ошибка, лежит отдельным атрибутом, чтобы форма могла
    подсветить его, не разбирая текст.
    """

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def is_tax_id_conflict(constraint_name: str | None) -> bool:
    """Относится ли нарушение уникальности к реквизитам клиента.

    Вызывается из места, где перехвачен ``psycopg.errors.UniqueViolation``
    (`exc.diag.constraint_name`). Возвращать «да» на любой конфликт нельзя:
    тогда нейтральный текст выродился бы в «что-то пошло не так», прямо
    запрещённое § Copywriting Contract.

    Первый потребитель — команда правки реквизитов (план 01-15) и команда
    создания клиента (план 01-08). Правило объявлено здесь, потому что оно
    доменное: это решение про то, что показывать человеку, а не про драйвер.
    """
    return constraint_name == TAX_ID_CONSTRAINT


def _require_text(field: str, value: str, what: str) -> str:
    if not value.strip():
        raise ClientInvariantError(field, f"{what} не может быть пустым")
    return value


def _require_valid(field: str, value: str | None, check: Callable[[str], bool]) -> str | None:
    """Реквизит либо отсутствует, либо проходит контрольную сумму (D-07)."""
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if not check(normalized):
        raise ClientInvariantError(field, INVALID_TAX_ID)
    return normalized


@dataclass(frozen=True, slots=True)
class ClientCore:
    """Ядро клиента: то, без чего запись не имеет смысла.

    Кастомные поля (`extensions`) сюда не входят намеренно: их состав задаёт
    администратор в рантайме (PLAT-01), и инвариант «поле такое-то заполнено»
    формулируется метаданными поля, а не типом.
    """

    legal_name: str
    short_name: str
    responsible_user_id: UserId
    inn: str | None = None
    kpp: str | None = None
    ogrn: str | None = None

    def __post_init__(self) -> None:
        _require_text("legal_name", self.legal_name, "Название юридического лица")
        _require_text("short_name", self.short_name, "Короткое название")
        object.__setattr__(self, "inn", _require_valid("inn", self.inn, validate_inn))
        object.__setattr__(self, "kpp", _require_valid("kpp", self.kpp, validate_kpp))
        object.__setattr__(self, "ogrn", _require_valid("ogrn", self.ogrn, validate_ogrn))
