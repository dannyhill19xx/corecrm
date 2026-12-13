"""``stage.reorder`` — «Выше»/«Ниже»: одно нажатие, одна команда, один откат (DEAL-02).

**Порядок команда не подаёт — она его ЧИТАЕТ.** Подпись — воронка, стадия и
направление. Подача набора позиций снаружи означала бы, что состав воронки
решает браузер, и два одновременных нажатия в двух вкладках писали бы два
разных «полных порядка» поверх друг друга. Команда читает живые стадии под
блокировкой строки воронки, зовёт чистую :func:`corecrm.app.deals.stages.reorder`
и пишет её ответ одним оператором.

**Полный набор пар — одним ``UPDATE … from unnest(…)``.** «Поменяй две»
заставило бы команду знать, КАКИЕ именно две, и превратило бы перестановку в две
операции — то есть в два действия журнала и два отката (дословный довод
``triage_attach.py:9-15``). Полный набор едет одним оператором и оставляет ОДИН
обратный дифф, который generic-откат применяет не разбираясь, что именно
двигали. Массивы ``unnest``, а не склейка ``values (…)``: текст запроса остаётся
литералом, а число пар — параметром, равным числу живых стадий.

## Чистая функция отдаёт ПОРЯДОК, обработчик раздаёт его по СЛОТАМ

:func:`reorder` возвращает плотные позиции ``1..N`` для живых стадий. Записать
их буквально нельзя: уникальность ``(tenant_id, pipeline_id, position)`` НЕ
частичная (отложенность выразима только констрейнтом, а констрейнт не бывает
частичным — ``10-02``), и архивированная стадия свой слот не отпускает. После
архивации третьей из четырёх живые стоят на ``1, 2, 4``, и плотные ``1, 2, 3``
заняли бы слот архивированной — ``UniqueViolation`` на первом нажатии после
первой архивации. Поэтому обработчик берёт ответ чистой функции как ПОРЯДОК и
раздаёт стадии по существующим слотам живых по возрастанию: множество занятых
позиций не меняется, меняется только то, какая стадия в каком слоте. Пока
слоты плотные, это тождественно ответу ``reorder`` буквально.

## Отложенная проверка включается КОМАНДОЙ, а не ревизией

``stage_tenant_pipeline_position_uq`` объявлен ``deferrable initially
immediate`` (``0035``), и ``set constraints … deferred`` ставится ЗДЕСЬ, внутри
транзакции этой команды. ``initially deferred`` отложил бы проверку у ВСЕХ
писателей — то есть у всех вынес бы отказ на ``COMMIT``, далеко от оператора,
который его вызвал. Откладывает только тот, кто попросил.

Что рычаг здесь делает, записано по замеру ``10-02``
(``test_pipeline_order.py``), а не по предположению: обмен ОДНИМ оператором
проходит и без него — у отложенного констрейнта проверка уходит на конец
оператора; падают ДВА отдельных ``UPDATE`` в одной транзакции. Значит рычаг
не то, что делает этот обмен возможным, а объявление намерения транзакции,
которое переживёт день, когда запись разобьют на два оператора, — и ровно там,
где запись УЖЕ разбита на операторы, у обратного диффа отката, тот же рычаг
несущий (``action_revert.apply_reverse_diff``, замер плана ``10-04``).

**``REVERSIBLE`` без ``@compensates``, и это проверяемо.** Обработчик делает
один ``UPDATE`` нескольких строк; обратное к ``op = 'U'`` — возврат прежних
значений изменившихся колонок, то есть обратный дифф из ``audit.change_log``
вернёт ВСЕ ``position`` разом. Колоночный ``update (… position …)`` прикладной
роли выдан ревизией ``0035``. Компенсация объявляется там, где обратный дифф
был бы ложью; здесь он — ровно то, что нужно.

**``surfaces`` — только ``api``**, тем же доводом, что у ``stage.create``:
агент, умеющий переставить стадии, умеет переставить смысл доски.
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
from corecrm.app.deals.stages import Direction, StageInvariantError, reorder

__all__ = [
    "ALREADY_AT_THE_EDGE",
    "PIPELINE_ARCHIVED",
    "PIPELINE_NOT_FOUND",
    "STAGE_NOT_FOUND",
    "ReorderStage",
    "reorder_stage",
]

#: Отказ на несуществующую воронку. Наружу выходит «Такой записи нет» (D-18,
#: правило 4) — граница API подставляет общий текст.
PIPELINE_NOT_FOUND: Final = "такой воронки нет"

#: Стадии нет среди ЖИВЫХ стадий этой воронки. Тот же класс отказа, что у
#: воронки: чужая, архивированная и несуществующая неразличимы снаружи.
STAGE_NOT_FOUND: Final = "такой стадии в воронке нет"

#: Воронка архивирована — её состав не меняется.
PIPELINE_ARCHIVED: Final = "Воронка архивирована: стадии в ней не меняются"

#: Крайняя строка: двигать некуда. Кнопки у неё на экране нет
#: (``can_move_up``/``can_move_down``), но команда обязана отвечать словом,
#: а не молчанием и не исключением — путь снаружи экрана существует.
ALREADY_AT_THE_EDGE: Final = "Стадия уже крайняя: двигать её в эту сторону некуда"

#: Строка воронки под блокировкой: писатели состава одной воронки идут по
#: очереди, и два одновременных нажатия видят друг друга.
_PIPELINE_SQL: Final[LiteralString] = (
    "select archived_at from app.pipeline where id = %s for update"
)

#: Живые стадии В ТЕКУЩЕМ порядке — вход чистой функции. Порядок по
#: ``position`` и только по нему (``10-UI-SPEC``: единственный источник порядка).
_LIVE_STAGES_SQL: Final[LiteralString] = (
    "select id, position from app.stage"
    " where pipeline_id = %s and archived_at is null order by position"
)

#: Рычаг отложенной проверки — внутри транзакции команды. Довод в докстроке.
_DEFER_SQL: Final[LiteralString] = "set constraints app.stage_tenant_pipeline_position_uq deferred"

#: Полный набор пар одним оператором. ``where s.position <> v.position`` не
#: сужает набор — он сужает ЗАПИСЬ: строки, чья позиция не изменилась, не
#: получают ни ``updated_at``, ни образа в журнале, и обратный дифф трогает
#: ровно те строки, что тронуло действие.
_REORDER_SQL: Final[LiteralString] = (
    "update app.stage as s set position = v.position, updated_at = now()"
    "  from unnest(%s::uuid[], %s::int[]) as v(id, position)"
    " where s.id = v.id and s.pipeline_id = %s and s.position <> v.position"
)


@register
class ReorderStage(Command):
    """Сдвинуть стадию на одну позицию выше или ниже."""

    pipeline_id: UUID
    stage_id: UUID
    direction: Direction

    class Meta(CommandMeta):
        name = "stage.reorder"
        surfaces = frozenset({"api"})
        capability = "stage:reorder"
        # Право сводится к capability целиком: состав воронки — настройка
        # контура, у неё нет ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("stage", "stage_id")
        idempotency = "required"


@handles(ReorderStage)
async def reorder_stage(command: ReorderStage, ctx: CommandContext) -> FeedFacts:
    """Прочитать живые стадии, позвать чистое правило, записать его ответ одним оператором."""
    cursor = await ctx.uow.execute(_PIPELINE_SQL, (str(command.pipeline_id),))
    pipeline = await cursor.fetchone()
    if pipeline is None:
        # Чужой тенант и несуществующий идентификатор неразличимы: RLS
        # отфильтровывает строку до того, как её увидит `where`.
        raise SubjectNotFound(PIPELINE_NOT_FOUND)
    if pipeline[0] is not None:
        raise CommandRejected(PIPELINE_ARCHIVED)

    cursor = await ctx.uow.execute(_LIVE_STAGES_SQL, (str(command.pipeline_id),))
    rows = await cursor.fetchall()
    order = [UUID(str(row[0])) for row in rows]
    slots = [int(row[1]) for row in rows]

    try:
        pairs = reorder(order, command.stage_id, command.direction)
    except StageInvariantError as unknown:
        # Оба отказа чистой функции — «спрашивают не про эту воронку»: стадии
        # нет в списке живых (повтор в списке невозможен — `id` первичный ключ).
        raise SubjectNotFound(STAGE_NOT_FOUND) from unknown
    if not pairs:
        raise CommandRejected(ALREADY_AT_THE_EDGE)

    # Порядок — от чистой функции; слоты — существующие позиции живых стадий по
    # возрастанию. `pairs` несёт плотные `1..N`, и k-я стадия нового порядка
    # встаёт в k-й слот. Пока слоты плотные, это тождественно ответу буквально.
    assigned_ids = [str(stage_id) for stage_id, _ in pairs]
    assigned_positions = [slots[rank - 1] for _, rank in pairs]

    await ctx.uow.execute(_DEFER_SQL)
    await ctx.uow.execute(
        _REORDER_SQL, (assigned_ids, assigned_positions, str(command.pipeline_id))
    )

    # Позиций в payload нет: их дом — `audit.change_log`, и второй дом того же
    # факта разошёлся бы с первым.
    return FeedFacts(
        title="Порядок стадий изменён",
        payload={
            "pipeline_id": str(command.pipeline_id),
            "stage_id": str(command.stage_id),
            "direction": command.direction,
        },
    )
