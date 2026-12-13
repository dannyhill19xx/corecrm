"""«На сегодня» и просроченные — ОДИН запрос, две группы, скоуп политикой.

TASK-02 («список на сегодня») и половина TASK-01 («просроченные видны
отдельно») закрываются одним обращением к базе. Читается оно под транзакцией
СПРАШИВАЮЩЕГО ЧЕЛОВЕКА — не агента и не служебного актора.

## Почему ОДИН запрос, а не два

Две группы — это не два списка, а один, разрезанный границей суток. Два
запроса дали бы две транзакции и два разных момента «сегодня»; полночь между
ними породила бы задачу, которой нет ни в одной группе (или есть в обеих) — и
это ровно тот дефект, который потом ищут неделю, потому что воспроизводится он
раз в сутки. Граница считается ОДИН раз, часами базы, и обе группы режутся ею.

## Скоуп — ПОЛИТИКА, а не фильтр в Python

``join public.client`` под транзакцией спрашивающего и есть скоуп:
RESTRICTIVE-политика ``visibility`` ревизии ``0005`` отфильтровывает невидимого
клиента ДО того, как строка задачи попадёт в результат (P5-17, правило D-18).
Второго предиката видимости в Python здесь нет намеренно — он был бы вторым
источником правды и разошёлся бы с политикой на первой правке. Прецедент и
довод дословно — ``queries/agent_runs.py``.

Соединение ВНУТРЕННЕЕ: задача по карточке, которой не видно, не попадает в
список и не сообщает о своём существовании ни строкой, ни единицей в счёте.
Замена ``join`` на ``left join`` обязана немедленно покрасить узел
``test_a_task_on_an_invisible_card_is_in_neither_band``.

## «Сегодня» — в поясе ТЕНАНТА, а не сервера

``app.tenant.timezone`` существует с ревизии ``0001``, объявлен ``not null`` и
имеет умолчание ``Europe/Moscow`` — то есть «пояса у тенанта нет» состояния не
существует, и придумывать запасное умолчание не нужно (проверено схемой
2026-09-07). Строка читается той же транзакцией: политика ``tenant_isolation``
на ``app.tenant`` отдаёт ровно одну строку — свою.

Сервер и тенант расходятся на часы, и это наблюдаемо: контейнер базы живёт в
UTC, а «срок 5 августа» у московского тенанта кончается в 21:00 UTC. Считай мы
сутки часами сервера, задача три часа в сутки лежала бы не в той полосе.

## Счётчик навигации отдаётся ТЕМ ЖЕ ответом — списком

Экран 21 подписывает пункт навигации «Задачи, {N} на сегодня». Отдельного
числового поля рядом со списком **нет намеренно**: оно было бы вторым домом
факта, который список уже держит, и разошлось бы с ним в первый же день, когда
список станет страничным. Второго запроса при этом не платится — а именно это
и требовалось: ``len(today)`` считает клиент по тому же телу.

Запрещённых имён (``total``, ``count``, ``total_count``, ``results_count``) в
схеме нет и по этой причине быть не может: считать нечего — есть сам список
(гейт ``tests/boundary/test_openapi_contract.py``).

## TASK-03 без единой новой колонки

«Кто поставил задачу» — это ``app.action_log.actor_kind`` действия, которым она
поставлена, а связь даёт ``audit.change_log``: триггер ``zz_audit`` пишет строку
``op = 'I'`` с ``row_id`` задачи и ``action_id`` действия. Соединение ЛЕВОЕ и
обе колонки ``| None``: задача, у которой не нашлось действия, сегодня
недостижима (единственный путь записи — команда, гарантия 1
``commands/base.py``), но выдуманное ``'human'`` приписало бы ей автора, которого
не было. ``None`` честнее: интерфейс на нём не рисует ни монограммы, ни рельса.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.history_feed import AgentFact, span_provenance
from corecrm.domain.ids import ClientId

__all__ = ["TaskItem", "TodayTasks", "today_tasks"]

#: Имя команды, чьё действие поставило задачу. Литерал здесь один раз и рядом с
#: запросом, который его читает: ``audit.change_log`` знает только таблицу и
#: строку, а «какой командой» — это уже журнал.
_TASK_TABLE: Final[LiteralString] = "app.task"

#: Границы суток тенанта, посчитанные ЧАСАМИ БАЗЫ и в поясе тенанта.
#:
#: ``now() at time zone t.timezone`` даёт локальное время без зоны;
#: ``date_trunc('day', …)`` режет его по местной полуночи; обратное
#: ``at time zone t.timezone`` возвращает момент. Два преобразования подряд — не
#: избыточность: без них полночь считалась бы по UTC, и у московского тенанта
#: три часа суток лежали бы не в той полосе.
#:
#: ``app.tenant`` читается той же транзакцией и отдаёт ровно одну строку —
#: политика ``tenant_isolation`` ревизии ``0001`` сравнивает ``id`` с GUC.
_BOUNDS: Final[LiteralString] = """
  bounds as (
    select (date_trunc('day', now() at time zone t.timezone))
             at time zone t.timezone                              as day_start,
           (date_trunc('day', now() at time zone t.timezone) + interval '1 day')
             at time zone t.timezone                              as day_end
      from app.tenant t
     where t.deleted_at is null
  )
