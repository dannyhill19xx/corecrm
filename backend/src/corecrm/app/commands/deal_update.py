"""``deal.update`` — поправить имя, сумму и валюту сделки. Ни стадию, ни клиента.

## Три поля — и это решение, выраженное СОСТАВОМ ПОЛЕЙ, а не аккуратностью обработчика

Правимых полей ровно три: ``title``, ``amount``, ``currency``. ``stage_id`` и
приёмника ``client_id`` среди них НЕТ, и оба отсутствия — решения:

* **стадию двигает отдельная команда с отдельным правом** — ``deal.move_stage``
  (план ``10-10``, право ``deal:move_stage``). Довод дословно
  ``document_set_field.py:70-77``: право, покрывающее два действия, делает
  «разрешить агенту двигать» неотличимым от «разрешить переписывать сумму».
  Обработчик, который «просто не трогает» стадию, держал бы это дисциплиной;
  схема без поля делает это невыразимым — и в HTTP-контракте, и в любой
  tool-схеме, если поверхность когда-нибудь появится;
* **клиента не меняет никакая команда.** Перевесить сделку на другую карточку
  — операция объединения (``client.merge``, план ``10-17``, ревизия ``0038``), и
  колонка ``client_id`` ей до того момента даже не выдана в ``update``-гранте
  (``10-03``). ``client_id`` в этой команде — АДРЕС сделки и субъект ленты, а
  не приёмник.

Узел ``test_deal_update_has_exactly_five_fields_and_neither_the_stage_nor_a_
client_receiver`` сверяет состав РАВЕНСТВОМ.

## «Не подали» и «подали ``null``» — разные вещи, и различие несущее у суммы

Форма частичной правки — ``client_update_fields.py``: поле, которого в теле
нет, не трогается; поле, поданное ``null``, трогается и ставится в ``null``.
Там различие даёт словарь (``key in command.fields``); здесь поля плоские, и
различие даёт ``model_fields_set`` pydantic — множество имён, которые
ДЕЙСТВИТЕЛЬНО пришли в теле. Это та же форма «ключ присутствует», сказанная
средствами модели. Отдельный ``Unset``-сентинел типом поля не заводится
намеренно: он уехал бы в OpenAPI и в ``api-types.d.ts`` третьим состоянием
каждого поля, которого у HTTP-тела не существует, — у JSON есть «ключа нет»
и «ключ ``null``», третьего нет.

Почему это несущее: не подали ``amount`` ⇒ сумма не менялась; подали
``amount: null`` ⇒ сумму сняли, и сегмент денег на карточке исчезает
(``10-UI-SPEC § Деньги``). ``None`` как «не подали» сделал бы снятие суммы
невозможным.

## Два явных решения

**Снятие суммы ОСТАВЛЯЕТ валюту.** Валюта сделки — свойство переговоров, а не
суммы: Sheet «Новая сделка» позволяет выбрать валюту до того, как названа
сумма, и «валюта без суммы» — законное состояние базы
(``deal_amount_has_currency_ck`` запрещает только обратное). Снятие суммы,
уносящее валюту, заставило бы человека выбирать её заново при следующей
сумме, и на экране это выглядело бы как исчезнувший знак валюты. Узел —
``test_a_null_amount_clears_the_amount_and_leaves_the_currency``.

**Пустой дифф НЕ пишет строку ленты.** Подача тех же значений — не действие
над сделкой: строка «Сделка поправлена» без единого изменившегося поля
засоряла бы бессрочную историю (T-10-06-05). Список изменившихся полей
берётся из РЕЗУЛЬТАТА ``UPDATE … RETURNING`` — поле, поданное тем же
значением, не изменилось, и называть его изменившимся значит врать ленте.
Сам ``UPDATE`` при пустом диффе не исполняется (``where … is distinct from``),
поэтому ни образа в ``audit.change_log``, ни сдвига ``updated_at`` нет.
Строка ЖУРНАЛА (``app.action_log``) при этом есть: попытка была, и след её
полный — обработчик отдаёт ``None``, и шина не пишет ленту (форма
``client_delete.py``). Узел —
``test_a_repeated_submission_of_the_same_values_writes_no_feed_row``.

## Инвариант «сумма без валюты» — на РЕЗУЛЬТИРУЮЩЕЙ паре

Подача одной суммы к сделке, у которой валюта уже стоит, законна; подача суммы
к сделке без валюты — нет. Проверка на поданной паре отвергла бы первое,
проверка в базе ответила бы на второе ``CheckViolation`` и 500. Поэтому
обработчик читает строку, накладывает поданное и проверяет
``amount_requires_currency`` на результате — ``CommandRejected`` с тем же
текстом, что у валидатора ``deal.create``.

## ``REVERSIBLE`` без ``@compensates`` — форма ``document_set_field.py``

Обработчик делает ОДИН ``UPDATE`` одной строки. Обратное к нему — обратный
дифф из ``audit.change_log``: возврат прежних значений ИЗМЕНИВШИХСЯ колонок.
``stage_id`` в дифф не попадает по построению — команда её не пишет, — и
откат правки не откатит перенос, сделанный между правкой и откатом. Узел —
``test_reverting_an_update_restores_the_changed_columns_and_leaves_the_stage_alone``.

## Поверхность ОДНА — ``api``, право ``deal:update``

Агенту право не выдаётся (``app/defaults.py``): контракт фазы не даёт агенту
переписывать сумму (P10-12), а «двигать» — отдельная команда и отдельное право.
Идентификатор сделки и клиента приходят снаружи; ``idempotency = "required"``
— двойной клик по «Сохранить» обязан дать одну правку.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Final, LiteralString

from pydantic import Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.deals.deal import (
    AMOUNT_WITHOUT_CURRENCY,
    CURRENCY_PATTERN,
    DEAL_TITLE_MAX,
    amount_requires_currency,
    validate_amount,
    validate_currency,
    validate_title,
)
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass

__all__ = [
    "DEAL_UNKNOWN",
    "EDITABLE_FIELDS",
    "FEED_TITLE",
    "UpdateDeal",
    "update_deal",
]

#: Сделки нет — или она принадлежит другому клиенту. Один текст на обе причины:
#: различить их значило бы сообщить, что сделка с таким идентификатором
#: существует у КОГО-ТО ЕЩЁ (D-18, правило 4; форма ``DOCUMENT_UNKNOWN``).
DEAL_UNKNOWN: Final = "сделки нет или она принадлежит другому клиенту"

#: Заголовок записи ленты. Про ДЕЙСТВИЕ: значения — в ``audit.change_log``.
FEED_TITLE: Final = "Сделка поправлена"

#: Три правимых поля — в порядке колонок ``UPDATE``. Ни ``stage_id``, ни
#: ``client_id``: довод в докстроке модуля.
EDITABLE_FIELDS: Final[tuple[str, ...]] = ("title", "amount", "currency")

#: Карточка читается ПОД СВОИМИ политиками: RLS отсёк невидимое до ``where``.
_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

#: Текущие значения трёх полей. Предикат по клиенту — часть проверки, а не
#: удобство: сделка чужой карточки того же тенанта видна по RLS.
_SELECT_SQL: Final[LiteralString] = (
    "select title, amount, currency from app.deal where id = %s and client_id = %s"
)

#: Один ``UPDATE`` одной строки. ``where … is distinct from`` — пустой дифф не
#: исполняется вовсе. ``returning old.* / new.*`` — PostgreSQL 18: список
#: изменившихся полей берётся из РЕЗУЛЬТАТА, а не из поданного тела.
_UPDATE_SQL: Final[LiteralString] = (
    "update app.deal set title = %s, amount = %s, currency = %s, updated_at = now()"
    " where id = %s and (title, amount, currency) is distinct from (%s, %s, %s)"
    " returning old.title is distinct from new.title,"
    "           old.amount is distinct from new.amount,"
    "           old.currency is distinct from new.currency"
)


@register
class UpdateDeal(Command):
    """Поправить имя, сумму или валюту сделки. Поле, которого нет в теле, не \
