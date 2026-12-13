"""Фасет «Ответственный» — фильтр, который не раскрывает штат.

**Проблема, ради которой существует модуль.** Выпадающий фильтр, наполненный
всеми сотрудниками контура, — это оракул: менеджер видит, что у Петрова есть
клиенты, не видя ни одного из них (`Pitfall 7`, UI-SPEC § Экран 8 правило 6).
Утечка происходит не через выборку, а через **состав элемента управления**, и ни
одна политика БД её не закрывает: список людей строится другим запросом.

**Определение фасета.** Поддерево спрашивающего ∩ владельцы **видимых** записей.
Обе половины несущие и обе проверяются:

* пересечение с ``app.user_subtree`` не даёт попасть в фасет никому, кроме
  подчинённых спрашивающего, — в том числе владельцу записи, доступ к которой
  выдан временно (``app.record_grant``). Иначе одна выдача доступа раскрывала бы
  существование её владельца;
* фильтрация ``public.client`` политикой не даёт попасть в фасет подчинённому,
  у которого записей нет вовсе, — иначе фасет превращался бы в оргструктуру.

**Один человек в фасете — это не фильтр.** Функция возвращает **пустой список**,
и интерфейс не рендерит элемент вовсе. Пустой выпадающий список хуже
отсутствующего: он сообщает, что фильтр существует и что существует то, по чему
фильтровать.

Счётчиков рядом с именами нет и не будет: «Пётр Ильин (12)» раскрывает объём
чужой работы ровно так же, как запрещённое «показано 12 из 40».
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork

__all__ = ["ResponsibleOption", "responsible_facet"]

#: Меньше этого числа людей фасет не показывается. Ровно один человек — это сам
#: спрашивающий: пара ``(x, x, 0)`` есть в замыкании по построению.
MIN_OPTIONS: Final = 2


class ResponsibleOption(BaseModel):
    """Человек в фасете: идентификатор и имя. Ничего больше.

    Ни роли, ни числа записей, ни признака «это вы»: каждое из трёх — отдельный
    канал утечки, а фасету для работы хватает имени.
    """

    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    display_name: str


#: Пересечение поддерева с владельцами видимых записей.
#:
#: ``public.client`` читается **под своими политиками**: RESTRICTIVE-политика
#: ревизии `0005` уже отсекла невидимое, поэтому здесь нет и не должно быть
#: второго условия видимости — второе место, где написан тот же предикат, это
#: второе место, где он может разойтись с первым.
#:
#: Соединение с ``app.user_subtree`` — это и есть «∩ поддерево». Оно идёт по
#: первичному ключу замыкания ``(tenant_id, ancestor_id, descendant_id)``.
#:
#: ``archived_at is null`` — убранная карточка не удерживает своего владельца в
#: фасете: иначе фасет пережил бы последнюю видимую запись человека.
_FACET_SQL: Final[LiteralString] = """
select coalesce(
         jsonb_agg(jsonb_build_object('user_id', o.id, 'display_name', o.display_name)
                   order by o.display_name, o.id),
         '[]'::jsonb)
  from (
    select distinct u.id, u.display_name
      from public.client c
      join app.app_user u
        on u.tenant_id = c.tenant_id and u.id = c.responsible_user_id
      join app.user_subtree s
        on s.tenant_id = c.tenant_id
       and s.ancestor_id = nullif(current_setting('app.actor_id', true), '')::uuid
       and s.descendant_id = c.responsible_user_id
     where c.archived_at is null
  ) o
"""


async def responsible_facet(uow: UnitOfWork) -> list[ResponsibleOption]:
    """Люди, по которым спрашивающему имеет смысл фильтровать список.

    Пустой список означает «фасет не показывать». Это относится и к случаю
    «записей нет вовсе», и к случаю «все записи мои»: в обоих фильтр не сужает
    ничего, а его присутствие на экране — сообщение о том, чего человек не видит.
    """
    cursor = await uow.execute(_FACET_SQL)
    row = await cursor.fetchone()
    rows = [] if row is None else list(row[0])
    options = [ResponsibleOption.model_validate(raw) for raw in rows]
    return options if len(options) >= MIN_OPTIONS else []
