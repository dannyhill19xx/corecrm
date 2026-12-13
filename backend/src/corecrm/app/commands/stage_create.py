"""``stage.create`` — завести стадию воронки (DEAL-02, решение 1 владельца).

**Заводит администратор в интерфейсе, а не разработчик правкой кода.** Ровно это
и означает DEAL-02 («без обращения к разработчику»); поэтому путь один и тот же,
что у любой другой записи — шина команд. Второго пути («ревизия с новой
стадией») не существует: ревизия ``0035`` строку-дефолт намеренно не заводит,
потому что ревизия, вставляющая доменную строку, делает это мимо шины и мимо
``action_log``.

**``surfaces`` — только ``api``.** Агент не заводит себе инструменты. Право
менять состав воронки для всего тенанта — это право администратора контура, а
не автономного актора; в фазе 5 это же ограничение не даст промпт-инжекшну
«заведи стадию и перенеси туда» стать путём обхода правил доски. Право
``stage:create`` выдано ревизией ``0035`` и ``DEFAULT_ROLES`` только ``ADMIN``,
агенту — нет (``10-02``), и поверхность команды — вторая половина того же рубежа.

**``compensatable``, а не ``reversible``.** Обратный дифф для INSERT — это
DELETE, а ``delete`` на ``app.stage`` прикладной роли **не выдан** (ревизия
``0035``, дословная копия решения ``0006``): удалённая стадия осиротила бы
before-образы сделок, в которых лежит её идентификатор, а откат бессрочен
(D-15). Объявить команду ``reversible`` значило бы нарисовать кнопку
«Откатить», падающую в рантайме. Компенсация продуктовая и существует —
``stage.archive``; хука ``@compensates`` у этой команды НЕТ намеренно, и узел
``test_the_create_is_compensated_by_the_archive_command_and_not_by_a_delete``
утверждает обе половины: хука нет И права нет.

**Позиция НЕ подаётся снаружи.** Новая стадия встаёт ПОСЛЕДНЕЙ —
``coalesce(max(position), 0) + 1`` считается В ТОЙ ЖЕ транзакции и в том же
операторе, что вставка, а не в Python: два запроса дали бы окно, в котором две
одновременные стадии получают одну позицию, и падало бы это на
``stage_tenant_pipeline_position_uq`` — констрейнте, чьё всплытие мы объявляем
дефектом. Позиция, подаваемая снаружи, немедленно дала бы два места, где
решается порядок, а порядок у стадии ЗАДАН одним домом — ``position``
(``app/deals/stages.py``, «почему у стадии нет машинного ключа»).

Максимум берётся по ВСЕМ стадиям воронки, включая архивированные: уникальность
позиции не частичная, и архивированная стадия свой слот не отпускает. Строка
воронки при этом берётся ``for update`` — писатели состава одной воронки
исполняются по очереди, и окно между чтением максимума и вставкой закрыто
блокировкой, а не надеждой на read committed.

**Строки ленты у этой команды нет, и это не пропуск.** Лента фазы 1 — лента
**карточки клиента**, а стадия не принадлежит ни одному клиенту: шина пишет
``history_event`` только при ``subject.kind == "client"``. След действия при
этом есть и он полный — ``app.action_log`` плюс before/after-образ в
``audit.change_log`` (триггер ``zz_audit`` стоит с ревизии ``0035``).
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import (
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    constraint_name_of,
    handles,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.stages import STAGE_NAME_MAX, validate_name

__all__ = [
    "NAME_TAKEN",
    "PIPELINE_ARCHIVED",
    "PIPELINE_NOT_FOUND",
    "POSITION_CLASH",
    "CreateStage",
    "create_stage",
]

#: Отказ на несуществующую воронку. Наружу выходит «Такой записи нет» (D-18,
#: правило 4) — граница API подставляет общий текст.
PIPELINE_NOT_FOUND: Final = "такой воронки нет"

#: Воронка архивирована — её состав не меняется. Первая проверка обработчика:
#: остальные имеют смысл только после неё.
PIPELINE_ARCHIVED: Final = "Воронка архивирована: стадии в ней не меняются"

#: Дубликат названия среди ЖИВЫХ стадий воронки. Текст называет экран: две
#: стадии с одним названием дают две неразличимые кнопки «Поднять стадию „…“»
#: (``10-UI-SPEC § Экран 36``). Не оракул: список стадий спрашивающий видит на
#: этом же экране.
NAME_TAKEN: Final = (
    "Стадия с таким названием уже есть: две стадии с одним названием дали бы "
    "две неразличимые кнопки «Поднять стадию»"
)

#: Всплытие уникальности позиции — ДЕФЕКТ, и текст отказа обязан это говорить,
#: а не притворяться отказом по вводу: позиция снаружи не подаётся, а
#: вычисляется под блокировкой строки воронки.
POSITION_CLASH: Final = (
    "Позиции стадий разошлись: заведение стадии задело занятую позицию, "
    "хотя позиция считается в базе и под блокировкой воронки"
)

#: Строка воронки под блокировкой: писатели состава одной воронки (заведение,
#: перестановка, архивация) идут по очереди. ``for update`` у прикладной роли
#: законен — колоночный ``update`` на воронку выдан ревизией ``0035``.
_PIPELINE_SQL: Final[LiteralString] = (
    "select archived_at from app.pipeline where id = %s for update"
)

#: Позиция вычисляется ТЕМ ЖЕ оператором, что вставка. Агрегат без ``group by``
#: отдаёт одну строку и у пустой воронки (``max`` → ``null`` → ``0 + 1``).
_INSERT_SQL: Final[LiteralString] = (
    "insert into app.stage (id, tenant_id, pipeline_id, name, position)"
    " select %s, %s, %s, %s, coalesce(max(position), 0) + 1"
    "   from app.stage where pipeline_id = %s"
)


@register
class CreateStage(Command):
    """Завести стадию воронки; она встанет последней."""

    #: Идентификатор приходит снаружи — как у ``client.create`` (план 01-08) и
    #: ``custom_field.create``. Без него субъект действия был бы неизвестен до
    #: вставки, а идемпотентность перестала бы быть сквозной: повтор доставки
    #: создал бы вторую стадию.
    stage_id: UUID
    pipeline_id: UUID
    name: str = Field(description=f"Название стадии по-русски, до {STAGE_NAME_MAX} знаков")

    class Meta(CommandMeta):
        name = "stage.create"
        surfaces = frozenset({"api"})
        capability = "stage:create"
        # Право сводится к capability целиком: состав воронки — настройка
        # контура, у неё нет ответственного и нет дерева подчинения.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("stage", "stage_id")
        idempotency = "required"

    @field_validator("name")
    @classmethod
    def _name_is_a_stage_name(cls, value: str) -> str:
        """Правило названия — чистая функция ``10-02``; здесь только её вызов.

        Возвращается ОБРЕЗАННОЕ значение: два названия, различающиеся только
        пробелами по краям, разошлись бы с частичной уникальностью
        ``lower(name)``. Отказ ``StageInvariantError`` — ``ValueError``, и
        pydantic отдаёт его контрактом с именем поля (``422``), а не текстом
        ошибки базы: ``CHECK`` ревизии ``0035`` остаётся вторым рубежом.
        """
        return validate_name(value)


@handles(CreateStage)
async def create_stage(command: CreateStage, ctx: CommandContext) -> FeedFacts:
    """Вставить стадию последней. Тенант берётся из актора, а не из аргументов."""
    cursor = await ctx.uow.execute(_PIPELINE_SQL, (str(command.pipeline_id),))
    row = await cursor.fetchone()
    if row is None:
        # Чужой тенант и несуществующий идентификатор неразличимы: RLS
        # отфильтровывает строку до того, как её увидит `where`.
        raise SubjectNotFound(PIPELINE_NOT_FOUND)
    if row[0] is not None:
        raise CommandRejected(PIPELINE_ARCHIVED)

    try:
        await ctx.uow.execute(
            _INSERT_SQL,
            (
                str(command.stage_id),
                str(ctx.actor.tenant),
                str(command.pipeline_id),
                command.name,
                str(command.pipeline_id),
            ),
        )
    except Exception as conflict:
        # Конфликт читается по ИМЕНИ констрейнта, а не по тексту драйвера
        # (`custom_field_create.py`): имена объявлены списком в шапке `0035`.
        constraint = constraint_name_of(conflict)
        if constraint == "stage_live_name_uq":
            raise CommandRejected(NAME_TAKEN) from conflict
        if constraint == "stage_tenant_pipeline_position_uq":
            raise CommandRejected(POSITION_CLASH) from conflict
        raise

    # Имени стадии в payload нет: стадии переименовываемы, а лента бессрочна
    # (`10-PATTERNS § 2.2д`) — подпись берётся по адресу на чтении.
    return FeedFacts(
        title=f"Заведена стадия «{command.name}»",
        payload={"stage_id": str(command.stage_id), "pipeline_id": str(command.pipeline_id)},
    )