трогается; поле, поданное null, снимается. Стадию двигает deal.move_stage."""

    deal_id: uuid.UUID
    client_id: ClientId
    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=DEAL_TITLE_MAX,
        description="Новое имя сделки. Не подано — не меняется.",
    )
    amount: Decimal | None = Field(
        default=None,
        description=(
            "Сумма в основных единицах валюты (рубли, не копейки), до двух знаков. "
            "null — снять сумму; валюта при этом остаётся."
        ),
    )
    currency: str | None = Field(
        default=None,
        pattern=CURRENCY_PATTERN,
        description="Код валюты ISO 4217, три заглавные латинские буквы. null — снять.",
    )

    class Meta(CommandMeta):
        name = "deal.update"
        # ТОЛЬКО api: агент сумму не переписывает (P10-12), а двигает — другой
        # командой под другим правом.
        surfaces = frozenset({"api"})
        # Своё право, не `deal:create` и не `deal:move_stage` — довод в
        # докстроке модуля (`document_set_field.py:70-77`).
        capability = "deal:update"
        authorize = None
        # REVERSIBLE, и это проверяемо: один UPDATE одной строки, обратное —
        # обратный дифф изменившихся колонок generic-механизмом.
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"
        # Правка СДЕЛАНА человеком — наблюдение, не вывод.
        feed = FeedSpec(record_class=RecordClass.OBSERVED)

    @field_validator("title")
    @classmethod
    def _the_title_is_a_deal_title(cls, value: str | None) -> str | None:
        """Чистое правило ``validate_title`` — на поданном имени; ``None`` не имя."""
        return None if value is None else validate_title(value)

    @field_validator("amount")
    @classmethod
    def _the_amount_fits_the_column(cls, value: Decimal | None) -> Decimal | None:
        """Чистое правило ``validate_amount``; ``None`` — «снять» и проходит."""
        return validate_amount(value)

    @field_validator("currency")
    @classmethod
    def _the_currency_is_a_code(cls, value: str | None) -> str | None:
        """Форма кода — ``validate_currency``. Пара проверяется в обработчике на результате."""
        return None if value is None else validate_currency(value)

    def given(self) -> frozenset[str]:
        """Имена правимых полей, которые ДЕЙСТВИТЕЛЬНО пришли в теле."""
        return frozenset(EDITABLE_FIELDS) & frozenset(self.model_fields_set)


@handles(UpdateDeal)
async def update_deal(command: UpdateDeal, ctx: CommandContext) -> FeedFacts | None:
    """Клиент видим → сделка его → пара на результате → один ``UPDATE`` → факты.

    Порядок проверок — часть предмета (форма ``document_set_field.py``):
    видимость клиента раньше принадлежности сделки, иначе отказ рассказал бы о
    существовании чужой карточки. ``None`` вместо фактов — пустой дифф: строки
    ленты не будет, строка журнала останется.
    """
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    cursor = await ctx.uow.execute(_SELECT_SQL, (str(command.deal_id), str(command.client_id)))
    row = await cursor.fetchone()
    if row is None:
        raise CommandRejected(DEAL_UNKNOWN)

    given = command.given()
    current = dict(zip(EDITABLE_FIELDS, row, strict=True))
    merged = {
        field: getattr(command, field) if field in given else current[field]
        for field in EDITABLE_FIELDS
    }
    if amount_requires_currency(merged["amount"], merged["currency"]):
        raise CommandRejected(AMOUNT_WITHOUT_CURRENCY)

    values = tuple(merged[field] for field in EDITABLE_FIELDS)
    cursor = await ctx.uow.execute(_UPDATE_SQL, (*values, str(command.deal_id), *values))
    outcome = await cursor.fetchone()
    if outcome is None:
        # Ни одна из трёх колонок не изменилась — UPDATE не исполнялся.
        return None

    changed = [field for field, differs in zip(EDITABLE_FIELDS, outcome, strict=True) if differs]
    # `payload` называет ИМЕНА изменившихся полей, не значения: «было → стало»
    # строится из `audit.change_log`, второй дом тех же значений разошёлся бы.
    return FeedFacts(
        title=FEED_TITLE,
        body=str(merged["title"]),
        payload={"deal_id": str(command.deal_id), "changed": changed},
    )