"""

#: Обе полосы экрана 21 ОДНИМ проходом.
#:
#: Отбор — ``closed_at is null and due_at < day_end``, то есть ровно предикат
#: частичного индекса ``task_tenant_due_open_ix`` плюс диапазон по его второй
#: колонке. Полоса вычисляется ``case``-ом уже над отобранным: делить это на два
#: запроса значило бы два раза пройти тот же индекс и два раза спросить «сколько
#: сейчас времени».
#:
#: ``left join`` к аудиту и журналу — довод в докстроке модуля. Порядок
#: ``order by`` совпадает с индексом, поэтому сортировка достаётся даром на
#: длинном списке.
_TODAY_SQL: Final[LiteralString] = f"""
with{_BOUNDS}
select k.id,
       k.title,
       u.display_name,
       k.due_at,
       k.closed_at,
       k.span_id,
       k.client_id,
       c.short_name,
       a.actor_kind,
       (k.due_at < b.day_start) as overdue
  from app.task k
  join public.client c on c.tenant_id = k.tenant_id and c.id = k.client_id
  cross join bounds b
  left join app.app_user u on u.tenant_id = k.tenant_id and u.id = k.assignee_user_id
  left join lateral (
    select l.actor_kind
      from audit.change_log ch
      join app.action_log l on l.tenant_id = ch.tenant_id and l.id = ch.action_id
     where ch.tenant_id = k.tenant_id
       and ch.table_name = '{_TASK_TABLE}'
       and ch.row_id = k.id
       and ch.op = 'I'
     order by ch.id
     limit 1
  ) a on true
 where k.closed_at is null
   and k.due_at < b.day_end
 order by k.due_at, k.id
