"""Экран 7 «Настройки → Команда»: дерево, счётчик и сводка временных выдач.

Три read-модели, и у каждой одна и та же несущая половина — **границы
видимости спрашивающего**.

**Дерево строится по ``app.user_subtree``, а не по всей таблице людей**
(``T-01-12-05``). Плоский список сотрудников тенанта — это та же утечка, что
полный список в фасете «Ответственный» (``Pitfall 7``), только крупнее: он
раскрывает оргструктуру целиком любому, у кого есть ``user:read``, — а это не
только администратор, но и руководитель. Ограничение поддеревом даёт заодно и
``depth``: отступ 24px на уровень (§ Экран 7) считается один раз здесь, а не
второй раз в браузере.

**«Видит записей: {N}» считается ПОД ПОЛИТИКОЙ СПРАШИВАЮЩЕГО** (``T-01-12-06``).
Реестр угроз плана предлагал закрыть строку ролью («для не-администратора не
отдаётся»), но роль в этом проекте видимости не даёт вовсе (D-17), и опираться
на неё означало бы вернуть ровно ту модель, от которой ушли: второй
администратор, не поставленный в дерево, получил бы счётчик по всему контуру.
Ограничение политикой сильнее и не зависит от роли: агрегат физически не может
назвать число, которого спрашивающий сам не видит. Наблюдаемое следствие —
администратор вне дерева видит «Видит записей: 0» у каждого, и это правильный
ответ, а не дефект.

**Здесь есть агрегат, и это объявленное исключение.** ``D-18``, правило 1
запрещает «показано 12 из 40» — счётчик, раскрывающий объём **невидимого**.
Счётчик Экрана 7 устроен наоборот: он считает ровно то, что спрашивающий и так
видит, потому что читает ``public.client`` под своей же RESTRICTIVE-политикой.
Исключение поэтому объявлено в гейте (``test_the_queries_module_contains_no_count_star``)
с этой причиной, а не спрятано переименованием ``count(*)`` в ``count(c.id)``:
обход механического гейта переименованием и есть тот способ, которым гейты
перестают работать.

**Что меняет смена руководителя — противоположно первому впечатлению.**
``app.user_subtree`` связывает предка с потомком, а ``manager_id`` задаёт
**предка**. Значит перестановка человека меняет не его собственную видимость, а
видимость того, кто был его руководителем. Формулировка § Экрана 7 «После
сохранения {Имя} перестанет видеть {N} записей» применима только к прежнему
руководителю; :func:`manager_change_impact` возвращает именно его. Смена **роли**
не отнимает ничего вовсе — роль видимости не даёт, — поэтому предупреждения при
смене роли нет и быть не должно: предупреждение, которое всегда говорит «ноль
записей», перестают читать.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import UserId

__all__ = [
    "ActiveGrant",
    "ManagerChangeImpact",
    "TeamNode",
    "active_grants",
    "manager_change_impact",
    "team_tree",
    "visible_record_count",
]

#: Предикат «поддерево спрашивающего». Тот же GUC, что во всех политиках проекта.
_ACTOR: Final[LiteralString] = "nullif(current_setting('app.actor_id', true), '')::uuid"


def _visible_records(person: LiteralString) -> LiteralString:
    """Скалярный подзапрос «сколько записей видит этот человек».

    Читает ``public.client`` **под политикой спрашивающего** — см. докстроку
    модуля. Второго условия видимости здесь нет намеренно (план 01-09: второе
    место, где написан тот же предикат, это второе место, где он может
    разойтись с первым).

    Функция, а не константа с подстановкой: ``str.format`` вернул бы обычный
    ``str``, и порт :class:`~corecrm.app.ports.UnitOfWork`, типизированный
    ``LiteralString``, перестал бы отличать этот запрос от склеенного с
    пользовательским вводом (``T-01-03-06``). Аргумент тоже ``LiteralString``,
    поэтому подставить сюда что-то извне нельзя.
    """
    return (
        "(select count(*) from public.client c"
        "   join app.user_subtree own"
        "     on own.tenant_id = c.tenant_id"
        f"    and own.ancestor_id = {person}"
        "    and own.descendant_id = c.responsible_user_id"
        "  where c.archived_at is null)"
    )


_TREE_SQL: Final[LiteralString] = f"""
select u.id, u.email, u.display_name, u.is_active, u.manager_id, r.code, s.depth,
       {_visible_records("u.id")}
  from app.user_subtree s
  join app.app_user u
    on u.tenant_id = s.tenant_id and u.id = s.descendant_id
  left join app.role r
    on r.tenant_id = u.tenant_id and r.id = u.role_id
 where s.ancestor_id = {_ACTOR}
 order by s.depth, u.display_name, u.id
