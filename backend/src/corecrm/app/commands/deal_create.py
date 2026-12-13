"""``deal.create`` — завести сделку у клиента: DEAL-01, DEAL-03, DEAL-04.

Сделка — обычный домен: команда → шина → журнал → лента. Два решения этого
модуля не следуют из каркаса ``task_create.py`` и потому записаны здесь, а не
подразумеваются.

## Поверхность ОДНА — ``api``, и это расхождение с картой паттернов, решённое вслух

``10-PATTERNS § 2.2ж`` предлагал ``surfaces = {"api", "agent"}`` по образцу
``task_create.py``. Контракт экранов говорит иначе: **P10-12** требует, чтобы
отсутствие агентского создания сделки было МЕХАНИЧЕСКИМ — «у команды создания
нет записи в ``AGENT_ACTIONS``, и гейт ``test_agent_surface_copy.py`` красен в
обе стороны». Расхождение разрешено в пользу контракта, и вот довод: ни одно из
пятнадцати требований фазы не просит агента заводить сделку; ``DEAL-05``
говорит «двигает по стадиям», а не «заводит»; кнопка «Агент завёл сделку»
обещала бы то, чего не бывает. Промпт-инжекшн, предлагающий «заведи сделку на
миллион», обязан упираться в отсутствие инструмента, а не в порог политики.

Что держит рубеж (три прибора, каждый со своим красным):

* ``surfaces = frozenset({"api"})`` — объявление; узел
  ``test_deal_create_has_exactly_the_api_surface_and_declares_its_class``
  сверяет РОВНО ``{"api"}`` по реестру;
* ``tests/boundary/test_deal_has_no_agent_creation.py`` — двусторонний гейт:
  ни одна команда создания сделки в реестре не объявляет ``agent``, и в
  словарях ``AGENT_ACTIONS`` / ``AGENT_FIRST_ACTION_LABELS`` нет подписи для неё;
* ``tests/boundary/test_agent_surface_copy.py`` — существующий гейт подписей:
  подсаженная поверхность без подписи и подпись без поверхности красят его.

Право ``deal:create`` роли ``AGENT`` не выдаётся — тем же доводом, что у
``document:create``: право нечем применить, и у роли агента оно выглядело бы
разрешением на то, чего команда ему не предлагает (``app/defaults.py``).

## Стадия — ПЕРВАЯ ЖИВАЯ по ``position``, прочитанная из базы

Поля ``stage_id`` у команды нет: куда встаёт новая сделка — утверждение о
продукте, а не о вызывающем. «Первая» берётся запросом ``order by position, id
limit 1`` среди живых стадий в ТОЙ ЖЕ транзакции. Список
``DEFAULT_STAGE_NAMES`` сюда не тянется ни под каким видом: администратор
правит состав воронки (``stage.create`` / ``stage.reorder`` / ``stage.archive``),
и второй источник правды о нём разошёлся бы с первым в первый же день правки —
например, положив сделку на архивированную «первую» стадию.

Воронка — единственная живая воронка тенанта (``10-RESEARCH § 4.4``: «одна
воронка на тенанта в v1»). Поля ``pipeline_id`` у команды нет по той же причине.

## Валидаторы модели ЗОВУТ чистые правила ``app/deals/deal.py``, а не повторяют их

Отказ валидатора виден в HTTP-контракте ``422`` с указанием поля. Сумма без
валюты отвергается ПОЛЕМ ``currency``, а не ``CheckViolation``
``deal_amount_has_currency_ck`` из базы: человек, заполняющий Sheet «Новая
сделка», обязан узнать, какое поле не заполнено, а ``CheckViolation`` дал бы
500 и текст драйвера. Правило пары стоит на ``currency`` с
``validate_default=True`` — иначе валидатор не запускается на умолчании
``None``, и подача одной суммы прошла бы до базы.

**Единица суммы — та, что объявлена ``deal.py``: рубли, ``numeric(14,2)``.**
Сумма приходит в теле в рублях и уходит в столбец В ТОЙ ЖЕ ЕДИНИЦЕ; команда не
вводит второго пересчёта и не обходит первого. Узел
``test_the_amount_arrives_in_rubles_and_is_stored_unchanged_through_the_command``
держит это через командный путь — проба срывом домножением на 100 красит его
``45000050.00 == 450000.50``.

## ``origin_event_id`` НЕ пишется ни одной командой фазы — и это НАЗВАННЫЙ пропуск

``DEAL-03`` («связана с клиентом и с историей, из которой выросла») закрывается
двумя половинами: связью с клиентом (``client_id`` обязателен полем — сделка
без клиента не собирается) и строкой ленты о создании, которую пишет шина
(``subject = Subject("client", "client_id")``). Колонка ``origin_event_id``
заведена ``10-03`` под случай, когда сделку заводят ИЗ записи ленты; такого
экрана фаза не строит (``10-UI-SPEC § Данные``: ``origin_event_id`` ``null`` ⇒
строки провенанса нет). Колонка остаётся ``null`` при вставке и не подаётся
полем; долг заведён номером и владельцем — ``deferred-items.md``, **D-10-06**.

## Субъект — КЛИЕНТ, идентификатор — снаружи, ``REVERSIBLE`` без компенсации

``Subject("client", "client_id")`` — шина пишет ``history_event`` только при
``subject.kind == "client"`` (таблица цены в ``task_create.py``); субъект
``deal`` оставил бы создание без строки в ленте, то есть без Экрана 18 и без
кнопки «Откатить». ``deal_id`` приходит СНАРУЖИ (``custom_field_create.py``):
без него субъект действия был бы неизвестен до вставки, а идемпотентность
перестала бы быть сквозной. ``REVERSIBLE``: обработчик делает ОДИН ``INSERT``,
обратное к нему — ``DELETE`` обратным диффом ``audit.change_log``; грант
``delete`` выдан ревизией ``0036`` ровно под это.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Final, LiteralString

from pydantic import Field, ValidationInfo, field_validator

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
    "FEED_TITLE",
    "NO_LIVE_PIPELINE",
    "NO_LIVE_STAGE",
    "PIPELINE_OF_TENANT_SQL",
    "CreateDeal",
    "create_deal",
]

#: Отказ обработчика: у тенанта нет живой воронки — сделку некуда положить.
#: Не оракул: состав воронок спрашивающий видит на Экране 36.
NO_LIVE_PIPELINE: Final = "В контуре нет живой воронки — сделку некуда положить"

#: Отказ обработчика: воронка есть, а живой стадии в ней нет. Отдельный текст:
#: «заведите воронку» и «заведите стадию» — разные починки.
NO_LIVE_STAGE: Final = "У воронки нет ни одной живой стадии — сделке негде встать"

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Сделка заведена"

#: Карточка читается ПОД СВОИМИ политиками: RESTRICTIVE-политика ревизии ``0005``
#: уже отсекла невидимое, поэтому «нет» и «чужой» неразличимы по построению.
_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

#: Единственная живая воронка тенанта. ``order by position, created_at, id`` —
#: детерминированный выбор на день, когда воронок станет две: тогда поле
#: команды появится решением, а не этот запрос перестанет быть однозначным.
#:
#: **Имя ПУБЛИЧНОЕ, и это не стиль (``IN-04``).** Читателей у запроса двое:
#: обработчик ниже и рубеж сида сделок (``cli.seed_deals``), который обязан
#: спросить воронку ТЕМ ЖЕ запросом — иначе он проверял бы не то, что сделает
#: команда. Довод рубежа верен и записан у него; неверным было имя: ведущее
#: подчёркивание означает «не для вызывающих», и вызывающий, импортировавший
#: приватное имя, остаётся без предупреждения в день, когда его переименуют.
#:
#: **Дом — здесь, а не в** ``app/deals/stages.py``, куда просилось общее имя.
#: Тот модуль объявляет себя ЧИСТЫМ первой строкой докстроки («ни SQL, ни
#: ``UnitOfWork``, ни ``pydantic``-моделей»), и запрос там нарушил бы
#: объявление, которое держит узел
#: ``tests/unit/test_stage_rules.py::…the_rules_module_went_into_infrastructure``
#: — пусть и не по признаку импорта. Владелец запроса — команда, которая его
#: ИСПОЛНЯЕТ; сид её читает и остаётся читателем.
PIPELINE_OF_TENANT_SQL: Final[LiteralString] = (
    "select id from app.pipeline where archived_at is null"
    " order by position, created_at, id limit 1"
)

#: Первая ЖИВАЯ стадия воронки — по позиции, из базы, в той же транзакции.
#:
#: **``for share`` — тот же рубеж, что у переноса (``WR-02``), и цена его здесь
#: НЕ та же.** Довод целиком — у ``deal_move_stage._STAGE_SQL``: без блокировки
#: этот ``SELECT`` видит стадию живой по снимку, снятому до коммита архиватора,
#: RI-проверка внешнего ключа ``archived_at`` не смотрит, и новая сделка
#: садится на убранную стадию — исчезая с доски и из среза «Воронка» молча.
#:
#: **Что делает ``LIMIT`` под блокировкой — ЗАМЕРЕНО, и замер опроверг
#: ожидание** (PostgreSQL 18.4, роль ``corecrm_app``, узлы
#: ``test_a_create_cannot_land_on_a_stage_being_archived`` и
#: ``…_refuses_loudly_when_the_only_live_stage_is_being_archived``).
#:
#: Ожидалось, что заблокированная строка после коммита архиватора
#: перечитывается (EvalPlanQual), предикат живости на ней не выполняется, строка
#: отбрасывается — и ``LIMIT``, уже «истраченный» на неё, к следующей кандидатке
#: НЕ переходит, то есть команда отказывает ``NO_LIVE_STAGE`` при живых соседях.
#:
#: Измерено обратное и лучшее: при стадиях «Первая», «Вторая», «Третья» и
#: архивируемой «Первой» запрос возвращает **«Вторую»** — ``Limit`` считает
#: ВОЗВРАЩЁННЫЕ строки, а отброшенная рехеком к счёту не относится. Значит в
#: этой гонке сделка садится на настоящую первую живую стадию, и человек
#: ничего не замечает.
#:
#: Второй узел закрывает край: если живых кандидаток БОЛЬШЕ НЕТ, запрос отдаёт
#: ноль строк — ``NO_LIVE_STAGE``, громкий отказ, а не посадка на убираемую.
_FIRST_STAGE_SQL: Final[LiteralString] = (
    "select id from app.stage where pipeline_id = %s and archived_at is null"
    " order by position, id limit 1 for share"
)

#: ``stage_entered_at`` — момент вставки в операторе; ``origin_event_id`` не
#: подаётся и остаётся ``null`` (D-10-06).
_INSERT_SQL: Final[LiteralString] = (
    "insert into app.deal"
    " (id, tenant_id, client_id, pipeline_id, stage_id, title, amount, currency,"
    "  stage_entered_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, now())"
)


@register
class CreateDeal(Command):
    """Завести сделку у клиента: имя, при желании сумма с валютой. Встаёт на \
