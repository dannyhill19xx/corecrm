"""``stage.archive`` — убрать стадию и перенести её сделки ОДНОЙ командой (DEAL-02).

**Подпись несёт приёмник, и это решение 2 ``10-RESEARCH § 4.5``.** У HubSpot
«удалить стадию» — вызов без второго аргумента, который либо блокируется, либо
оставляет записи висеть, и интегратор делает два вызова, между которыми
состояние противоречиво. Здесь обе половины — архивация стадии и перенос её
сделок на ``move_deals_to`` — лежат в ОДНОЙ транзакции шины и дают ОДНУ строку
``app.action_log``. Разнести их по двум командам нельзя, и довод не
эстетический: две строки аудита на одно действие человека дают два отдельных
отката — человек, откативший «убирание», получил бы стадию обратно, а сделки
нет. Это ровно та подмена, против которой написана фаза 1.

**Убирание — архивация, а не удаление.** ``delete`` на ``app.stage``
прикладной роли не выдан (ревизия ``0035``, копия решения ``0006``): удалённая
стадия осиротила бы before-образы сделок, в которых лежит её идентификатор, а
откат бессрочен (D-15). Архивированная стадия свой слот ``position`` не
отпускает — уникальность позиции не частичная, и ``stage.reorder`` раздаёт
живые по СУЩЕСТВУЮЩИМ слотам.

**``reversible`` — и это проверено, а не объявлено.** Команда трогает ДВЕ
таблицы: ``app.stage`` (``archived_at``) и ``app.deal`` (``stage_id``).
Обратный дифф из ``audit.change_log`` вернёт обе, если и только если у каждой
стоит ``zz_audit`` (``10-PATTERNS § 2.3``). Обе несут его с рождения
(``0035``, ``0036``), и узел ``test_both_tables_the_archive_touches_carry_an_
enabled_audit_trigger`` утверждает это по каталогу, а узел обратимости — по
результату. Таблица без триггера сделала бы объявление ложью и нарисовала бы
кнопку «Откатить», падающую в рантайме.

**``stage_entered_at`` перенесённых сделок НЕ трогается.** Сделка не заходила
на новую стадию — её туда перенёс администратор вместе с колонкой, и
обнуление счётчика дней сказало бы на доске неправду о том, сколько сделка
ждёт. Двигается только ``updated_at``.

## Порядок проверок, и каждая имеет смысл только после предыдущей

1. стадия видна и жива (иначе «такой стадии нет» / «уже архивирована»);
2. живых стадий воронки больше одной — :func:`can_archive`, иначе
   ``LAST_STAGE``: инвариант по множеству строк в ``CHECK`` не выражается, и
   отказ обязан прийти объявленным кодом, а не нарушением ограничения;
3. сделок на стадии больше нуля — :func:`receiving_stage_required` — требует
   приёмника, иначе ``RECEIVER_REQUIRED``;
4. приёмник принадлежит ТОЙ ЖЕ воронке, жив и не равен убираемой, иначе
   ``RECEIVER_INVALID``. Чужая воронка невыразима и на уровне схемы
   (``deal_stage_same_pipeline_fk``, ``0036``), но команда отказывает СЛОВОМ
   до того, как до ссылки дойдёт дело: нарушение композитной ссылки — дефект,
   а не отказ по вводу.

Оба правила — чистые функции ``app/deals/stages.py`` (``10-02``); обработчик их
ЗОВЁТ, а не повторяет.

## Что и в каком порядке блокируется

Строка воронки берётся ``for update`` первой — тем же порядком, что у
``stage.create`` и ``stage.reorder``: писатели состава одной воронки идут по
очереди, и счёт живых стадий, снятый под этой блокировкой, не устареет до
конца транзакции. Затем ``for update`` берётся строка самой стадии.

**Что эта вторая блокировка ПОКУПАЕТ, и что она НЕ покупала до ``WR-02``.**
Прежняя редакция этого абзаца утверждала: композитная ссылка сделки на стадию
берёт при вставке и переносе ``for key share``, он с ``for update``
несовместим, «значит между счётом сделок и переносом на убираемую стадию не
встанет ни одна новая — окно закрыто блокировкой».

Утверждение было НЕВЕРНО, и разбор стоит привести целиком, потому что ошибка в
нём тонкая. ``for update`` действительно сериализует писателей: RI-проверка
чужой транзакции ждёт коммита архиватора. Но ждёт она ПОСЛЕ того, как писатель
УЖЕ решил, что стадия жива, — его собственный ``SELECT`` блокировок не брал и
читал снимок ``read committed``, снятый до коммита архиватора. Проснувшись,
RI-проверка перечитывает строку и находит её на месте: внешнему ключу
``(tenant_id, id, pipeline_id)`` колонка ``archived_at`` БЕЗРАЗЛИЧНА. Проверка
проходит, писатель коммитит — и сделка оказывается на архивированной стадии,
исчезая и с доски (``_BOARD_SQL``), и из среза «Воронка» (``_FUNNEL_CTES``),
которые соединяются со стадиями ``archived_at is null``. Молча.

Окно закрыто не здесь, а у ПИСАТЕЛЕЙ: ``deal_move_stage._STAGE_SQL`` и
``deal_create._FIRST_STAGE_SQL`` берут строку целевой стадии ``for share``
ВМЕСТЕ с предикатом живости, то есть перечитывают ``archived_at`` под
блокировкой. ``for share`` совместим с ``for key share`` RI-проверки (два
переноса на одну стадию друг друга не ждут) и конфликтует с ``for update``
отсюда — ровно то разграничение, которого прежний абзац хотел и не получал.

Честная формулировка того, что покупает ``for update`` ЗДЕСЬ: он даёт
архиватору исключительное право на строку стадии и тем создаёт КОНФЛИКТ, на
котором писатель останавливается. Сам по себе он не заставляет писателя
перечитать предикат — это делает ``for share`` на той стороне. Обе половины
измерены узлами ``test_a_move_cannot_land_on_a_stage_being_archived`` и
``test_a_create_cannot_land_on_a_stage_being_archived``
(``tests/integration/test_stage_archive.py``): писатель ЖДЁТ коммита и,
проснувшись, архивированной стадии не видит.

Число перенесённых сделок берётся из ``rowcount`` ПЕРВОГО ``UPDATE``, а не
отдельным ``select count(*)`` после него: второй запрос — второй снимок, и
на границе он разошёлся бы с первым.

**Строки ленты у этой команды нет** — лента фазы 1 есть лента карточки
клиента, а стадия не принадлежит ни одному клиенту (форма ``stage.create``).
След действия при этом полный: ``app.action_log`` плюс before/after-образы
ОБЕИХ таблиц в ``audit.change_log`` под одним ``action_id``.

**``surfaces`` — только ``api``**, тем же доводом, что у двух других команд
стадий: агент, умеющий убрать стадию и перенести с неё сделки, умеет
переписать доску целиком. Право ``stage:archive`` выдано только ``ADMIN``.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import (
    LAST_STAGE_STAYS,
    RECEIVER_REQUIRED,
    can_archive,
    receiving_stage_required,
)

__all__ = [
    "ALREADY_ARCHIVED",
    "LAST_STAGE",
    "PIPELINE_ARCHIVED",
    "RECEIVER_INVALID",
    "RECEIVER_REQUIRED",
    "STAGE_NOT_FOUND",
    "ArchiveStage",
    "archive_stage",
]

#: Отказ на несуществующую стадию. Наружу выходит «Такой записи нет» (D-18,
#: правило 4) — граница API подставляет общий текст.
STAGE_NOT_FOUND: Final = "такой стадии нет"

#: Повторное убирание отвергается, а не молчит: «уже архивировано» и
#: «архивировано только что» — разные события, и второе не должно порождать
#: пустое действие в бессрочном журнале (форма ``custom_field.archive``).
ALREADY_ARCHIVED: Final = "Стадия уже архивирована"

#: Воронка архивирована — её состав не меняется.
PIPELINE_ARCHIVED: Final = "Воронка архивирована: стадии в ней не меняются"

#: Отказ на убирание последней живой стадии. Текст — ОДИН дом, тело диалога
#: Экрана 36 из ``stages.py``: второй литерал разошёлся бы с первым.
LAST_STAGE: Final = LAST_STAGE_STAYS

#: Приёмник не годится: чужая воронка, архивированная стадия, сама убираемая
#: или несуществующая. Один текст на четыре причины намеренно — приёмник
#: выбирается из списка живых стадий ЭТОЙ воронки на том же экране, и
#: различать причины значило бы отвечать оракулом про чужие воронки.
RECEIVER_INVALID: Final = (
    "Стадия-приёмник должна быть живой стадией той же воронки и не той, что убирается"
)

#: Стадия и её воронка — без блокировки: порядок блокировок фиксирован
#: (воронка, потом стадия), а воронку без этого чтения не узнать.
_STAGE_SQL: Final[LiteralString] = "select pipeline_id from app.stage where id = %s"

#: Строка воронки под блокировкой: писатели состава одной воронки идут по
#: очереди. ``for update`` у прикладной роли законен — колоночный ``update``
#: на воронку выдан ревизией ``0035``.
_PIPELINE_SQL: Final[LiteralString] = (
    "select archived_at from app.pipeline where id = %s for update"
)

#: Стадия ПОД блокировкой и перечитанная под ней: до блокировки воронки её мог
#: убрать другой администратор. ``for update`` здесь ещё и закрывает окно для
#: сделок — довод в докстроке модуля.
_STAGE_LOCK_SQL: Final[LiteralString] = (
    "select name, archived_at from app.stage where id = %s for update"
)

_ALIVE_COUNT_SQL: Final[LiteralString] = (
    "select count(*) from app.stage where pipeline_id = %s and archived_at is null"
)

_DEAL_COUNT_SQL: Final[LiteralString] = "select count(*) from app.deal where stage_id = %s"

_RECEIVER_SQL: Final[LiteralString] = "select pipeline_id, archived_at from app.stage where id = %s"

#: Первая половина. ``stage_entered_at`` в списке НЕТ — довод в докстроке.
_MOVE_DEALS_SQL: Final[LiteralString] = (
    "update app.deal set stage_id = %s, updated_at = now() where stage_id = %s"
)

#: Вторая половина. ``updated_at`` двигается вместе с ``archived_at``: колонка
#: существует ровно затем, чтобы «когда в последний раз меняли воронку» имело
#: ответ.
_ARCHIVE_SQL: Final[LiteralString] = (
    "update app.stage set archived_at = now(), updated_at = now() where id = %s"
)


@register
class ArchiveStage(Command):
    """Убрать стадию; непустая — вместе с переносом сделок на приёмник."""

    stage_id: UUID
    #: Стадия-приёмник для сделок. Обязательна, когда на стадии есть сделки;
    #: у пустой стадии допускается и проверяется так же, если названа.
    move_deals_to: UUID | None = None

    class Meta(CommandMeta):
        name = "stage.archive"
        surfaces = frozenset({"api"})
        capability = "stage:archive"
        # Право сводится к capability целиком: состав воронки — настройка
        # контура, у неё нет ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("stage", "stage_id")
        idempotency = "required"


@handles(ArchiveStage)
async def archive_stage(command: ArchiveStage, ctx: CommandContext) -> FeedFacts:
    """Перенести сделки и проставить ``archived_at`` — одной транзакцией."""
    cursor = await ctx.uow.execute(_STAGE_SQL, (str(command.stage_id),))
    located = await cursor.fetchone()
    if located is None:
        # Чужой тенант и несуществующий идентификатор неразличимы: RLS
        # отфильтровывает строку до того, как её увидит `where`.
        raise SubjectNotFound(STAGE_NOT_FOUND)
    pipeline_id = str(located[0])

    cursor = await ctx.uow.execute(_PIPELINE_SQL, (pipeline_id,))
    pipeline = await cursor.fetchone()
    if pipeline is None:
        raise SubjectNotFound(STAGE_NOT_FOUND)
    if pipeline[0] is not None:
        raise CommandRejected(PIPELINE_ARCHIVED)

    cursor = await ctx.uow.execute(_STAGE_LOCK_SQL, (str(command.stage_id),))
    stage = await cursor.fetchone()
    if stage is None:
        raise SubjectNotFound(STAGE_NOT_FOUND)
    if stage[1] is not None:
        raise CommandRejected(ALREADY_ARCHIVED)
    name = str(stage[0])

    cursor = await ctx.uow.execute(_ALIVE_COUNT_SQL, (pipeline_id,))
    alive = await cursor.fetchone()
    if alive is None or not can_archive(int(alive[0])):
        raise CommandRejected(LAST_STAGE)

    cursor = await ctx.uow.execute(_DEAL_COUNT_SQL, (str(command.stage_id),))
    deals = await cursor.fetchone()
    deal_count = 0 if deals is None else int(deals[0])
    if receiving_stage_required(deal_count) and command.move_deals_to is None:
        raise CommandRejected(RECEIVER_REQUIRED)

    moved = 0
    if command.move_deals_to is not None:
        if command.move_deals_to == command.stage_id:
            raise CommandRejected(RECEIVER_INVALID)
        cursor = await ctx.uow.execute(_RECEIVER_SQL, (str(command.move_deals_to),))
        receiver = await cursor.fetchone()
        if receiver is None or str(receiver[0]) != pipeline_id or receiver[1] is not None:
            raise CommandRejected(RECEIVER_INVALID)
        cursor = await ctx.uow.execute(
            _MOVE_DEALS_SQL, (str(command.move_deals_to), str(command.stage_id))
        )
        moved = max(int(cursor.rowcount), 0)

    await ctx.uow.execute(_ARCHIVE_SQL, (str(command.stage_id),))

    # Число перенесённых — счёт НАБЛЮДЁННОГО (P10-05); имени стадии в payload
    # нет — стадии переименовываемы, а лента бессрочна (`10-PATTERNS § 2.2д`).
    return FeedFacts(
        title=f"Стадия «{name}» архивирована",
        payload={
            "stage_id": str(command.stage_id),
            "pipeline_id": pipeline_id,
            "move_deals_to": None if command.move_deals_to is None else str(command.move_deals_to),
            "moved_deals": moved,
        },
    )
