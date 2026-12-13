"""Диалог в БД: сервер — его единственный владелец (``D-39``).

Отдельный модуль от :mod:`corecrm.app.ask.session`, и по той же причине, по
которой ``history_scale.py`` отделён от ``history_feed.py``: там живёт ПАТТЕРН
окна, перенесённый из движка и проверяемый чистыми функциями, здесь — SQL. Сведи
их — и модуль, про который узел вендоринга и узел слоёв утверждают «внутри нет
ни драйвера, ни движка», начал бы содержать запросы к трём таблицам.

**Транзакций на один вопрос ДВЕ, и это не оптимизация.** Первая (до потока)
читает окно и кладёт вопрос; вторая (после) дописывает ответ. Держать одну
открытую на всё время генерации значило бы удерживать соединение пула десятки
секунд — а на первом вопросе после подъёма контура это ~110 с (замер плана
02-14), при том что вопрос всё это время не делает с базой ничего.

**Вопрос ложится в историю ДО ответа, а не вместе с ним.** Оборванный поток
(``D-50``) иначе стирал бы и сам вопрос, и человек, вернувшись к панели, не
увидел бы, что спрашивал. Ход с ``answer is null`` — это «ответ не дошёл до
конца», состояние, а не дефект записи.

**Стирание не аудируется и это решение (``D-43``).** ``delete`` на обеих
таблицах выдан ревизией ``0012`` — единственным в фазе, — а триггера аудита на
них нет. «+ Новый диалог» стирает сессию вместе с историей: черновик остаётся
черновиком, и объём бессрочного журнала не растёт от каждого вопроса.

**Видимость держит БАЗА, а не эти запросы.** Ни один ``where`` ниже не
упоминает ни тенанта, ни автора: политика ревизии ``0012``
(``tenant_id = app.tenant_id AND user_id = app.actor_id``, ``USING`` и
``WITH CHECK``, ``force``) отфильтровывает строки до того, как их увидит
условие. Продублируй предикат здесь — и появилось бы второе место, где живёт
модель доступа; разойдясь с политикой, оно молчало бы (``D-44``).
"""

from __future__ import annotations

import uuid
from typing import Final, Literal, LiteralString

from corecrm.app.ask.session import AskSession, Turn
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.clients.chain import merge_chain
from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import ClientId

__all__ = [
    "CorpusState",
    "append_question",
    "complete_turn",
    "corpus_state",
    "open_dialogue",
    "reset_dialogue",
]

#: Состояние наблюдаемого корпуса клиента. **Перечисление из трёх значений, а не
#: пара булевых.**
#:
#: Пара «есть записи» × «есть спаны активной версии» даёт четыре комбинации, и
#: одна из них — спаны без записей — состоянием не является: отвечать по такому
#: корпусу можно, и называть его отдельно означало бы завести ветку, которая
#: ничего не меняет. Перечисление сворачивает её в ``ready`` по построению
#: (см. :func:`corpus_state`), а не по договорённости не проверять.
#:
#: ``not-indexed`` — утверждение об ИНДЕКСЕ, ``empty`` — об АРХИВЕ. До плана
#: ``02-27`` оба назывались одним словом, и человеку, у которого архив ещё не
#: нарезан, сервер сообщал «в архиве нет ни одной записи» — при живой строке
#: охвата «1 248 событий с марта 2023» на том же экране (``WR-04``).
CorpusState = Literal["ready", "empty", "not-indexed"]