первую живую стадию воронки."""

    #: Идентификатор приходит снаружи — довод в докстроке модуля.
    deal_id: uuid.UUID
    client_id: ClientId
    title: str = Field(
        min_length=1,
        max_length=DEAL_TITLE_MAX,
        description="Имя сделки. Обязательно: карточка без имени нечитаема при двух сделках.",
    )
    amount: Decimal | None = Field(
        default=None,
        description="Сумма в основных единицах валюты (рубли, не копейки), до двух знаков.",
    )
    currency: str | None = Field(
        default=None,
        pattern=CURRENCY_PATTERN,
        # Валидатор пары обязан запускаться и на умолчании — см. докстроку.
        validate_default=True,
        description="Код валюты ISO 4217, три заглавные латинские буквы. Обязателен при сумме.",
    )

    class Meta(CommandMeta):
        name = "deal.create"
        # ТОЛЬКО api. Расхождение с 10-PATTERNS § 2.2ж и его разрешение в
        # пользу P10-12 — в докстроке модуля; рубеж держат три прибора.
        surfaces = frozenset({"api"})
        capability = "deal:create"
        # Право сводится к capability целиком: сделку заводит тот, кто видит
        # карточку (RLS) и держит `deal:create`. Предиката сверх нет.
        authorize = None
        # REVERSIBLE, и это проверяемо: один INSERT, обратное — DELETE
        # generic-механизмом; грант `delete` выдан ревизией `0036`.
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        # `required`: двойной клик по «Создать сделку» обязан дать одну сделку.
        idempotency = "required"
        # Сделка ЗАВЕДЕНА человеком — наблюдение, не вывод.
        feed = FeedSpec(record_class=RecordClass.OBSERVED)

    @field_validator("title")
    @classmethod
    def _the_title_is_a_deal_title(cls, value: str) -> str:
        """Чистое правило ``validate_title``: обрезка, непустота, без управляющих."""
        return validate_title(value)

    @field_validator("amount")
    @classmethod
    def _the_amount_fits_the_column(cls, value: Decimal | None) -> Decimal | None:
        """Чистое правило ``validate_amount``: масштаб, знак, предел столбца."""
        return validate_amount(value)

    @field_validator("currency")
    @classmethod
    def _the_currency_is_a_code_and_the_amount_has_one(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        """Форма кода — ``validate_currency``; пара «сумма — валюта» — на этом поле.

        Пара проверяется ЗДЕСЬ, а не ``model_validator``'ом, ради имени поля в
        ``422``: у ``model_validator`` адрес отказа — тело целиком, у поля —
        ``currency``, то есть ровно то, что человеку заполнить. ``amount``
        объявлен выше и уже провалидирован; если он отвергнут, в ``info.data``
        его нет — и пара не проверяется, чтобы не назвать вторую причину.
        """
        if value is not None:
            validate_currency(value)
        if "amount" in info.data and amount_requires_currency(info.data["amount"], value):
            raise ValueError(AMOUNT_WITHOUT_CURRENCY)
        return value


@handles(CreateDeal)
async def create_deal(command: CreateDeal, ctx: CommandContext) -> FeedFacts:
    """Клиент видим → воронка жива → живая стадия есть → вставка.

    Каждая проверка имеет смысл только после предыдущей. Первая — субъект
    (``SubjectNotFound``: тот же 404 и то же тело, что у чтения карточки), и
    отказ «клиента нет» и «клиент чужой» — ОДИН текст: RLS отфильтровывает
    чужую строку до того, как её увидит ``where``.
    """
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    cursor = await ctx.uow.execute(PIPELINE_OF_TENANT_SQL)
    pipeline = await cursor.fetchone()
    if pipeline is None:
        raise CommandRejected(NO_LIVE_PIPELINE)
    pipeline_id = pipeline[0]

    cursor = await ctx.uow.execute(_FIRST_STAGE_SQL, (str(pipeline_id),))
    stage = await cursor.fetchone()
    if stage is None:
        raise CommandRejected(NO_LIVE_STAGE)
    stage_id = stage[0]

    await ctx.uow.execute(
        _INSERT_SQL,
        (
            str(command.deal_id),
            str(ctx.actor.tenant),
            str(command.client_id),
            str(pipeline_id),
            str(stage_id),
            command.title,
            command.amount,
            command.currency,
        ),
    )

    # `payload` называет АДРЕСА: идентификатор сделки и стадии. Имени стадии
    # нет (10-PATTERNS § 2.2д) — стадии переименовываемы, лента бессрочна.
    # `body` — имя сделки: короткое по объявлению, оно и есть подпись строки.
    return FeedFacts(
        title=FEED_TITLE,
        body=command.title,
        payload={"deal_id": str(command.deal_id), "stage_id": str(stage_id)},
    )