"""

_COUNT_SQL: Final[LiteralString] = f"select {_visible_records('%s::uuid')}"

#: Действующие выдачи. ``join public.client`` — это и есть граница: невидимая
#: запись не приносит своей выдачи, поэтому сводка не называет то, чего
#: спрашивающий не видит.
#:
#: ``now() < g.valid_to and g.revoked_at is null`` — тот же предикат, что в
#: ``app.can_see``. Истёкшая выдача исчезает из сводки сама, без уборки: её
#: строка остаётся в таблице и в ленте записи (§ Экран 7).
_GRANTS_SQL: Final[LiteralString] = """
select g.id, g.subject_id, c.short_name, c.legal_name,
       g.grantee_user_id, grantee.display_name, g.reason, g.valid_to,
       g.granted_by, author.display_name
  from app.record_grant g
  join public.client c
    on c.tenant_id = g.tenant_id and c.id = g.subject_id and c.archived_at is null
  join app.app_user grantee
    on grantee.tenant_id = g.tenant_id and grantee.id = g.grantee_user_id
  left join app.app_user author
    on author.tenant_id = g.tenant_id and author.id = g.granted_by
 where g.subject_kind = 'client'
   and g.revoked_at is null
   and now() < g.valid_to
   and (%(subject_id)s::uuid is null or g.subject_id = %(subject_id)s::uuid)
   and (%(grantee_id)s::uuid is null or g.grantee_user_id = %(grantee_id)s::uuid)
 order by g.valid_to, g.id
"""

#: Прежний руководитель человека и признак «новый руководитель уже под ним».
#:
#: Если новый руководитель — потомок прежнего, прежний продолжает видеть
#: поддерево через него, и терять ему нечего.
_IMPACT_SQL: Final[LiteralString] = """
select m.id, m.display_name,
       exists (select 1 from app.user_subtree keeps
                where keeps.ancestor_id = m.id
                  and keeps.descendant_id = %(new_manager_id)s::uuid)
  from app.app_user u
  join app.app_user m on m.tenant_id = u.tenant_id and m.id = u.manager_id
 where u.id = %(user_id)s::uuid