#: Есть ли у клиента хоть один фрагмент, по которому вообще можно отвечать.
#:
#: **Этот запрос — исполнение ``ACCESS-05``/``D-07``, а не оптимизация.** Право
#: проверяется на уровне КЛИЕНТА и ДО retrieval: воркер читает корпус с
#: видимостью на ВЕСЬ ТЕНАНТ (он единственный, кому это законно, ``D-19``) и
#: увидел бы фрагменты клиента, которого спрашивающий не видит. Значит отсечь
#: обязан API, и отсечь до вызова.
#:
#: **Невидимый клиент и несуществующий идентификатор дают один и тот же ответ по
#: построению, а не по проверке.** Запрос не спрашивает «существует ли клиент»:
#: RESTRICTIVE-политика ``visibility`` на ``public.content_span`` (ревизия
#: ``0008``) отфильтровывает строки до ``where``, поэтому оба случая выполняют
#: ОДИН И ТОТ ЖЕ SQL и оба дают пусто. Отдельная ветка «такого клиента нет» и
#: стала бы тем местом, где два ответа однажды разойдутся (``D-18``).
#:
#: ``limit 1`` вместо ``count(*)``: сколько именно фрагментов у клиента — это
#: число, которого вопрос не задавал, а гейт запретов на ``count`` в пакете
#: запросов существует ровно затем, чтобы такие числа не появлялись по привычке.
#:
#: **Соединение с ТЕКУЩЕЙ версией расшифровки — часть фильтра, а не украшение.**
#: Перепрогон звонка кладёт новые фрагменты со сдвигом ``ord`` при ТОЙ ЖЕ версии
#: нарезки (она одна на весь продукт, а ревизия транскрипта своя у каждого
#: звонка), и прежние остаются лежать рядом ради ранее выданных ссылок. Без
#: соединения этот запрос ответил бы «отвечать есть чем» по фрагментам
#: расшифровки, которую сам продукт объявил устаревшей, — то есть по тексту,
#: которого в корпусе ASK уже нет. Состояние ``ready`` при пустом корпусе хуже
#: ``not-indexed``: человек спрашивает и получает «не нашлось».
#:
#: Источники без звука проходят: у письма, заметки и документа строки звонка нет
#: вовсе, ``c.id`` приходит ``null``. Согласие всех четырёх мест фильтрации
#: версии нарезки стережёт ``tests/boundary/test_current_transcript_join.py``.
_HAS_ACTIVE_SPANS: Final[LiteralString] = """
select 1
  from public.content_span s
  left join app.call c
         on c.tenant_id = s.tenant_id and c.interaction_id = s.source_id
  left join app.call_transcript t
         on t.tenant_id = c.tenant_id and t.call_uuid = c.id and t.is_current
 where s.subject_id = any(%(client_ids)s::uuid[])
   and s.record_class = 'observed'
   and s.chunker_version = %(chunker_version)s
   and (c.id is null or s.ord between t.ord_from and t.ord_to)
 limit 1
"""

#: Есть ли у клиента хоть одна ВИДИМАЯ запись ленты.
#:
#: **Читается та же таблица, по которой панель считает пару охвата**
#: (``app/queries/history_scale.py``), и это единственная причина, по которой
#: запрос существует. Расхождение ``WR-04`` было ровно в том, что сервер судил
#: об архиве по ``content_span``, а человек видел на экране число из
#: ``history_event``: одно утверждение об архиве против другого, оба на одном
#: экране, и проверить их было нечем.
#:
#: Тенант и автора запрос не упоминает по той же причине, что и все остальные в
#: этом модуле: видимость держит политика ревизии ``0005``, и невидимая строка
#: не доходит до ``where``. Поэтому новое состояние не становится оракулом
#: существования — невидимый клиент даёт пусто ЗДЕСЬ ТОЖЕ.
_HAS_RECORDS: Final[LiteralString] = """
select 1
  from public.history_event e
 where e.client_id = any(%(client_ids)s::uuid[])
 limit 1
"""

#: Взять активную сессию пары «автор, клиент» или завести её.
#:
#: ``on conflict do nothing`` плюс повторное чтение, а не «прочитать и вставить»:
#: между двумя запросами помещается второй вопрос того же человека из соседней
#: вкладки, и он получил бы вторую сессию — при уникальности
#: ``(tenant_id, user_id, client_id)`` это ошибка целостности на ровном месте.
#:
#: ``app.actor_id`` читается ИЗ КОНТЕКСТА транзакции, а не принимается
#: аргументом. Автор диалога — тот, от чьего имени открыта транзакция, и
#: возможность передать сюда чужой идентификатор была бы возможностью завести
#: диалог от чужого имени. ``WITH CHECK`` политики это всё равно отвергнет, но
#: отвергать нечего, если передать нечего.
_OPEN_SESSION: Final[LiteralString] = """
with created as (
  insert into app.ask_session (id, tenant_id, user_id, client_id)
  values (%(session_id)s::uuid,
          current_setting('app.tenant_id')::uuid,
          current_setting('app.actor_id')::uuid,
          %(client_id)s::uuid)
  on conflict (tenant_id, user_id, client_id) do nothing
  returning id
)
select id from created
union all
select s.id from app.ask_session s where s.client_id = %(client_id)s::uuid
limit 1
"""

