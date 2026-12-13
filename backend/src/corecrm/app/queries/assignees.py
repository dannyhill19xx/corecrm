"""«Кому можно назначить запись» — третья read-поверхность про людей.

**Зачем понадобилась третья.** Ни одна из двух существующих не годится под
переназначение ответственного, и обе не годятся по разным причинам:

* ``GET /api/settings/team`` (``queries/team.py``) требует ``user:read``, а у
  роли ``manager`` его нет (``app/defaults.py``) — при том что ``client:update``
  у неё есть. Менеджер получил бы 403 на списке, который нужен ему, чтобы
  выполнить действие, которое ему разрешено;
* ``GET /api/clients/facets/responsible`` (``queries/facets.py``) отдаёт
  поддерево **∩ владельцев видимых записей** — то есть коллега, у которого
  записей ещё нет, в список не попадает. А переназначить надо именно на него.

**Три отличия от фасета, каждое осознанное.**

1. **Соединения с ``public.client`` в составе списка НЕТ.** У фасета оно
   несущее: фильтр по человеку, у которого нет записей, не сужает ничего.
   Здесь оно было бы дефектом: назначение — это как раз выдача первой записи
   тому, у кого их нет.
2. **Порога «меньше двух — не показывать» НЕТ** (``facets.py:41``, ``facets.py:99``).
   Порог — свойство фильтра: выпадающий список из одного элемента сообщает, что
   фильтровать не по чему. У назначения смысл обратный — список из одного
   человека (себя) означает «переназначить некому», и это законный ответ, а не
   повод спрятать элемент управления.
3. **Фильтр ``u.is_active`` ЕСТЬ.** Уволенный человек остаётся в дереве
   подчинения (строка не удаляется — на неё ссылается история), но назначить
   ему работу нельзя. Это не отказ прав, а дефект данных, и предотвращается он
   здесь, а не текстом отказа команды.

**Полномочие и состав — две разные половины, и обе несущие.** Состав списка
ограничен поддеревом спрашивающего; право спрашивать вообще — тем, что
спрашивающий владеет записью по модели видимости D-17, а не тем, что ему её
показали временно через ``app.record_grant``. Без второй половины обладатель
временной выдачи получил бы перечень чужих подчинённых, не имея права на
переназначение вовсе.

``public.client`` читается **под своими политиками**: RESTRICTIVE-политика
ревизии ``0005`` уже отсекла невидимое, поэтому второго условия видимости в
тексте запроса нет и быть не должно — второе место, где написан тот же предикат,
это второе место, где он может разойтись с первым (тот же довод в
``facets.py:57-62`` и ``access_grant.py:95-100``).

**Довод выше применён и к архиву.** До правки он был декларацией: предикат
«карточка не в архиве» стоял и здесь, и в ``client_card.py`` дважды — три места
на одно правило (``01-REVIEW § WR-15``). Теперь он объявлен один раз
(:data:`~corecrm.app.queries.client_card.ACTIVE_CLIENT`) и импортируется.

**Существование карточки проверяет проба, а не полный запрос карточки.** Запрос
карточки собирает агрегат контактных лиц, боковое соединение с определениями
кастомных полей и подзапрос маскировки ссылок — и всё это выбрасывалось ради
одного ``is None``. Проба :data:`_EXISTS_SQL` спрашивает ровно то, что нужно, и
под теми же политиками. Различение осталось прежним и наблюдаемо тем же:
``None`` — «нет или не видно» (``404``), ``[]`` — «видно, но назначать некому»
(``200``).

Ни роли, ни счётчиков, ни признака «это вы» в элементе списка нет: каждое из
трёх — отдельный канал утечки (дословный довод ``facets.py:44-54``). Поддерево
спрашивающему известно и так, по построению D-17; штат за его пределами не
раскрывается вовсе.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.client_card import ACTIVE_CLIENT
from corecrm.domain.ids import ClientId

__all__ = ["AssigneeOption", "assignable_responsibles"]

#: Предикат «поддерево спрашивающего». Тот же GUC, что во всех политиках проекта.
_ACTOR: Final[LiteralString] = "nullif(current_setting('app.actor_id', true), '')::uuid"

#: Проба существования карточки — под теми же политиками, что и всё остальное.
#:
#: ``select 1`` и ничего больше: вопрос здесь ровно один — «эта карточка вообще
#: есть и видна». Ответ на него отличает ``404`` от ``200 []``, и различать эти
#: два случая обязан обработчик маршрута, а не сам список (см. докстроку
#: :func:`assignable_responsibles`).
_EXISTS_SQL: Final[LiteralString] = (
    f"select 1 from public.client where id = %(client_id)s and {ACTIVE_CLIENT}"
)


class AssigneeOption(BaseModel):
    """Человек, которому можно передать запись: идентификатор и имя. Ничего больше.

    Ни роли, ни числа записей, ни признака «это вы» — см. докстроку модуля.
    """

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    display_name: str


#: Поддерево спрашивающего, если запись действительно его; иначе пусто.
#:
#: Внешний ``exists`` — это **полномочие**: карточка читается под своими
#: политиками, а строка ``app.user_subtree(ancestor = актор,
#: descendant = текущий ответственный)`` отделяет владение по дереву от временной
#: выдачи ``app.record_grant``. Свойство закреплено узлом
#: ``test_responsible.py::test_a_temporary_grantee_cannot_take_the_record`` и
#: проверено срывом: без этого блока обладатель выдачи получает своё поддерево.
#:
#: Внутренняя выборка — **состав**: потомки спрашивающего, включая его самого
#: (пара ``(x, x, 0)`` есть в замыкании по построению). Соединения с
#: ``public.client`` здесь нет намеренно — см. отличие 1 в докстроке модуля.
_ASSIGNABLE_SQL: Final[LiteralString] = f"""
select coalesce(
         jsonb_agg(jsonb_build_object('user_id', o.id, 'display_name', o.display_name)
                   order by o.display_name, o.id),
         '[]'::jsonb)
  from (
    select distinct u.id, u.display_name
      from app.user_subtree s
      join app.app_user u
        on u.tenant_id = s.tenant_id and u.id = s.descendant_id
     where s.ancestor_id = {_ACTOR}
       and u.is_active
       and exists (
         select 1
           from public.client card
          where card.id = %(client_id)s
            and card.{ACTIVE_CLIENT}
            and exists (
              select 1
                from app.user_subtree owns
               where owns.tenant_id = card.tenant_id
                 and owns.ancestor_id = {_ACTOR}
                 and owns.descendant_id = card.responsible_user_id))
  ) o
