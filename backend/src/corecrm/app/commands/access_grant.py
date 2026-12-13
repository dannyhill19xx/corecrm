"""``access.grant`` — временный доступ к одной записи (ACCESS-03).

**Зачем команда вообще существует.** Матричные пересечения решаются шарингом, а
не ветками иерархии (D-17, прямой урок Salesforce). Без временного доступа
единственным способом показать клиента коллеге из соседнего подразделения
остаётся правка дерева подчинения — то есть изменение модели видимости всей
организации ради одного разговора.

**Истечение стоит в предикате, а не в джобе.** Строка ``now() < g.valid_to``
живёт внутри ``app.can_see`` (ревизия ``0005``), поэтому доступ пропадает сам,
без чьего-либо участия. Джоб, который не запустился, оставляет доступ
действующим, и обнаруживается это по последствиям — то есть тогда, когда
объяснять уже поздно.

**Выдать доступ к записи, которую сам не видишь, нельзя** (``T-01-12-01``).
Иначе выдача превращается в оракул: подставляя идентификаторы, можно перечислить
контур, не увидев ни одной записи. Проверка видимости — это обычное чтение
``public.client``: RESTRICTIVE-политика отсекает невидимое до того, как строку
увидит запрос, поэтому «нет» и «не видно» неразличимы **по построению**, а не по
дисциплине автора запроса. Отказ идёт тем же исключением и тем же текстом, что
для несуществующего идентификатора, — текст поэтому константа, а не f-строка с
идентификатором внутри.

**«Зачем» обязательно и проверяется по существу.** ``NOT NULL`` в колонке ловит
только отсутствие значения: «ок» прошло бы и осталось в бессрочном журнале
навсегда. Вопрос, ради которого поле заведено, задают через полгода, и отвечать
на него будет эта строка.

**``compensatable``, а не ``reversible`` — и это не формальность.** Обратный
дифф для INSERT — это DELETE, а ``delete`` на ``app.record_grant`` прикладной
роли **не выдан** намеренно (ревизия ``0005``): выданный доступ обязан дожить в
аудите до конца истории записи. Объявить команду ``reversible`` значило бы
нарисовать в ленте кнопку «Откатить», которая падает в рантайме. Компенсация у
выдачи есть, и она продуктовая — ``access.revoke``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final, Literal, LiteralString

from pydantic import field_validator

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.domain.ids import ClientId, UserId

__all__ = [
    "GRANTEE_UNKNOWN",
    "MIN_REASON_LENGTH",
    "MIN_REASON_WORDS",
    "REASON_TOO_SHORT",
    "SUBJECT_NOT_FOUND",
    "VALID_TO_IN_THE_PAST",
    "VALID_TO_NAIVE",
    "GrantRecordAccess",
    "grant_record_access",
]

#: Текст отказа, общий для чужой записи и для несуществующего идентификатора.
#: КОНСТАНТА, а не f-строка: идентификатор внутри сообщения различал бы два
#: случая в логе, а лог читают те же люди, от которых существование записи
#: скрыто. Наружу этот текст всё равно не выходит — граница API подставляет
#: «Такой записи нет» (D-18, правило 4).
SUBJECT_NOT_FOUND: Final = "такой записи нет"

#: Человек, которому выдают доступ, обязан существовать в контуре. Отдельный
#: отказ вместо нарушения композитного внешнего ключа: 500 на опечатке в
#: идентификаторе — это отказ, который нечем объяснить пользователю.
GRANTEE_UNKNOWN: Final = "такого человека нет в контуре"

#: Минимальная длина «зачем» после схлопывания пробелов и минимальное число слов.
#: Пороги низкие намеренно: цель — отсечь «ок» и «аудит», а не заставить писать
#: сочинение. Требование длинного текста даёт длинный бессмысленный текст.
MIN_REASON_LENGTH: Final = 8
MIN_REASON_WORDS: Final = 2

REASON_TOO_SHORT: Final = "Опишите, зачем нужен доступ: через полгода одного слова не хватит"

VALID_TO_IN_THE_PAST: Final = "Срок действия обязан быть в будущем"

#: Время без зоны — это не момент, а строка, которую каждый читает по-своему.
VALID_TO_NAIVE: Final = "Укажите момент вместе с часовым поясом"

#: Читается **под политикой спрашивающего**: второго условия видимости здесь нет
#: и быть не должно (план 01-09 — второе место, где написан тот же предикат, это
#: второе место, где он может разойтись с первым).
_VISIBLE_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

_GRANTEE_SQL: Final[LiteralString] = "select 1 from app.app_user where id = %s and is_active"

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.record_grant"
    " (id, tenant_id, subject_kind, subject_id, grantee_user_id, granted_by, reason, valid_to)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s)"
)

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Выдан временный доступ"


@register
class GrantRecordAccess(Command):
    """Выдать временный доступ к записи."""

    #: Вид записи. ``Literal``, а не ``str``: ``CHECK``-ограничение таблицы
    #: допускает только ``client``, и узнавать об этом из 500-й ошибки не нужно.
    subject_kind: Literal["client"] = "client"
    subject_id: ClientId
    grantee_user_id: UserId
    valid_to: datetime
    reason: str

    class Meta(CommandMeta):
        name = "access.grant"
        # Только человек. Право расширять чужую видимость автономному агенту в
        # фазе 1 не отдаётся: он не может ответить на вопрос «зачем» так, чтобы
        # ответ был проверяемым, а именно этот ответ и есть смысл поля `reason`.
        surfaces = frozenset({"api"})
        capability = "access_grant:create"
        # Право сводится к capability целиком: выдать временный доступ может
        # тот, кому дано `access_grant:create`, и никакого предиката сверх
        # этого нет — видимость субъекта проверяет RLS.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("client", "subject_id")
        idempotency = "required"

    @field_validator("reason")
    @classmethod
    def _reason_answers_the_question(cls, value: str) -> str:
        """Схлопнуть пробелы и убедиться, что ответ есть по существу."""
        text = " ".join(value.split())
        if len(text) < MIN_REASON_LENGTH or len(text.split()) < MIN_REASON_WORDS:
            raise ValueError(REASON_TOO_SHORT)
        return text

    @field_validator("valid_to")
    @classmethod
    def _valid_to_is_a_future_moment(cls, value: datetime) -> datetime:
        """Срок обязан быть моментом в будущем.

        Проверка стоит здесь, а не в ``CHECK``-ограничении, потому что
        ``record_grant_period_check`` отвечает нарушением целостности, то есть
        500-й ошибкой, — а ошибка целиком в пользовательском вводе.
        """
        if value.tzinfo is None:
            raise ValueError(VALID_TO_NAIVE)
        if value <= datetime.now(UTC):
            raise ValueError(VALID_TO_IN_THE_PAST)
        return value


@handles(GrantRecordAccess)
async def grant_record_access(command: GrantRecordAccess, ctx: CommandContext) -> FeedFacts:
    """Проверить видимость записи, вставить выдачу, вернуть факты для ленты."""
    visible = await ctx.uow.execute(_VISIBLE_SQL, (str(command.subject_id),))
    if await visible.fetchone() is None:
        raise SubjectNotFound(SUBJECT_NOT_FOUND)

    grantee = await ctx.uow.execute(_GRANTEE_SQL, (str(command.grantee_user_id),))
    if await grantee.fetchone() is None:
        raise CommandRejected(GRANTEE_UNKNOWN)

    await ctx.uow.execute(
        _INSERT_SQL,
        (
            str(uuid.uuid4()),
            str(ctx.actor.tenant),
            command.subject_kind,
            str(command.subject_id),
            str(command.grantee_user_id),
            str(ctx.actor.id),
            command.reason,
            command.valid_to,
        ),
    )

    # `valid_to` уходит в ленту строкой ISO: `payload` сериализуется шиной в
    # jsonb, а `datetime` в JSON не превращается сам.
    return FeedFacts(
        title=FEED_TITLE,
        body=command.reason,
        payload={
            "grantee_user_id": str(command.grantee_user_id),
            "valid_to": command.valid_to.isoformat(),
        },
    )