#: Окно последних ходов. Порядок восстанавливается вызывающим.
#:
#: Читается ПОСЛЕДНИЕ N по убыванию ``ord`` — форма, под которую заведён индекс
#: ``ask_turn_session_ord_idx``. Ходы без ответа в окно не берутся: оборванный
#: поток не должен подавать модели вопрос, на который она не отвечала, как
#: состоявшийся ход диалога.
_WINDOW: Final[LiteralString] = """
select t.question, t.answer
  from app.ask_turn t
 where t.session_id = %(session_id)s::uuid
   and t.answer is not null
 order by t.ord desc
 limit %(window)s
"""

#: Номер следующего хода и сам ход одним оператором.
#:
#: ``coalesce(max(ord) + 1, 0)`` внутри INSERT, а не отдельным SELECT: между
#: «узнать номер» и «вставить» помещается второй вопрос, и оба получили бы один
#: номер — то есть нарушение ``ask_turn_ord_uq`` вместо диалога.
_APPEND: Final[LiteralString] = """
insert into app.ask_turn (id, tenant_id, user_id, session_id, ord, question)
select %(turn_id)s::uuid,
       current_setting('app.tenant_id')::uuid,
       current_setting('app.actor_id')::uuid,
       %(session_id)s::uuid,
       coalesce(max(t.ord) + 1, 0),
       %(question)s
  from app.ask_turn t
 where t.session_id = %(session_id)s::uuid
returning ord
"""

#: Дописать ответ в уже лежащий ход.
_COMPLETE: Final[LiteralString] = """
update app.ask_turn
   set answer = %(answer)s
 where id = %(turn_id)s::uuid
"""

#: Стереть диалог целиком (``D-42``).
#:
#: Ходы уезжают каскадом внешнего ключа, но удаляются они и ЯВНО, первым
#: запросом: каскад исполняется системой и политику не спрашивает, а путь под
#: RLS обязан существовать, а не подменяться механизмом, который её обходит.
_ERASE_TURNS: Final[LiteralString] = """
delete from app.ask_turn t where t.session_id in (
  select s.id from app.ask_session s where s.client_id = %(client_id)s::uuid
)
"""

_ERASE_SESSION: Final[LiteralString] = """
delete from app.ask_session s where s.client_id = %(client_id)s::uuid
"""


async def corpus_state(uow: UnitOfWork, client_id: ClientId) -> CorpusState:
    """Состояние ВИДИМОГО наблюдаемого корпуса (``ACCESS-05``, ``D-48``, ``WR-04``).

    Три различимых состояния вместо прежних двух:

    * ``ready`` — есть спаны активной версии, вопрос уходит воркеру;
    * ``not-indexed`` — записи есть, спанов активной версии нет: архив есть, а
      поиска по нему пока нет;
    * ``empty`` — видимых записей нет вовсе.

    **Порядок запросов несущий, и он же — цена правки.** Спаны спрашиваются
    ПЕРВЫМИ, поэтому обычный путь (корпус готов) стоит ровно один запрос — тот
    самый, что стоял здесь до плана ``02-27``. Второй запрос платится только на
    отказных путях, где модель всё равно не зовётся, то есть там, где сэкономлен
    ход генерации целиком. Тот же порядок сворачивает четвёртую комбинацию —
    спаны без записей ленты — в ``ready``: отвечать по такому корпусу можно, и
    отдельным состоянием он не является.

    **Граница видимости не двигается ни на шаг.** Оба запроса идут через порт
    ``UnitOfWork``, то есть под теми же политиками: невидимый клиент даёт пусто
    в ОБОИХ, значит его состояние — ``empty``, ровно как у несуществующего
    идентификатора. Новое состояние не может стать оракулом существования
    (``D-18``) по построению, а не потому, что кто-то не забыл про ветку.

    **Скоуп обоих запросов — ЦЕПОЧКА ОБЪЕДИНЕНИЙ карточки**
    (:mod:`corecrm.app.clients.chain`, ``D-10-25`` исход 1), и это рубеж
    ``ACCESS-05``, а не удобство: именно отсюда берётся «отсечь обязан API, и
    отсечь до вызова». Цепочка разрешается ПОД ВИДИМОСТЬЮ СПРАШИВАЮЩЕГО, и
    ровно тот же список уезжает воркеру полем ``chain_ids`` — значит в store,
    который соберётся под этот вопрос, не может попасть фрагмент карточки,
    которой спрашивающий не видит. Разреши цепочку воркер сам (он читает базу с
    видимостью на ВЕСЬ ТЕНАНТ, ``D-19``) — и один store с полной цепочкой
    отвечал бы ВСЕМ, включая тех, кто поглощённую сторону видеть не должен.

    Без этого скоупа карточка, поглотившая архив, сообщала бы ``empty`` при
    тысяче записей в этом самом архиве — то есть панель вопроса отказывалась бы
    отвечать по истории, которую лента на том же экране показывает.
    """
    scope = list(await merge_chain(uow, client_id))
    spans = await uow.execute(
        _HAS_ACTIVE_SPANS,
        {"client_ids": scope, "chunker_version": ACTIVE_CHUNKER_VERSION},
    )
    if await spans.fetchone() is not None:
        return "ready"

    records = await uow.execute(_HAS_RECORDS, {"client_ids": scope})
    return "not-indexed" if await records.fetchone() is not None else "empty"