"""


async def _card_is_there(uow: UnitOfWork, client_id: ClientId) -> bool:
    """Есть ли такая карточка и видна ли она спрашивающему.

    Приватная и намеренно: снаружи это не отдельный вопрос. Единственный её
    потребитель — :func:`assignable_responsibles`, и ответ она даёт не наружу, а
    в выбор между ``None`` и ``[]``.
    """
    cursor = await uow.execute(_EXISTS_SQL, {"client_id": str(client_id)})
    return await cursor.fetchone() is not None


async def assignable_responsibles(
    uow: UnitOfWork, client_id: ClientId
) -> list[AssigneeOption] | None:
    """Люди, которым спрашивающий вправе передать эту запись.

    ``None`` — карточки нет **или** она не видна: различить эти два случая
    нельзя и не нужно (D-18, правило 4), и обработчик маршрута отвечает на них
    одним и тем же 404.

    Пустой список — карточка есть, а назначать некому. Почему именно некому,
    список не объясняет: «не моей ветки» и «в ветке никого, кроме меня» дают один
    ответ, и это свойство, а не недосказанность.
    """
    if not await _card_is_there(uow, client_id):
        return None
    cursor = await uow.execute(_ASSIGNABLE_SQL, {"client_id": str(client_id)})
    row = await cursor.fetchone()
    rows = [] if row is None else list(row[0])
    return [AssigneeOption.model_validate(raw) for raw in rows]
