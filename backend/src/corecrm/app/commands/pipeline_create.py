"""``pipeline.create`` — завести воронку контура (DEAL-02, TENANT-05, план ``11-07``).

**До этой команды строку воронки вставлял проход ``corecrm pipeline init`` САМ** —
объявленным исключением со сроком (план ``10-05``, докстрока ``cli.init_pipeline``):
команда без поверхности была бы правом и схемой ради одной вставки, и «исключение
снимается онбордингом фазы 11». Срок наступил: ревизия ``0042`` навесила аудит на
``app.tenant``, план ``11-06`` сделал рождение контура действием, и онбординг,
который в одной операции пишет аудированные строки, а одну — образом БЕЗ владельца
действия, отгрузил бы дефект ``D-10-37`` вместе с прибором, который его ловит.
Теперь строку воронки кладёт эта команда через шину: строка ``action_log``, образ
``audit.change_log`` с её ``action_id``, право.

**``surfaces`` — только ``api``.** Довод ``stage.create`` дословно: состав и
устройство воронки — настройка контура, право администратора, а не автономного
актора. Права ``pipeline:create`` у агента нет (``DEFAULT_ROLES``, ревизия ``0043``).

**``compensatable``, а не ``reversible``.** Обратный дифф для INSERT — это DELETE, а
``delete`` на ``app.pipeline`` прикладной роли **не выдан** (ревизия ``0035``,
``select, insert`` плюс колоночный ``update``): удалённая воронка осиротила бы
стадии и before-образы сделок, в которых лежит её идентификатор, а откат бессрочен
(D-15). Компенсация — архивация (``archived_at``, колоночный ``update`` выдан), и
продуктовой команды для неё нет и пока не нужно: воронка у контура одна, и
архивировать единственную — значит убрать доску. Хука ``@compensates`` поэтому
НЕТ (форма ``stage.create``), и ``action.revert`` отвечает объявленным
``NOT_REVERSIBLE``, а не падает в рантайме.

**Вторая живая воронка — объявленный отказ ``PIPELINE_EXISTS``.** Воронка у
контура одна (решение 1 владельца), а чтение доски берёт ПЕРВУЮ живую по
``(position, id)`` (``app/queries/pipeline.py``): вторая строка с той же позицией
по умолчанию забирала бы доску себе в половине случаев — по случайному
``uuid`` — и сделки пропадали бы с экрана молча. Проверка идёт под блокировкой
строки контура (``for no key update`` на ``app.tenant``; прикладной роли для неё выдан
колоночный ``update (id)`` ревизии ``0047``), иначе две одновременные доставки разными ключами
прошли бы обе. Вторая воронка станет строкой вместе с интерфейсом переключения воронок —
тогда отказ снимается, а не обходится.

**Правило названия — то же, что у стадии,** ``app/deals/stages.validate_name``: тот
же ``CHECK`` ревизии ``0035`` (``NAME_MAX`` = ``STAGE_NAME_MAX``), та же обрезка
краёв, тот же запрет управляющих знаков. Второй функции правила нет; разные
только ТЕКСТЫ отказа — «стадии» в отказе о воронке был бы неправдой, — и они
сопоставлены стадийным по значению, а не переписаны правилом.

**Строки ленты нет, и это не пропуск** — субъект не клиент. След полный:
``action_log`` плюс образ в ``audit.change_log`` (триггер ``zz_audit`` с ``0035``).
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import (
    NAME_CONTROL_CHARACTER,
    NAME_EMPTY,
    NAME_TOO_LONG,
    STAGE_NAME_MAX,
    StageInvariantError,
    validate_name,
)

__all__ = [
    "PIPELINE_EXISTS",
    "PIPELINE_NAME_CONTROL_CHARACTER",
    "PIPELINE_NAME_EMPTY",
    "PIPELINE_NAME_TOO_LONG",
    "CreatePipeline",
    "create_pipeline",
]

PIPELINE_NAME_EMPTY: Final = "Название воронки не может быть пустым"
PIPELINE_NAME_TOO_LONG: Final = f"Название воронки длиннее {STAGE_NAME_MAX} знаков"
PIPELINE_NAME_CONTROL_CHARACTER: Final = (
    "В названии воронки не может быть переводов строки и табуляций"
)

#: Отказ правила стадии → тот же отказ словами о воронке. Ключ — ТЕКСТ отказа
#: функции правила: новый отказ правила без пары здесь не потеряется, а уедет
#: стадийным текстом (``_name_is_a_pipeline_name``) — неточно, но не молча.
_PIPELINE_TEXT: Final[dict[str, str]] = {
    NAME_EMPTY: PIPELINE_NAME_EMPTY,
    NAME_TOO_LONG: PIPELINE_NAME_TOO_LONG,
    NAME_CONTROL_CHARACTER: PIPELINE_NAME_CONTROL_CHARACTER,
}

#: Вторая живая воронка. Текст называет решение, а не таблицу.
PIPELINE_EXISTS: Final = "Воронка у контура одна: вторая появится вместе с переключением воронок"

#: Строка контура под блокировкой: заведения воронки одного контура идут по
#: очереди. Предиката по тенанту нет — его делает RLS (``id = app.tenant_id``).
#:
#: ``for no key update``, а не ``for update``: проверка внешнего ключа берёт на
#: строку ``app.tenant`` ``for key share``, и ``for update`` остановил бы на время
#: транзакции ЛЮБУЮ вставку контура со ссылкой на реестр. ``no key update`` с
#: ``key share`` не конфликтует, а сам с собой — да: две доставки по очереди.
_LOCK_CONTOUR_SQL: Final[LiteralString] = "select 1 from app.tenant for no key update"

#: Живая воронка контура — та же, что читает доска (``archived_at is null``).
_LIVE_SQL: Final[LiteralString] = "select 1 from app.pipeline where archived_at is null limit 1"

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.pipeline (id, tenant_id, name) values (%s, %s, %s)"
)


@register
class CreatePipeline(Command):
    """Завести воронку контура."""

    #: Идентификатор приходит снаружи — довод ``stage.create``: без него субъект
    #: действия неизвестен до вставки, и повтор доставки создал бы вторую.
    pipeline_id: UUID
    name: str = Field(description=f"Название воронки по-русски, до {STAGE_NAME_MAX} знаков")

    class Meta(CommandMeta):
        name = "pipeline.create"
        surfaces = frozenset({"api"})
        capability = "pipeline:create"
        # Право сводится к capability целиком — довод `stage.create`.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("pipeline", "pipeline_id")
        idempotency = "required"

    @field_validator("name")
    @classmethod
    def _name_is_a_pipeline_name(cls, value: str) -> str:
        """Правило — функция стадии; текст отказа — о воронке. Возвращается ОБРЕЗАННОЕ."""
        try:
            return validate_name(value)
        except StageInvariantError as refused:
            raise ValueError(_PIPELINE_TEXT.get(str(refused), str(refused))) from refused


@handles(CreatePipeline)
async def create_pipeline(command: CreatePipeline, ctx: CommandContext) -> FeedFacts:
    """Под блокировкой контура: живой воронки нет — вставить. Тенант — из актора."""
    await ctx.uow.execute(_LOCK_CONTOUR_SQL)
    cursor = await ctx.uow.execute(_LIVE_SQL)
    if await cursor.fetchone() is not None:
        raise CommandRejected(PIPELINE_EXISTS)

    await ctx.uow.execute(
        _INSERT_SQL, (str(command.pipeline_id), str(ctx.actor.tenant), command.name)
    )
    # Имени в payload нет — довод `stage.create`: воронки переименовываемы, а
    # подпись берётся по адресу на чтении.
    return FeedFacts(
        title=f"Заведена воронка «{command.name}»",
        payload={"pipeline_id": str(command.pipeline_id)},
    )
