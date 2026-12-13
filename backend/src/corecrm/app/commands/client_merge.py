"""``client.merge`` — две карточки одного клиента становятся одной (CLIENT-07/08).

Объединение переносит историю, НЕ удаляя ни строки: рёбра поглощаемой карточки
переезжают на сохраняемую, сама карточка остаётся и получает признак поглощения
с отметкой времени. «Разъединить» кнопкой не существует (``P10-23``):
обратимость — это существующий откат команды, и второй путь к тому же состоянию
был бы вторым местом, где надо помнить про перевод рёбер.

КЛАСС ОБРАТИМОСТИ ВЫБРАН ПОСЛЕ ЗАМЕРА, А НЕ ДО НЕГО
----------------------------------------------------

Прескриптивное требование карты (``10-PATTERNS § 2.3``) исполнено буквально:
наличие ``zz_audit`` проверено ТАБЛИЦА ЗА ТАБЛИЦЕЙ до выбора класса, узлом
``tests/boundary/test_merge_edges_are_audited.py``, и результат записан таблицей
в ``10-17-SUMMARY.md``. Замер (2026-09-27, живая база):

======================  ==========  =========================================
таблица со ссылкой      ``zz_audit``  судьба
======================  ==========  =========================================
``public.contact``      есть        ребро, переезжает
``public.note``         есть        ребро, переезжает
``app.task``            есть        ребро, переезжает
``app.email_draft``     есть        ребро, переезжает
``app.document``        есть        ребро, переезжает
``app.document_field``  есть        ребро, переезжает
``app.deal``            есть        ребро, переезжает
``app.call``            есть        ребро, переезжает
``app.agent_eval_case`` есть        ребро, переезжает
``public.history_event`` НЕТ        ЖУРНАЛ, остаётся (append-only, замер)
``public.interaction``  НЕТ         ЖУРНАЛ, остаётся
``app.agent_run``       НЕТ         ЖУРНАЛ, остаётся
``public.client``       есть        самоссылка: признак, а не ребро
======================  ==========  =========================================

**У КАЖДОЙ тронутой таблицы триггер есть — значит ``REVERSIBLE``, и он
защитим.** Обратный дифф из ``audit.change_log`` вернёт каждое переведённое
ребро и снимет признак поглощения; компенсации у команды нет и не нужно.
Обещание проверено не объявлением, а узлом, который считает рёбра ПО КАЖДОЙ
таблице до и после отката.

**Тронутых журналов нет ровно потому, что они исключены из списка**
(``app/clients/merge.py``, ``JOURNAL_TABLES``) — а не потому, что про них
забыли. Цена исключения названа абзацем ниже и вынесена в ``deferred-items.md``.

ЧТО ЭТА КОМАНДА НЕ ДЕЛАЕТ, И ЭТО НАЗВАНО ВСЛУХ
-----------------------------------------------

**История поглощённой карточки остаётся на ней.** ``public.history_event``
физически отказывает в смене ``client_id`` (``restrict_violation``
BEFORE-триггера ``aa_history_event_append_only``), ``public.interaction`` и
``app.agent_run`` не несут ``zz_audit`` намеренно. Строки не теряются — карточка
остаётся достижимой по своему адресу навсегда (``P10-22``), — но на
ОБЪЕДИНЁННОЙ карточке история поглощённой не появляется.

``10-UI-SPEC`` § Экран 39 печатает счётчик «записей истории» в блоке
«Перенесётся», и в этой части он расходится с продуктом. Поэтому сухой прогон
различает :attr:`MergePreview.moves` и :attr:`MergePreview.keeps` ЯВНО: экран,
собранный по этому контракту, не может напечатать «перенесётся» над числом,
которое никуда не переедет. Решение — читать ли историю поглощённой карточки с
сохранённой — это вопрос ЧТЕНИЯ, у него другой владелец (``D-10-24``), и
``CLIENT-07/08`` до него остаются Pending.

ПОРЯДОК ПРОВЕРОК НЕСУЩИЙ
-------------------------

Обе карточки видны → не одна и та же → поглощаемая ещё не объединена → сохраняемая
сама не поглощена. Каждая следующая проверка имеет смысл только после
предыдущей, и отказ «уже объединена» на несуществующей карточке был бы ответом
про чужую запись.

ЦЕПОЧКА ОБЪЕДИНЕНИЙ — ОБЪЯВЛЕННЫЙ ОТКАЗ
----------------------------------------

Сохраняемая сторона, сама помеченная поглощённой, дала бы адрес, который
разрешается цепочкой неизвестной длины: «Объединён с …» вело бы в карточку,
которая сама объединена. Отказ ``KEEP_IS_MERGED`` отдельным текстом, а не общим:
человек, выбравший направление не той кнопкой, должен понять, ЧТО не так.
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.clients.merge import (
    EDGE_TABLES,
    HISTORY_COUNT_SQL,
    HISTORY_JOURNAL,
    MergeDirectionRejected,
    direction,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import ClientId

__all__ = [
    "ALREADY_MERGED",
    "KEEP_IS_MERGED",
    "MOVING_COUNTERS",
    "SAME_CARD",
    "STAYING_COUNTERS",
    "MergeClients",
    "MergePreview",
    "merge_clients",
    "merge_preview",
]

#: Поглощаемая карточка уже объединена с другой. Отдельный текст, а не общий
#: отказ: человек, нажавший «Объединить» на паре, которую кто-то уже свёл
#: (гонка двух вкладок), должен понять, что решение уже принято, а не «нельзя».
ALREADY_MERGED: Final = "Эта карточка уже объединена с другой"

#: Сохраняемая сторона сама поглощена. Цепочки объединений продукт не заводит.
KEEP_IS_MERGED: Final = "Карточка, которую вы оставляете, сама объединена с другой"

#: Обе стороны — одна карточка. Отказ приходит до первой записи.
SAME_CARD: Final = "Выберите две разные карточки"

#: Заголовок строки ленты. Родовой (PLAT-05); вид записи подставит ``copy.ts``
#: по имени команды.
FEED_TITLE_PREFIX: Final = "Объединены карточки"

#: Счётчики диалога, которые описывают ПЕРЕЕЗЖАЮЩЕЕ, — ключ таблицы-ребра.
#: Множество обязано совпадать с ``EDGE_TABLES`` (узел
#: ``test_the_dry_run_tells_what_moves_apart_from_what_stays``): два обхода
#: разошлись бы в диалоге.
MOVING_COUNTERS: Final[tuple[str, ...]] = tuple(edge.qualified for edge in EDGE_TABLES)

#: Источники счётчиков, которые описывают ОСТАЮЩЕЕСЯ на поглощённой карточке.
#: ``public.history_event`` здесь, а не среди переезжающих, — это ЗАМЕР, а не
#: оговорка: лента append-only и смену ``client_id`` отвергает
#: (``restrict_violation``). Каждое имя обязано стоять в ``JOURNAL_TABLES``.
STAYING_COUNTERS: Final[tuple[str, ...]] = (HISTORY_JOURNAL,)

_VISIBLE_SQL: Final[LiteralString] = (
    "select merged_into_id from public.client where id = %s and archived_at is null"
)

_MARK_SQL: Final[LiteralString] = (
    "update public.client"
    "   set merged_into_id = %s, merged_at = now(), updated_at = now()"
    " where id = %s and merged_into_id is null"
)

#: Идентичности переезжают ВМЕСТЕ с лицом (``public.identity`` ссылается на
#: ``public.contact``), поэтому у счётчика свой запрос, а не своё ребро. Команда
#: ``public.identity`` не пишет — граница единственного писателя
#: (``test_identity_boundary_is_declared``) этим планом не расширяется.
_IDENTITIES_SQL: Final[LiteralString] = (
    "select count(*) from public.identity as i"
    "  join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
    " where c.client_id = %s"
)


class MergePreview(BaseModel):
    """Ответ сухого прогона: четыре счётчика диалога плюс их ИСТОЧНИК.

    **Четыре счётчика — контракт Экрана 39** (``10-UI-SPEC``): записей истории,
    контактных лиц, идентичностей, сделок. Каждый — счёт НАБЛЮДЁННЫХ объектов
    поглощаемой карточки, а не предсказание.

    **``moves`` и ``keeps`` — не украшение, а различие, без которого экран врёт.**
    ``contacts``, ``identities`` и ``deals`` переезжают; ``events`` — НЕТ
    (докстрока модуля, таблица замера). Один плоский список из четырёх чисел под
    заголовком «Перенесётся» превратил бы измеренный факт в ложную подпись, и
    заметить это можно было бы только сверкой с базой руками.

    **Поля «будет удалено» нет ни в каком виде, и это узел на отрицание**
    (``test_the_dry_run_schema_says_nothing_about_deletion``). Поле, которого
    нет, не появится на экране; поле, которое есть, появится в первый же день.
    """

    model_config = ConfigDict(frozen=True)

    events: int
    contacts: int
    identities: int
    deals: int
    moves: dict[str, int]
    keeps: dict[str, int]


@register
class MergeClients(Command):
    """Объединить две карточки одного клиента: рёбра переедут, строки останутся."""

    keep_id: ClientId
    absorb_id: ClientId

    class Meta(CommandMeta):
        name = "client.merge"
        # Агент карточки не объединяет: ни одно требование фазы этого не просит,
        # а довод ``custom_field_create.py:8-12`` применим дословно — агент,
        # умеющий слить две карточки, сливает карточку клиента с чужой по одному
        # промпт-инжекшну, и «откатить» это придётся человеку по девяти таблицам.
        surfaces = frozenset({"api"})
        capability = "client:merge"
        # Право сводится к capability целиком: видимость ОБЕИХ карточек доводит
        # RLS — SELECT обработчика не увидит чужую раньше, чем что-либо запишет.
        authorize = None
        # REVERSIBLE, и это ЗАМЕР, а не объявление: у каждой из девяти тронутых
        # таблиц есть ``zz_audit`` (таблица в докстроке модуля), значит обратный
        # дифф вернёт каждое ребро. Компенсации нет и не нужно.
        reversibility = Reversibility.REVERSIBLE
        # Субъект — СОХРАНЯЕМАЯ карточка: строку ленты и откат получает та, что
        # остаётся в работе. У поглощённой лента остаётся своя, дособытий в неё
        # не дописывается — она больше не меняется.
        subject = Subject("client", "keep_id")
        # `required`: объединение необратимо дорого при повторе (второй прогон
        # нашёл бы уже переведённые рёбра и отказал ALREADY_MERGED, но ключ
        # делает повтор БЕЗОПАСНЫМ, а не объяснимым).
        idempotency = "required"
        feed = FeedSpec()


async def _merge_mark_of(ctx: CommandContext, client_id: uuid.UUID) -> uuid.UUID | None:
    """Признак поглощения видимой карточки. ``SubjectNotFound`` — если не видна.

    «Нет» и «не видно» наружу не различаются и различаться не должны: RLS
    отфильтровывает чужую строку до того, как её увидит запрос (D-18, правило 4).
    """
    cursor = await ctx.uow.execute(_VISIBLE_SQL, (str(client_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"карточки {client_id} нет или она не видна")
    return None if row[0] is None else uuid.UUID(str(row[0]))


@handles(MergeClients)
async def merge_clients(command: MergeClients, ctx: CommandContext) -> FeedFacts:
    """Перевести рёбра ОДНИМ обходом списка и пометить поглощённую карточку.

    Обход — ЦИКЛОМ по ``EDGE_TABLES``, а не девятью операторами: девять
    операторов — это девять мест, где забывают десятое, и забывают молча.

    Порядок проверок разобран в докстроке модуля. Все они — до первой записи:
    объединение, отказавшее в середине, оставило бы часть рёбер переехавшими, а
    карточку — непомеченной.
    """
    try:
        chosen = direction(uuid.UUID(str(command.keep_id)), uuid.UUID(str(command.absorb_id)))
    except MergeDirectionRejected as refusal:
        raise CommandRejected(SAME_CARD) from refusal

    keep_mark = await _merge_mark_of(ctx, chosen.keep_id)
    absorb_mark = await _merge_mark_of(ctx, chosen.absorb_id)
    if absorb_mark is not None:
        raise CommandRejected(ALREADY_MERGED)
    if keep_mark is not None:
        raise CommandRejected(KEEP_IS_MERGED)

    moved: dict[str, int] = {}
    for edge in EDGE_TABLES:
        cursor = await ctx.uow.execute(edge.move_sql, (str(chosen.keep_id), str(chosen.absorb_id)))
        moved[edge.qualified] = int(cursor.rowcount)

    cursor = await ctx.uow.execute(_MARK_SQL, (str(chosen.keep_id), str(chosen.absorb_id)))
    if cursor.rowcount == 0:  # pragma: no cover - проверено выше в той же транзакции
        raise CommandRejected(ALREADY_MERGED)

    # payload несёт СЧЁТ НАБЛЮДЁННОГО — то, что переехало на самом деле, а не то,
    # что обещал предпросмотр. Расхождение двух чисел — дефект, и увидеть его
    # можно только если оба записаны (узел сверки сухого прогона и команды).
    return FeedFacts(
        title=f"{FEED_TITLE_PREFIX}: перенесено {sum(moved.values())}",
        payload={
            "keep_id": str(chosen.keep_id),
            "absorb_id": str(chosen.absorb_id),
            "moved": moved,
        },
    )


async def _count(uow: UnitOfWork, query: LiteralString, client_id: uuid.UUID) -> int:
    cursor = await uow.execute(query, (str(client_id),))
    row = await cursor.fetchone()
    return 0 if row is None else int(row[0])


async def merge_preview(
    uow: UnitOfWork, *, keep_id: uuid.UUID, absorb_id: uuid.UUID
) -> MergePreview:
    """Сухой прогон объединения — ЧЕТЫРЕ счётчика и их источник.

    Ходит по ТОМУ ЖЕ ``EDGE_TABLES``, что и команда, и это требование, а не
    удобство: два обхода разойдутся, и разойдутся они в диалоге — человек увидит
    «1 сделка», а переедет две.

    ``keep_id`` в счёт не входит и в ответе не повторяется: предмет диалога —
    что есть у ПОГЛОЩАЕМОЙ карточки. Параметр принимается затем, чтобы
    предпросмотр пересчитывался при нажатии «Поменять местами» тем же вызовом, а
    направление оставалось выбором человека (``P10-21``).

    Ничего не пишет и ничего не обещает про будущее: все числа — счёт
    наблюдённого СЕЙЧАС. Форма — ``queries/revert_scope.revert_preview`` фазы 6.
    """
    if keep_id == absorb_id:
        raise MergeDirectionRejected(SAME_CARD)

    moves = {edge.qualified: await _count(uow, edge.count_sql, absorb_id) for edge in EDGE_TABLES}
    # Остальные два журнала в счётчики диалога не попадают: «взаимодействий» и
    # «ходов агента» Экран 39 не показывает, а класть в ответ число, которого нет
    # на экране, значило бы завести поле без читателя. Их судьба — в докстроке
    # модуля и в ``JOURNAL_TABLES``, где у каждого свой довод.
    keeps = {HISTORY_JOURNAL: await _count(uow, HISTORY_COUNT_SQL, absorb_id)}

    return MergePreview(
        events=keeps[HISTORY_JOURNAL],
        contacts=moves["public.contact"],
        identities=await _count(uow, _IDENTITIES_SQL, absorb_id),
        deals=moves["app.deal"],
        moves=moves,
        keeps=keeps,
    )