"""


class TaskItem(BaseModel):
    """Строка списка «На сегодня» — ровно то, из чего экран 21 рисует строку.

    Имена полей — из принятого контракта (``06-UI-SPEC`` § Задача), а не из
    схемы хранения: контракт прямо объявляет себя «формой, а не хранением».
    Отсюда ``text`` при колонке ``title`` и ``assignee`` при
    ``assignee_user_id`` — интерфейс показывает ИМЯ исполнителя, а не его
    идентификатор.
    """

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID

    #: Что сделать. Колонка называется ``title``; здесь — ``text``, потому что
    #: так называет поле принятый контракт экрана.
    text: str

    #: Имя исполнителя. ``None`` — учётки не существует; такого сегодня не
    #: бывает (композитный внешний ключ), но выдуманное имя было бы хуже пустого.
    assignee: str | None

    due_at: datetime

    #: Всегда ``None`` в этом ответе: обе полосы отбирают только незакрытые.
    #: Ключ тем не менее объявлен — его требует контракт строки задачи, и
    #: необязательным он быть не может (гейт
    #: ``test_no_response_model_declares_a_key_the_server_always_sends_as_optional``).
    closed_at: datetime | None

    #: ``'human'`` · ``'agent'`` · ``None``. Третье значение — «действия,
    #: поставившего задачу, в журнале нет»; см. докстроку модуля.
    actor_kind: str | None

    #: Факт, из которого выросла задача. У задачи АГЕНТА не бывает пустым
    #: (P6-21) — рубеж стоит в объявленном праве ``task.create``. У задачи
    #: человека пуст законно.
    fact: AgentFact | None

    #: Карточка, к которой относится задача: клик из списка ведёт в неё.
    client_id: uuid.UUID
    client_name: str


class TodayTasks(BaseModel):
    """Две полосы экрана 21 в одном теле. Пустая полоса не рисуется вовсе."""

    model_config = ConfigDict(frozen=True)

    #: Срок раньше начала сегодняшних суток тенанта, не закрыта.
    overdue: list[TaskItem]

    #: Срок внутри сегодняшних суток тенанта, не закрыта. Задача со сроком
    #: ЗАВТРА не попадает никуда: экран называется «На сегодня».
    today: list[TaskItem]


async def today_tasks(uow: UnitOfWork) -> TodayTasks:
    """Обе полосы одним запросом плюс батч провенанса на все факты сразу.

    Обращений к базе ровно два, и второе делается только при наличии хотя бы
    одной ссылки: список без агентских задач стоит один запрос.

    Провенанс разрешается ЧУЖИМ читателем
    (:func:`~corecrm.app.queries.history_feed.span_provenance`), а не своим
    запросом: правило «фрагмент разрешается только в истории своего клиента»
    обязано жить в одном месте — второе разошлось бы с первым молча. Ссылки
    группируются по клиенту, потому что именно клиент и есть скоуп разрешения.
    """
    cursor = await uow.execute(_TODAY_SQL)
    rows = list(await cursor.fetchall())

    wanted: dict[str, set[str]] = {}
    for row in rows:
        if row[5] is not None:
            wanted.setdefault(str(row[6]), set()).add(str(row[5]))

    resolved: dict[str, object] = {}
    for client_id, span_ids in wanted.items():
        found = await span_provenance(uow, ClientId(uuid.UUID(client_id)), sorted(span_ids))
        resolved.update(found)

    overdue: list[TaskItem] = []
    today: list[TaskItem] = []
    for row in rows:
        (overdue if bool(row[9]) else today).append(_item(row, resolved))
    return TodayTasks(overdue=overdue, today=today)


def _item(row: tuple[object, ...], resolved: dict[str, object]) -> TaskItem:
    """Строка результата → строка списка.

    ``claim`` факта пуст НАМЕРЕННО, и это не пропуск. Подпись к цитате у задачи
    — сам её текст, стоящий строкой выше в той же карточке; вторая его копия в
    ``claim`` положила бы одну фразу дважды в одно тело. Блок факта экрана 21 —
    это «где · когда · версия нарезки» плюс цитата, строки подписи в нём нет.
    """
    span_id = None if row[5] is None else uuid.UUID(str(row[5]))
    fact: AgentFact | None = None
    if span_id is not None:
        found = resolved.get(str(span_id))
        found_map = found if isinstance(found, dict) else {}
        when = found_map.get("when")
        fact = AgentFact(
            span_id=span_id,
            claim="",
            quote=found_map.get("quote"),
            where=found_map.get("where"),
            when=None if when is None else datetime.fromisoformat(str(when)),
            chunker_version=found_map.get("chunker_version"),
            # Страница приезжает тем же батчем: провенанс факта у задачи — та же
            # форма и тот же запрос, что у обоснования хода в ленте. Пропустить
            # её здесь значило бы получить «Из документов» на одном экране и
            # «в документ» на соседнем.
            page=found_map.get("page"),
            # Момент разговора — тем же батчем и по тому же доводу: пропусти его
            # здесь, и блок факта задачи повёл бы «в звонок», пока строка
            # обоснования в ленте ведёт на минуту разговора.
            ts_from=found_map.get("ts_from"),
        )
    return TaskItem(
        id=uuid.UUID(str(row[0])),
        text=str(row[1]),
        assignee=None if row[2] is None else str(row[2]),
        due_at=row[3],  # type: ignore[arg-type]
        closed_at=row[4],  # type: ignore[arg-type]
        actor_kind=None if row[8] is None else str(row[8]),
        fact=fact,
        client_id=uuid.UUID(str(row[6])),
        client_name=str(row[7]),
    )