"""


class TeamNode(BaseModel):
    """Узел дерева подчинения: человек, его роль и то, сколько он видит."""

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    email: str
    display_name: str
    role: str | None
    manager_id: uuid.UUID | None
    is_active: bool

    #: Расстояние до спрашивающего. 0 — сам спрашивающий; отступ узла в дереве —
    #: ``depth × 24px`` (§ Экран 7, § Spacing Scale).
    depth: int

    #: «Видит записей: {N}» в границах спрашивающего. Имя поля не ``count``
    #: намеренно: контракт-тест ``test_no_total_counters`` запрещает это имя во
    #: всём документе OpenAPI, и запрет здесь работает на нас.
    visible_records: int


class ActiveGrant(BaseModel):
    """Действующая выдача: кому, к какой записи, зачем и до какого момента."""

    model_config = ConfigDict(frozen=True)

    grant_id: uuid.UUID
    subject_id: uuid.UUID

    #: Короткое имя записи, а не юрлицо: сводка — это список, а не карточка.
    #: Полное юрлицо отдаётся рядом, чтобы строку можно было не обрезать (§ 0.2).
    subject_name: str
    subject_legal_name: str

    grantee_user_id: uuid.UUID
    grantee_name: str
    reason: str
    valid_to: datetime
    granted_by: uuid.UUID | None
    granted_by_name: str | None


class ManagerChangeImpact(BaseModel):
    """Кто и сколько записей перестанет видеть после смены руководителя."""

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    display_name: str
    records: int


async def team_tree(uow: UnitOfWork) -> list[TeamNode]:
    """Люди в границах видимости спрашивающего, отсортированные по уровню и имени.

    Возвращается **плоский** список с ``depth`` и ``manager_id``: дерево из него
    собирается однозначно, а вложенная схема в OpenAPI потребовала бы рекурсивной
    ссылки — то есть генератор типов на фронтенде отдал бы ``unknown``.
    """
    cursor = await uow.execute(_TREE_SQL)
    rows = await cursor.fetchall()
    return [
        TeamNode(
            user_id=row[0],
            email=str(row[1]),
            display_name=str(row[2]),
            is_active=bool(row[3]),
            manager_id=row[4],
            role=None if row[5] is None else str(row[5]),
            depth=int(row[6]),
            visible_records=int(row[7]),
        )
        for row in rows
    ]


async def visible_record_count(uow: UnitOfWork, user_id: UserId) -> int:
    """Сколько записей видит этот человек — в границах спрашивающего.

    Верхняя граница ответа — видимость спрашивающего, а не роль. См. докстроку
    модуля: это и есть мера против ``T-01-12-06``.
    """
    cursor = await uow.execute(_COUNT_SQL, (str(user_id),))
    row = await cursor.fetchone()
    return 0 if row is None else int(row[0])


async def active_grants(
    uow: UnitOfWork,
    *,
    subject_id: uuid.UUID | None = None,
    grantee_id: UserId | None = None,
) -> list[ActiveGrant]:
    """Действующие выдачи по записям, которые спрашивающий видит.

    Истёкшие в сводку не попадают — предикат тот же, что у ``app.can_see``,
    поэтому «исчезло из списка» и «перестало действовать» наступают в один и тот
    же момент, а не в два разных.
    """
    cursor = await uow.execute(
        _GRANTS_SQL,
        {
            "subject_id": None if subject_id is None else str(subject_id),
            "grantee_id": None if grantee_id is None else str(grantee_id),
        },
    )
    rows = await cursor.fetchall()
    return [
        ActiveGrant(
            grant_id=row[0],
            subject_id=row[1],
            subject_name=str(row[2]),
            subject_legal_name=str(row[3]),
            grantee_user_id=row[4],
            grantee_name=str(row[5]),
            reason=str(row[6]),
            valid_to=row[7],
            granted_by=row[8],
            granted_by_name=None if row[9] is None else str(row[9]),
        )
        for row in rows
    ]


async def manager_change_impact(
    uow: UnitOfWork, *, user_id: UserId, new_manager_id: UserId | None
) -> ManagerChangeImpact | None:
    """Кто потеряет видимость, если человека переставить, и сколько записей.

    ``None`` означает «никто ничего не потеряет» и покрывает три случая:
    у человека нет руководителя вовсе; руководитель не меняется; новый
    руководитель находится **под** прежним, то есть прежний продолжает видеть
    поддерево через него.

    Число считается под политикой спрашивающего — то есть предупреждение не
    может назвать записи, которых спрашивающий не видит.
    """
    cursor = await uow.execute(
        _IMPACT_SQL,
        {
            "user_id": str(user_id),
            "new_manager_id": None if new_manager_id is None else str(new_manager_id),
        },
    )
    row = await cursor.fetchone()
    if row is None:
        return None

    former_manager, display_name, still_sees = uuid.UUID(str(row[0])), str(row[1]), bool(row[2])
    if str(former_manager) == str(new_manager_id) or still_sees:
        return None

    records = await visible_record_count(uow, user_id)
    if records == 0:
        return None
    return ManagerChangeImpact(user_id=former_manager, display_name=display_name, records=records)
