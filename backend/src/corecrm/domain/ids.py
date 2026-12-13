"""Идентификаторы домена.

Только stdlib. Контракт ``import-linter`` «Домен — только stdlib» запрещает
домену даже pydantic, и это не аскеза: домен обязан оставаться тем слоем,
который целиком уезжает в артефакт поставки без единой сторонней зависимости.

**Почему ``NewType``, а не псевдоним.** ``TenantId = UUID`` не даёт ничего:
mypy молча пропустит ``UserId`` там, где ждали ``TenantId``, — а перепутанные
местами идентификатор пользователя и идентификатор тенанта это ровно тот дефект,
который превращается в межтенантное чтение. ``NewType`` делает подмену ошибкой
типизации и ничего не стоит в рантайме: ``TenantId(x) is x``.

**Почему ``ActionId`` — это ``int``, а не ``UUID``.** Журнал действий
(``app.action_log``, план 01-08) нумеруется ``bigint generated always as
identity``: идентификатор действия обязан быть монотонным, потому что откат
применяет ``change_log``-строки в порядке ``id DESC``, а конфликт ищется как
«всё, что новее». UUID такого порядка не даёт.
"""

from __future__ import annotations

from typing import NewType
from uuid import UUID

__all__ = [
    "ActionId",
    "ClientId",
    "ContactId",
    "NoteId",
    "TenantId",
    "UserId",
]

TenantId = NewType("TenantId", UUID)
UserId = NewType("UserId", UUID)
ClientId = NewType("ClientId", UUID)
ContactId = NewType("ContactId", UUID)
NoteId = NewType("NoteId", UUID)

#: Порядковый номер строки ``app.action_log``. См. докстроку модуля.
ActionId = NewType("ActionId", int)
