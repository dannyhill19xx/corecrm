"""call_recording_rights: право присоединить запись звонка — вторая половина выдачи

Revision ID: 0032_call_recording_rights
Revises: 0031_telephony
Create Date: 2026-09-20

Ревизия НЕ создаёт ни одного объекта схемы. Её предмет — ДАННЫЕ: право
``call:update`` у ролей людей уже заведённых тенантов.

## Почему она вообще есть

Ревизия ``0031`` записала это заранее и дословно: «**Не выдаёт ни одного нового
права роли**: строку звонка кладёт ПРИЁМНИК события, а не команда человека.
Право присоединить запись приедет вместе со своей командой (план ``09-07``) —
правом без производителя эта ревизия контур не засоряет». Команда приехала
(``app/commands/call_attach_recording.py``), значит приехало и право.

## Половин у выдачи ДВЕ, и это Pitfall 8 фазы 6

``app/defaults.py`` — отсюда права берут ОНБОРДИНГ и СИД, то есть новые
тенанты. Эта ревизия — отсюда их получают уже заведённые. Правка одной половины
без другой оставляет дыру ровно с одной стороны и НЕ КРАСНЕЕТ на интеграционных
узлах: они строят актора руками, с нужным правом в множестве.

Планы ``06-11``…``06-14`` теряли первую половину, и все их узлы оставались
зелёными — ровно поэтому в дереве стоит
``tests/boundary/test_capability_completeness.py``, который читает
``DEFAULT_ROLES``, и ``tests/integration/test_agent_identity.py``, который
читает ``app.role_capability`` из поднятой базы.

## Право получают ТОЛЬКО роли людей

Роль ``agent`` его НЕ получает, и довод тот же, что у ``document:create``: у
команды ``call.attach_recording`` поверхности ``agent`` нет вовсе
(``surfaces = {"api"}``, ``09-UI-SPEC`` P9-24), то есть применить право нечем.
Декоративное право хуже отсутствующего — оно создаёт ложное представление о
рубеже, ничего не ограничивая (довод записан в ``app/defaults.py`` про
read-capability агента).

## ``downgrade`` симметричен, и здесь это верно

В отличие от ревизии ``0031`` (где откат намеренно НЕ снимает комментарии
единицы, потому что вернул бы контур в дефект), здесь симметрия правильна:
контур, откатанный до ``0031``, — это контур, в котором команды присоединения
записи не существует, и право на неё в нём декоративно.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0032_call_recording_rights"
down_revision: str | None = "0031_telephony"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Право присоединить запись звонка. Владелец имени —
#: ``app/commands/call_attach_recording.py``; здесь оно повторено ЛИТЕРАЛОМ,
#: потому что миграции не импортируют приложение (ревизия обязана применяться к
#: базе, чей код давно уехал вперёд). То же правило соблюдают ревизии
#: ``0019``–``0031``.
ATTACH_CAPABILITY = "call:update"

#: Роли людей: те же, что видят карточку клиента и его ленту.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019``–``0030`` дословно: предиката по тенанту нет
    (миграция исполняется владельцем, предмет — весь кластер),
    ``on conflict do nothing`` делает операцию повторяемой и делает законными оба
    порядка первого развёртывания — миграции до сида и сид до миграций.
    """
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах.

    Удаление идёт ЧЕРЕЗ соединение с ``app.role``, а не по одной capability:
    удаление «всех строк с таким правом» унесло бы право у чужой роли заодно,
    если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    for code in HUMAN_ROLE_CODES:
        _grant(code, ATTACH_CAPABILITY)


def downgrade() -> None:
    for code in HUMAN_ROLE_CODES:
        _revoke(code, ATTACH_CAPABILITY)