async def reset_dialogue(uow: UnitOfWork, client_id: ClientId) -> None:
    """Стереть диалог по клиенту вместе со всей историей (``D-42``, ``D-43``).

    Накопления диалогов нет: «+ Новый диалог» не архивирует прежний, а стирает.
    Аудита у этого действия нет намеренно — обе таблицы стоят в ``NOT_AUDITED``
    с письменной причиной.
    """
    await uow.execute(_ERASE_TURNS, {"client_id": str(client_id)})
    await uow.execute(_ERASE_SESSION, {"client_id": str(client_id)})


async def open_dialogue(uow: UnitOfWork, client_id: ClientId) -> tuple[uuid.UUID, AskSession]:
    """Открыть (или продолжить) диалог и прочитать окно ходов.

    Возвращает идентификатор сессии и :class:`~corecrm.app.ask.session.AskSession`
    — то есть уже применённое окно, а не всю историю. Обрезать её здесь, в SQL,
    было бы вторым местом, где живёт число ``HISTORY_WINDOW_TURNS``; ``limit``
    ниже берёт с запасом ту же величину, но решение «сколько видит модель»
    остаётся у одного владельца.
    """
    opened = await uow.execute(
        _OPEN_SESSION, {"session_id": str(uuid.uuid4()), "client_id": str(client_id)}
    )
    row = await opened.fetchone()
    if row is None:  # pragma: no cover — union all с insert всегда даёт строку
        raise RuntimeError("сессия диалога не открылась и не нашлась — это невозможно")
    session_id = uuid.UUID(str(row[0]))

    from corecrm.app.ask.session import HISTORY_WINDOW_TURNS

    read = await uow.execute(
        _WINDOW, {"session_id": str(session_id), "window": HISTORY_WINDOW_TURNS}
    )
    rows = await read.fetchall()
    # Читается по УБЫВАНИЮ (индекс), а показывается по возрастанию: диалог
    # инжектируется в том порядке, в котором происходил.
    turns = [Turn(question=str(item[0]), answer=str(item[1])) for item in reversed(rows)]
    return session_id, AskSession(turns)


async def append_question(
    uow: UnitOfWork, *, session_id: uuid.UUID, question: str
) -> tuple[uuid.UUID, int]:
    """Положить вопрос в историю и вернуть ``(id хода, его номер)``."""
    turn_id = uuid.uuid4()
    result = await uow.execute(
        _APPEND,
        {"turn_id": str(turn_id), "session_id": str(session_id), "question": question},
    )
    row = await result.fetchone()
    if row is None:  # pragma: no cover — insert ... returning всегда даёт строку
        raise RuntimeError("ход диалога не записался — вопрос потерян")
    return turn_id, int(row[0])


async def complete_turn(uow: UnitOfWork, *, turn_id: uuid.UUID, answer: str) -> None:
    """Дописать ответ в ход. Оборванный поток оставляет ``answer`` пустым."""
    await uow.execute(_COMPLETE, {"turn_id": str(turn_id), "answer": answer})
