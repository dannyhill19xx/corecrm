"""Доска стадий: состояние ОДНИМ запросом, окно лишней строкой, ни одного «из N».

Три раздела, ради которых модуль выглядит именно так.

**Счёт стадии ЗАКОНЕН, а общий счёт списка — нет, и различие записано здесь
(P10-05).** ``queries/clients.py`` (строки 108–116) запрещает счётчик любой
формы у страницы списка: «показано 12 из 40» раскрывает объём невидимого
(D-18). ``deal_count`` на этот запрет не наступает, потому что считает не
«сколько всего», а «сколько ВИДНО спрашивающему на этой стадии» — наименьший
ответ на вопрос стадии, то есть содержание доски, а не табло. Условия два, и
оба держатся узлами: счёт скоупится ТЕМ ЖЕ соединением, что окно карточек
(``test_the_count_counts_only_what_the_asker_sees``), и рядом с ним нет числа
отрисованного — «есть ли за окном ещё» есть ``has_more: bool`` от ЛИШНЕЙ
строки (``LIMIT window + 1``), а числа остатка нет ни в одном поле
(``test_the_response_models_carry_no_number_of_the_remainder``). То же
относится к ``without_amount`` — счёту сделок стадии без суммы среди ВИДИМЫХ:
голая сумма по одиннадцати из четырнадцати выглядит как сумма по четырнадцати
(P10-08), и число, которое это различие называет, есть мера наблюдённого.

**Порядок колонки ОБЪЯВЛЕН, и он один на доску и на выгрузку.** Открытый вопрос
9 контракта закрыт: внутри колонки сделки идут по дате последнего перехода,
свежие сверху, тай-брейк — ``id`` (``BOARD_ORDER``). Не по сумме: сортировка
по величине есть акцент на деньгах, запрещённый критерием 1 ``10-UI-SPEC``.
``nulls last`` у порядка НЕТ намеренно: ``stage_entered_at`` объявлен ``not
null`` ревизией ``0036``, упорядочивать ему нечего, а ``desc nulls last`` не
совпал бы с ключом ``deal_board_idx`` (``desc`` ⇒ ``nulls first``), и
планировщик сортировал бы окно заново. ТОТ ЖЕ порядок обязан стоять в
выгрузке доски (план ``10-12``): две сортировки одного списка — это два
ответа на один вопрос. До появления второго потребителя порядок охраняет
канарейка ``test_deal_board_cost.py``, и снять её обязан план ``10-12``
вместе с появлением выгрузки.

**Один запрос, а не пять.** Шапка колонки (счёт, суммы по валютам, «без
суммы»), окно карточек и версия состава берутся одним оператором из одного
CTE ``visible`` — дословно довод ``queries/agent_metrics.py`` (строки
385–388): «пять запросов дали бы пять разных „сейчас“ и пять разных снимков
журнала». Два запроса — агрегаты отдельно, окно отдельно — на границе секунды
показали бы счёт 14 и тринадцать карточек. Скоуп видимости стоит ОДИН раз, в
``visible``: ``join public.client`` под транзакцией спрашивающего; невидимую
карточку отсекает RESTRICTIVE-политика ``visibility`` ревизии ``0005`` до того,
как строка попадёт хоть в одну из трёх половин. Два места скоупа — два места,
где он может разойтись, и разойдутся они в пользу утечки.

Тенанта в ``where`` нет — его ставит RLS (``queries/custom_fields.py``).

**Блок на карточке клиента читает ТЕ ЖЕ сделки и ТЕМ ЖЕ порядком** (Экран 35,
:func:`client_deals`). Своего экрана с собственной лентой у сделки НЕТ
(``P10-10``): ``DEAL-03`` говорит «связана с клиентом и с историей, из которой
выросла», а история, из которой выросла сделка, — это история КЛИЕНТА.
Отдельный экран пришлось бы наполнить той же лентой, то есть завести второй
дом единственной истории продукта.

Три поля блока МОЛЧАТ, и молчат одинаково — исправным с виду экраном
(``10-UI-SPEC § Цепочка``, звенья 6 и 7): непереданное поле в браузере есть
``undefined``, а не ошибка. Без ``agent_fact`` со строки пропадает обоснование
хода агента, без ``can_revert_stage`` — кнопка «Откатить», без
``stage_changed_event_id`` — строка «Показать в истории», и ни одно из трёх
исчезновений не краснеет само. Поэтому все три объявлены КОНТРАКТОМ, а гейт
``tests/boundary/test_deal_block_contract.py`` спрашивает ``openapi.json``:
«поле есть в запросе» и «поле есть в контракте» — разные утверждения, и второе
из первого не следует.

**Факт хода и адрес записи берутся из ЛЕНТЫ, а не из ``action_log``
напрямую.** Второго журнала переходов нет и не будет — решение 2 владельца
дословно: «полная история переходов УЖЕ лежит в ``action_log`` + AFTER-триггере
с before/after-образами (фаза 1); второй журнал того же факта — два источника
правды, которые разойдутся». Лента при этом и есть то, что человек ВИДИТ, а
адрес фрагмента живёт в её ``payload`` (``deal.move_stage``, план ``10-10``):
второй путь к тому же факту разошёлся бы с первым на первой же правке шины.

**Скоуп блока — ОДИН ``public.client`` в CTE ``asked``, и он же различает три
ответа.** Карточки нет или карточка не видна ⇒ ``None``, и граница отвечает на
оба случая ОДНИМ ``404`` (отказ не оракул). Карточка есть, сделок нет ⇒ ПУСТОЙ
список: блока нет вовсе (D-72), а не заголовок с прочерком. Клиент стоит в
``from``, а не в ``join``, именно ради этого различия — ``join`` схлопнул бы
«карточки нет» и «сделок нет» в один пустой результат; ``join public.client``
доски остаётся единственным в модуле.

**Замер стоимости доски** (2026-09-23, ``test_deal_board_cost.py``, PostgreSQL
18.4 в testcontainers, ``explain (analyze, buffers)``, медиана трёх прогонов
под ролью приложения, снято ТРИЖДЫ — тремя запусками файла). Контур: 500
сделок, 6 стадий, 25 карточек; сделки положены ПРОДУКТОВОЙ командой
``deal.create`` (сид сделок не кладёт до ``10-26``); спрашивает менеджер,
которому видимы 400 из 500. Окно 40.

* этот запрос (скоуп JOIN'ом под RLS): **14.21 / 15.86 / 20.07 мс**;
* тот же запрос с ПОВТОРОМ ``app.can_see('client', c.id,
  c.responsible_user_id)`` в тексте: **15.95 / 14.40 / 19.61 мс** — отношение
  «повтор / JOIN» **1.12, 0.91 и 0.98 раза**, то есть различие лежит В
  ПРЕДЕЛАХ разброса между соседними запусками (±10 %). Это ФАКТ, а не
  расхождение с 2.4–4.8 у списка клиентов (``queries/clients.py``): у доски
  другой план — три половины читают ``visible`` целиком агрегатами, и
  повторный вызов функции тонет в стоимости соединения с карточками, тогда
  как у списка он вставал в индексный путь с ``LIMIT 31``. Вывод тот же, что
  там, но по другому доводу: повтор не даёт ничего измеримого, а второе
  место предиката видимости — место, где скоуп может разойтись с политикой.
  Повтора в тексте нет.

Форма плана — на укрупнённом контуре (те же стадии, 5 500 строк): окно
каждой колонки читается упорядоченным ``Index Scan using deal_board_idx`` под
``Limit`` — 51 прочитанная строка на стадию ради 41 видимой, без ``top-N
heapsort``; агрегаты — ``Bitmap Index Scan`` по тому же индексу; полный
оператор — 31.3 мс одним прогоном. На пятистах (семь страниц) планировщик
честно берёт ``Seq Scan`` + top-N: прочитать семь страниц дешевле индекса,
и узел формы плана поставлен на контур, где предикат селективен. Что
измерено попутно и стало устройством запроса: с воронкой, заданной
СОЕДИНЕНИЕМ с CTE, индекс шёл ``Bitmap`` по ``(tenant_id, stage_id)`` без
``pipeline_id`` в условии, и окно досортировывалось top-N; скалярный
подзапрос (InitPlan) планировщик кладёт в ``Index Cond`` — см. комментарий
у ``_BOARD_SQL``.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString

from pydantic import BaseModel, ConfigDict, PlainSerializer

from corecrm.app.commands.action_revert import RevertAction
from corecrm.app.commands.deal_move_stage import MoveDealStage
from corecrm.app.exports import Slice
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.client_card import ACTIVE_CLIENT
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.history_feed import AgentFact, span_provenance
from corecrm.app.queries.pipeline import composition_version
from corecrm.domain.access import capability, has_capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId

__all__ = [
    "BOARD_ORDER",
    "DEAL_EXPORT_HEADER",
    "DEFAULT_WINDOW",
    "MOVE_COMMAND",
    "REVERT_CAPABILITY",
    "BoardColumn",
    "BoardView",
    "ClientDeal",
    "ClientRef",
    "CurrencyTotal",
    "DealCard",
    "StageRef",
    "board",
    "board_export",
    "client_deals",
]

#: Окно колонки. Число — из ``10-UI-SPEC § Экран 34`` (P10-04): колонка НЕ
#: виртуализуется, окно плюс существующая ``CTA_SHOW_MORE``; условие возврата
#: виртуализации названо там же числом (Density Acceptance).
DEFAULT_WINDOW: Final = 40

#: Объявленный порядок колонки. Одна константа на окно и на агрегат — и на
#: выгрузку (``10-12``): второму потребителю не с чего писать свою.
BOARD_ORDER: Final[LiteralString] = "stage_entered_at desc, id desc"

#: Разделитель внутри курсора. Ни в ISO-времени, ни в UUID не встречается.
_CURSOR_SEPARATOR: Final = "|"

#: Имя команды переноса — ВЗЯТОЕ У САМОЙ КОМАНДЫ, а не написанное строкой.
#: Колонка ``history_event.tool`` хранит ровно его, и литерал, набранный здесь
#: второй раз, разошёлся бы с реестром молча в день переименования.
MOVE_COMMAND: Final = MoveDealStage.Meta.name

#: Право отката — тоже у команды. Третье условие ``can_revert_stage``
#: спрашивается ИМ: кнопка, предложенная тому, кому откат запрещён, зовёт
#: предрешённый отказ, а неработающей кнопки не бывает.
REVERT_CAPABILITY: Final = capability(RevertAction.Meta.capability)

#: Сумма В РУБЛЯХ на границе API, JSON-числом. Единица хранения — те же рубли
#: (комментарий колонки ``app.deal.amount``, ревизия ``0036``), пересчёта
#: здесь нет и не из чего. В Python сумма остаётся ``Decimal`` — точной, как
#: в ``numeric(14,2)``; в JSON у ``Decimal`` по умолчанию строковая форма, а
#: контракт (``10-UI-SPEC § Данные``) требует ``number | null``: печатает его
#: ``formatAmount``. ``numeric(14,2)`` в ``float`` укладывается без потери
#: печатаемых знаков: 14 десятичных цифр < 2⁵³.
Money = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]


class ClientRef(BaseModel):
    """Ссылка на карточку: ``null`` невозможен — сделка без клиента не существует."""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    name: str


class StageRef(BaseModel):
    """Стадия ГОТОВЫМ именем: словаря стадий во фронтенде нет (DEAL-02, PLAT-05)."""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    name: str
    position: int


class DealCard(BaseModel):
    """Карточка доски: ровно то, что печатает колонка Экрана 34.

    ``agent_fact`` и ``can_revert_stage`` здесь ОТСУТСТВУЮТ (P10-13): пометка
    «двигал агент» на каждой карточке повторилась бы двести раз и обесценила
    бы себя; оба поля живут в блоке на карточке клиента (план ``10-10``).
    """

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    title: str
    client: ClientRef
    stage: StageRef
    amount: Money | None
    currency: str | None
    #: Считает БАЗА по датам, не по интервалу: «на стадии с сегодня» — НОЛЬ
    #: полных суток, и это ровно то различие, которое печатает экран. Тип
    #: ``int``, а не ``int | None``: ``stage_entered_at`` объявлен ``not null``
    #: ревизией ``0036``, значит ветка контракта «``null`` ⇒ сегмента нет»
    #: сервером НЕ производится — узел фронтенда на неё обязан подаваться
    #: синтетическим значением, иначе он зелен по построению.
    days_on_stage: int
    stage_changed_at: datetime
    origin_event_id: uuid.UUID | None


class ClientDeal(BaseModel):
    """Строка блока «Сделки» на карточке клиента — ровно то, что рисует Экран 35.

    Отдельная модель, а не :class:`DealCard` с двумя дописанными полями, и это
    решение: у карточки доски ``agent_fact``/``can_revert_stage`` ОТСУТСТВУЮТ
    намеренно (``P10-13``), а ``client`` у строки блока отсутствует так же
    намеренно — карточка клиента и есть тот клиент, повторять его в каждой
    строке значило бы печатать имя хозяина экрана трижды подряд.

    Умолчаний нет ни у одного поля, включая пустые по смыслу: умолчание
    сделало бы ключ НЕОБЯЗАТЕЛЬНЫМ в схеме OpenAPI, то есть контракт пообещал
    бы браузеру случай «ключа нет», которого сервер не порождает никогда
    (дословное правило :class:`~corecrm.app.queries.history_feed.AgentFact` и
    гейт ``test_no_response_model_declares_a_key_the_server_always_sends_as_optional``).
    """

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    title: str
    stage: StageRef
    amount: Money | None
    currency: str | None

    #: Считает БАЗА по датам — довод целиком у :class:`DealCard`.
    days_on_stage: int
    stage_changed_at: datetime

    #: Адрес записи ленты о ПОСЛЕДНЕМ переносе этой сделки — той самой, которую
    #: открывает «Показать в истории» (``?event=``, существующая семья адресов).
    #:
    #: ``null`` означает, что строки «Показать в истории» нет ВОВСЕ, а не
    #: неактивная кнопка: сделка, ни разу не переносившаяся, записи о переносе
    #: не имеет, и гашеная кнопка без видимой причины запрещена (``P7-14``).
    stage_changed_event_id: uuid.UUID | None

    #: Запись, из которой сделка выросла (``DEAL-03``). ``null`` ⇒ строки
    #: провенанса нет; «—» не рисуется.
    origin_event_id: uuid.UUID | None

    #: Обоснование ПОСЛЕДНЕГО переноса — и только если его сделал АГЕНТ.
    #:
    #: Тип СУЩЕСТВУЮЩИЙ: тот же, которым уже пользуются агентская лента и блок
    #: факта задачи «На сегодня». Второй «похожий на факт» тип означал бы второй
    #: способ показать один и тот же путь к первоисточнику, и разошлись бы они
    #: на первом же новом сегменте провенанса.
    #:
    #: ``claim`` пуст НАМЕРЕННО и по тому же доводу, что у задачи
    #: (:func:`corecrm.app.queries.tasks._item`): подпись к цитате у строки
    #: блока — сама строка сделки, стоящая выше в той же карточке, и вторая её
    #: копия положила бы одну фразу дважды в одно тело.
    agent_fact: AgentFact | None

    #: Кнопка отката у последнего перехода — форма ``canRevert`` фазы 1.
    #:
    #: ``bool``, а не ``bool | None``: «не знаю» на этом поле означает «кнопки
    #: нет», и различать эти два состояния экрану нечем.
    #:
    #: Считает СЕРВЕР, и условий три: запись о переносе есть · она не откатана ·
    #: у спрашивающего есть :data:`REVERT_CAPABILITY`. Четвёртое условие формы
    #: ``canRevert`` — обратимость действия — здесь КОНСТАНТА по декларации
    #: команды (``deal.move_stage`` объявлена ``REVERSIBLE``, и это утверждает
    #: узел ``test_deal_move_stage.py``); читать её из журнала значило бы
    #: завести второй дом уже объявленного факта.
    can_revert_stage: bool


class CurrencyTotal(BaseModel):
    """Сумма стадии в ОДНОЙ валюте: сложение наблюдённых значений, без курса."""

    model_config = ConfigDict(frozen=True)

    currency: str
    amount: Money


#: Колонка объявлена ниже, а пояснение живёт здесь, а не в докстроке класса:
#: докстрока модели уезжает в ``description`` схемы OpenAPI, и слово «total»
#: в объяснении покраснело бы в гейте вместе с настоящим нарушением
#: (``queries/clients.py``, комментарий у ``ClientPage``).
#:
#: У колонки полей больше, чем два у страницы, и каждое лишнее названо:
#: ``deal_count``, ``totals``, ``without_amount`` — счёт и мера НАБЛЮДЁННОГО
#: (P10-05, P10-08); ``has_more`` — ``bool`` без числа. Числа остатка за окном
#: нет ни в каком виде, и это держит узел по составу полей, а не память.
class BoardColumn(BaseModel):
    """Стадия с шапкой и окном карточек."""

    model_config = ConfigDict(frozen=True)

    stage: StageRef
    deal_count: int
    totals: list[CurrencyTotal]
    without_amount: int
    items: list[DealCard]
    has_more: bool
    next_cursor: str | None


class BoardView(BaseModel):
    """Доска: воронка, колонки в порядке ``position`` и версия состава."""

    model_config = ConfigDict(frozen=True)

    pipeline_id: uuid.UUID
    stages: list[BoardColumn]
    pipeline_version: str


def _encode_cursor(stage_id: uuid.UUID, card: DealCard) -> str:
    """Позиция последней выданной карточки в порядке ``BOARD_ORDER`` — И её колонка.

    Курсор адресует КОЛОНКУ: «Показать ещё» тянет одну стадию, а не всю
    доску. Общий курсор на доску означал бы, что окно одной колонки двигает
    окна всех. Стадия внутри курсора, а не рядом с ним: курсор, применённый к
    чужой колонке, дал бы страницу, которая не продолжает ничего.
    """
    raw = _CURSOR_SEPARATOR.join((str(stage_id), card.stage_changed_at.isoformat(), str(card.id)))
    return base64.urlsafe_b64encode(raw.encode()).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[uuid.UUID, datetime, uuid.UUID]:
    """Разобрать курсор строго. Любое отклонение — :class:`InvalidCursor`.

    Тип — тот же, что у списка клиентов: граница API переводит его в ``400``
    одним способом для всех курсоров продукта.
    """
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as broken:
        raise InvalidCursor("курсор не является корректной строкой") from broken

    parts = raw.split(_CURSOR_SEPARATOR)
    if len(parts) != 3:
        raise InvalidCursor("в курсоре не три части позиции")
    stage, when, identifier = parts
    try:
        stage_id = uuid.UUID(stage)
        deal_id = uuid.UUID(identifier)
    except ValueError as broken:
        raise InvalidCursor("часть курсора не идентификатор") from broken
    try:
        entered_at = datetime.fromisoformat(when)
    except ValueError as broken:
        raise InvalidCursor("вторая часть курсора не момент времени") from broken
    return stage_id, entered_at, deal_id


#: Состояние доски ОДНИМ оператором.
#:
#: ``visible`` объявлен ``not materialized`` намеренно: CTE, на который
#: ссылаются трижды, PostgreSQL по умолчанию материализует, и окно каждой
#: колонки сортировало бы снимок целиком вместо чтения ``deal_board_idx`` по
#: объявленному порядку. Скоуп при этом остаётся написанным ОДИН раз.
#:
#: Окно берётся ``cross join lateral`` по стадиям: ``limit`` внутри
#: латерального подзапроса — это «первые ``window + 1`` ЭТОЙ колонки», и
#: лишняя строка — весь механизм ``has_more``. Порядок агрегата
#: ``jsonb_agg(... order by ...)`` повторяет порядок окна: без повтора
#: ``jsonb_agg`` не обязан сохранять порядок подзапроса.
#:
#: Воронка в ``visible`` — скалярным подзапросом ``(select id from
#: pipeline)``, а не ``join pipeline``. Измерено на 5 500 строках: с
#: соединением планировщик брал ``deal_board_idx`` только ``Bitmap``'ом по
#: ``(tenant_id, stage_id)`` — ``pipeline_id`` из CTE в ``Index Cond`` не
#: попадал, второй столбец ключа выпадал, и окно досортировывалось ``top-N
#: heapsort`` по ~900 строк на стадию. InitPlan он кладёт в ``Index Cond``
#: целиком, и окно читается упорядоченно: 51 строка на стадию ради 41.
#:
#: Предикат курсора — сравнение кортежей ``(stage_entered_at, id) < (...)``:
#: лексикографически, ровно как составной ключ индекса. Курсор уже сузил
#: ``stages`` до одной колонки (см. ``board``), поэтому стадия в предикате не
#: повторяется.
#:
#: Суммы — ``sum(amount)`` по непустым, сгруппированные по валюте; сложения
#: разных валют нет ни в одном месте (P10-08). Дни — ``now()::date -
#: stage_entered_at::date``, по датам, а не по интервалу (см. ``DealCard``).
#: ``amount`` уходит в JSON текстом: ``to_jsonb(numeric)`` дал бы число, а
#: число из JSON приезжает в Python как ``float`` — ``Decimal`` из текста
#: точен.
_BOARD_SQL: Final[LiteralString] = f"""
with pipeline as (
  select p.id
    from app.pipeline as p
   where p.archived_at is null
   order by p.position, p.id
   limit 1
),
composition as (
  select count(s.id) filter (where s.archived_at is null) as alive,
         max(s.updated_at) as changed_at
    from app.stage as s
    join pipeline as p on p.id = s.pipeline_id
),
stages as (
  select s.id, s.name, s.position
    from app.stage as s
    join pipeline as p on p.id = s.pipeline_id
   where s.archived_at is null
     and (%(stage)s::uuid is null or s.id = %(stage)s::uuid)
),
visible as not materialized (
  select d.id, d.title, d.stage_id, d.amount, d.currency,
         d.stage_entered_at, d.origin_event_id,
         c.id as client_id, c.short_name as client_name
    from app.deal as d
    join public.client as c
      on c.tenant_id = d.tenant_id and c.id = d.client_id
   where d.pipeline_id = (select id from pipeline)
     and (%(responsible)s::uuid is null or c.responsible_user_id = %(responsible)s::uuid)
),
heads as (
  select s.id as stage_id,
         count(v.id) as deal_count,
         count(v.id) filter (where v.amount is null) as without_amount
    from stages as s
    left join visible as v on v.stage_id = s.id
   group by s.id
),
by_currency as (
  select v.stage_id, v.currency, sum(v.amount) as amount
    from visible as v
   where v.amount is not null
   group by v.stage_id, v.currency
),
windows as (
  select s.id as stage_id, w.*
    from stages as s
   cross join lateral (
     select v.id, v.title, v.amount::text as amount, v.currency,
            v.stage_entered_at, v.origin_event_id, v.client_id, v.client_name,
            (now()::date - v.stage_entered_at::date) as days_on_stage
       from visible as v
      where v.stage_id = s.id
        and (%(cursor_id)s::uuid is null
             or (v.stage_entered_at, v.id) < (%(cursor_at)s::timestamptz, %(cursor_id)s::uuid))
      order by {BOARD_ORDER}
      limit %(limit)s
   ) as w
)
select p.id,
       (select alive from composition),
       (select changed_at from composition),
       coalesce((
         select jsonb_agg(jsonb_build_object(
                  'stage', jsonb_build_object('id', s.id, 'name', s.name, 'position', s.position),
                  'deal_count', h.deal_count,
                  'without_amount', h.without_amount,
                  'totals', coalesce((
                    select jsonb_agg(jsonb_build_object('currency', b.currency,
                                                        'amount', b.amount::text)
                                     order by b.currency)
                      from by_currency as b
                     where b.stage_id = s.id), '[]'::jsonb),
                  'items', coalesce((
                    select jsonb_agg(jsonb_build_object(
                             'id', w.id,
                             'title', w.title,
                             'client', jsonb_build_object('id', w.client_id, 'name', w.client_name),
                             'stage', jsonb_build_object('id', s.id, 'name', s.name,
                                                         'position', s.position),
                             'amount', w.amount,
                             'currency', w.currency,
                             'days_on_stage', w.days_on_stage,
                             'stage_changed_at', w.stage_entered_at,
                             'origin_event_id', w.origin_event_id)
                             order by {BOARD_ORDER})
                      from windows as w
                     where w.stage_id = s.id), '[]'::jsonb))
                order by s.position, s.id)
           from stages as s
           join heads as h on h.stage_id = s.id), '[]'::jsonb)
  from pipeline as p
"""


async def board(
    uow: UnitOfWork,
    *,
    responsible: uuid.UUID | None = None,
    window: int = DEFAULT_WINDOW,
    cursor: str | None = None,
    stage: uuid.UUID | None = None,
) -> BoardView | None:
    """Доска глазами спрашивающего: колонки с шапкой и окном карточек.

    ``None`` — воронки у тенанта нет (состояние контура до ``corecrm pipeline
    init``); граница API отвечает на него тем же ``404``, что и на всё
    остальное.

    ``responsible`` — фасет «Ответственный» по видимой карточке. Фасет,
    сузивший выдачу до нуля, оставляет колонки на месте: пустые колонки —
    ответ, а не отсутствие данных (состояние 12 Экрана 34).

    ``stage`` сужает ответ до одной колонки; ``cursor`` несёт свою колонку сам
    и тоже сужает ответ до неё. Курсор, адресующий не ту колонку, что
    ``stage``, — :class:`InvalidCursor`: такая страница не продолжает ничего.
    """
    if window < 1:
        raise ValueError("окно не может быть меньше одной карточки")

    cursor_at: datetime | None = None
    cursor_id: uuid.UUID | None = None
    if cursor is not None:
        cursor_stage, cursor_at, cursor_id = _decode_cursor(cursor)
        if stage is not None and stage != cursor_stage:
            raise InvalidCursor("курсор адресует другую колонку")
        stage = cursor_stage

    result = await uow.execute(
        _BOARD_SQL,
        {
            "responsible": None if responsible is None else str(responsible),
            "stage": None if stage is None else str(stage),
            "cursor_at": None if cursor_at is None else cursor_at.isoformat(),
            "cursor_id": None if cursor_id is None else str(cursor_id),
            # Лишняя строка — весь механизм «есть ли ещё».
            "limit": window + 1,
        },
    )
    row = await result.fetchone()
    if row is None:
        return None

    pipeline_id = uuid.UUID(str(row[0]))
    version = composition_version(int(row[1]), row[2])
    columns = [_column(raw, window) for raw in row[3]]
    return BoardView(pipeline_id=pipeline_id, stages=columns, pipeline_version=version)


def _column(raw: dict[str, Any], window: int) -> BoardColumn:
    """Колонка из строки агрегата: окно режется по ``window``, лишняя строка даёт ``has_more``."""
    stage = StageRef.model_validate(raw["stage"])
    cards = [DealCard.model_validate(item) for item in raw["items"]]
    has_more = len(cards) > window
    items = cards[:window]
    return BoardColumn(
        stage=stage,
        deal_count=int(raw["deal_count"]),
        totals=[CurrencyTotal.model_validate(total) for total in raw["totals"]],
        without_amount=int(raw["without_amount"]),
        items=items,
        has_more=has_more,
        next_cursor=_encode_cursor(stage.id, items[-1]) if has_more and items else None,
    )


# ---------------------------------------------------------------------------
# Блок «Сделки» на карточке клиента (Экран 35)
# ---------------------------------------------------------------------------

#: Сделки ОДНОГО клиента со всем, что печатает строка блока, — одним оператором.
#:
#: ``asked`` — и скоуп, и различитель трёх ответов (см. раздел докстроки
#: модуля). Клиент читается под транзакцией спрашивающего: RESTRICTIVE-политика
#: ``visibility`` ревизии ``0005`` отсекает чужую карточку до того, как строка
#: попадёт хоть в одну из следующих двух CTE. Тенанта в ``where`` нет — его
#: ставит RLS.
#:
#: ``moves`` — записи ЛЕНТЫ о переносах, а не второй журнал переходов. Адрес
#: фрагмента-обоснования лежит в ``payload`` той же строки, которую человек
#: видит в ленте; ``actor_kind`` строки и есть ответ на «кто двигал».
#:
#: **Приведение к ``uuid`` спрятано в ``case``, а не написано рядом с условием
#: по имени команды** — дословный приём ``history_feed._ITEM_SOURCE``: порядок
#: вычисления ``and`` планировщик не гарантирует, и ключ ``deal_id`` с не-UUID
#: значением в ЧУЖОЙ команде уронил бы весь блок ошибкой приведения. ``case``
#: порядок вычисления гарантирует.
#:
#: ``depth = 1`` — ПОСЛЕДНИЙ перенос каждой сделки: обоснование и кнопка отката
#: относятся к нему, а не к любому из прежних. Порядок окна тот же, что у ленты
#: (``occurred_at desc, id desc``), чтобы «последний» на экране и «последний»
#: здесь означали одно и то же.
#:
#: ``can_revert_stage`` — три условия в одном выражении, и ``false`` (а не
#: ``null``) при отсутствующем переносе: ``null is not null`` даёт ``false``, а
#: ``false and …`` в трёхзначной логике остаётся ``false``.
#:
#: ``amount`` уходит в JSON ТЕКСТОМ — тот же довод, что у доски: число из JSON
#: приезжает в Python как ``float``, ``Decimal`` из текста точен. Пересчёта нет
#: и не из чего: единица хранения — рубли (ревизия ``0036``).
#:
#: Порядок блока — :data:`BOARD_ORDER`, третий потребитель одной константы
#: (доска, блок, выгрузка ``10-12``). Агрегат берётся по CTE ``cards``, где
#: ``id`` ровно один: внутри соединения со стадией и переносом
#: неквалифицированное ``id`` было бы неоднозначным, а квалифицировать его
#: значило бы написать порядок второй раз своими словами.
_CLIENT_DEALS_SQL: Final[LiteralString] = f"""
with asked as (
  select c.id
    from public.client as c
   where c.id = %(client_id)s::uuid and c.{ACTIVE_CLIENT}
),
moves as (
  select (case when e.tool = %(move)s then e.payload ->> 'deal_id' end)::uuid as deal_id,
         e.id as event_id,
         e.actor_kind,
         e.action_id,
         e.undone_by_action_id,
         (case when e.tool = %(move)s then e.payload ->> 'span_id' end)::uuid as span_id,
         row_number() over (
           partition by (case when e.tool = %(move)s then e.payload ->> 'deal_id' end)::uuid
           order by e.occurred_at desc, e.id desc) as depth
    from public.history_event as e
    join asked as a on a.id = e.client_id
   where e.tool = %(move)s
),
cards as (
  select d.id,
         d.stage_entered_at,
         jsonb_build_object(
           'id',                     d.id,
           'title',                  d.title,
           'stage',                  jsonb_build_object('id', s.id, 'name', s.name,
                                                        'position', s.position),
           'amount',                 d.amount::text,
           'currency',               d.currency,
           'days_on_stage',          (now()::date - d.stage_entered_at::date),
           'stage_changed_at',       d.stage_entered_at,
           'stage_changed_event_id', m.event_id,
           'origin_event_id',        d.origin_event_id,
           'agent_span_id',          case when m.actor_kind = 'agent' then m.span_id end,
           'can_revert_stage',       (m.action_id is not null
                                      and m.undone_by_action_id is null
                                      and %(may_revert)s::boolean)) as card
    from app.deal as d
    join asked as a on a.id = d.client_id
    join app.stage as s on s.tenant_id = d.tenant_id and s.id = d.stage_id
    left join moves as m on m.deal_id = d.id and m.depth = 1
)
select a.id,
       coalesce((select jsonb_agg(c.card order by {BOARD_ORDER}) from cards as c), '[]'::jsonb)
  from asked as a
"""


async def client_deals(
    uow: UnitOfWork, client_id: ClientId, *, asker: Actor
) -> list[ClientDeal] | None:
    """Сделки одного клиента для блока Экрана 35 — в порядке колонки доски.

    ``None`` — карточки нет ИЛИ карточка не видна; граница API отвечает на оба
    случая одним ``404``, потому что различить их и означало бы сообщить, что
    запись существует (D-18). Пустой список — карточка есть, сделок нет: блока
    на экране нет вовсе (D-72), и это другой факт.

    ``asker`` передаётся отдельно от ``uow``, хотя транзакция открыта его же
    актором: третье условие ``can_revert_stage`` — это ПРАВО, а права посчитаны
    до создания актора и живут в нём, а не в GUC транзакции. Спрашивать их
    вторым запросом к ``app.role_capability`` значило бы завести второй дом
    предиката, который в продукте ровно один
    (:func:`corecrm.domain.access.has_capability`).

    Провенанс фактов разрешается ЧУЖИМ читателем
    (:func:`~corecrm.app.queries.history_feed.span_provenance`) и одним батчем
    на все ссылки сразу — дословно как у списка «На сегодня»: правило «фрагмент
    разрешается только в истории своего клиента» обязано жить в одном месте,
    иначе два места разойдутся молча. Обращений к базе поэтому два, и второе
    делается только при наличии хотя бы одной ссылки: блок без агентских
    переносов стоит один запрос.
    """
    result = await uow.execute(
        _CLIENT_DEALS_SQL,
        {
            "client_id": str(client_id),
            "move": MOVE_COMMAND,
            "may_revert": has_capability(asker, REVERT_CAPABILITY),
        },
    )
    row = await result.fetchone()
    if row is None:
        return None

    raw = [dict(item) for item in row[1]]
    wanted = sorted({str(item["agent_span_id"]) for item in raw if item["agent_span_id"]})
    resolved = await span_provenance(uow, client_id, wanted) if wanted else {}
    return [_client_deal(item, resolved) for item in raw]


def _client_deal(raw: dict[str, Any], resolved: Mapping[str, Mapping[str, Any]]) -> ClientDeal:
    """Строка агрегата → строка блока; ссылка на факт превращается в факт.

    Фрагмент, который не разрешился (переиндексация, исчезнувший источник),
    оставляет факт БЕЗ цитаты, а не отменяет его: перенос агента без ссылки не
    существует по построению (``span_id`` стоит в
    :attr:`MoveDealStage.Meta.agent_required` — в ``required`` tool-схемы и под
    рубежом шины до транзакции), значит отсутствие цитаты — свойство нарезки, а
    не свойство хода. У переноса ЧЕЛОВЕКА ссылки может не быть вовсе, и сюда
    такой перенос не доходит: ``agent_span_id`` берётся только при
    ``m.actor_kind = 'agent'``, то есть ``null`` здесь означает «перенос не
    агентский», а не «агент не объяснил». Пустая цитата
    честнее выдуманной, и это то же правило, по которому живёт
    :class:`~corecrm.app.queries.history_feed.AgentFact`.
    """
    span_id = raw.pop("agent_span_id", None)
    fact: AgentFact | None = None
    if span_id is not None:
        found = resolved.get(str(span_id), {})
        when = found.get("when")
        fact = AgentFact(
            span_id=uuid.UUID(str(span_id)),
            # Подпись к цитате — сама строка сделки; см. комментарий у поля.
            claim="",
            quote=found.get("quote"),
            where=found.get("where"),
            when=None if when is None else datetime.fromisoformat(str(when)),
            chunker_version=found.get("chunker_version"),
            page=found.get("page"),
            ts_from=found.get("ts_from"),
        )
    return ClientDeal.model_validate({**raw, "agent_fact": fact})


# ---------------------------------------------------------------------------
# Выгрузка доски в файл (Экран 34, план 10-12)
# ---------------------------------------------------------------------------

#: Колонки файла. Ровно то, что печатает карточка доски, и ни одного поля
#: сверх: выгрузка отдаёт ТЕКУЩУЮ выдачу с текущими фасетами (P10-26), а не
#: расширенный срез «раз уж всё равно выгружаем».
DEAL_EXPORT_HEADER: Final[tuple[str, ...]] = (
    "Сделка",
    "Клиент",
    "Стадия",
    "Сумма",
    "Валюта",
    "Дней на стадии",
    "Дата перехода",
)

#: **Запрос выгрузки живёт ЗДЕСЬ, а не в ``app/exports.py``, и это решение.**
#: ``exports.py`` — дом ФОРМАТА строки (BOM, разделитель, экранирование
#: формул, потолок); скоуп видимости — дом этого модуля, где он уже написан и
#: где его сторожит узел «один ``public.client`` в КАЖДОМ запросе». Вторая
#: запись скоупа рядом с форматированием была бы вторым местом, где он может
#: разойтись, — и разошёлся бы он в пользу утечки.
#:
#: **Ни окна, ни курсора.** Выгрузка страницами — это не выгрузка; ``LIMIT``
#: здесь означал бы файл, молча обрезанный на сороковой строке.
#:
#: **Порядок — тот же ``BOARD_ORDER``, плюс позиция стадии впереди.** Доска
#: раскладывает колонки по ``s.position, s.id`` и карточки внутри колонки по
#: ``BOARD_ORDER``; файл — плоский, поэтому обе сортировки встают в один
#: ``order by``. Собственного порядка выгрузка не пишет: две сортировки одного
#: списка — это два ответа на один вопрос (открытый вопрос 9 контракта).
#: Колонки сортировки живут в CTE ``cards``, потому что снаружи ``id`` и
#: ``stage_entered_at`` были бы неоднозначны при трёх соединённых таблицах, а
#: ``BOARD_ORDER`` — ОДНА константа и переписывать её с префиксами нельзя.
_DEAL_EXPORT_SQL: Final[LiteralString] = f"""
with pipeline as (
  select p.id
    from app.pipeline as p
   where p.archived_at is null
   order by p.position, p.id
   limit 1
),
stages as (
  select s.id, s.name, s.position
    from app.stage as s
    join pipeline as p on p.id = s.pipeline_id
   where s.archived_at is null
     and (%(stage)s::uuid is null or s.id = %(stage)s::uuid)
),
cards as (
  select d.id, d.stage_entered_at, s.position as stage_position, s.id as stage_id,
         d.title, c.short_name as client_name, s.name as stage_name,
         d.amount, d.currency,
         (now()::date - d.stage_entered_at::date) as days_on_stage
    from app.deal as d
    join public.client as c
      on c.tenant_id = d.tenant_id and c.id = d.client_id
    join stages as s on s.id = d.stage_id
   where d.pipeline_id = (select id from pipeline)
     and (%(responsible)s::uuid is null or c.responsible_user_id = %(responsible)s::uuid)
)
select title, client_name, stage_name, amount, currency, days_on_stage, stage_entered_at
  from cards
 order by stage_position, stage_id, {BOARD_ORDER}
"""


def board_export(*, responsible: uuid.UUID | None, stage: uuid.UUID | None) -> Slice:
    """Срез доски к выгрузке: те же фасеты, что у :func:`board`, и ни одного сверх.

    Запрос НЕ исполняется здесь: :class:`~corecrm.app.exports.Slice` — это
    описание среза, а читает его серверным курсором тело ответа, ВНУТРИ своей
    транзакции (``api/clients.py::csv_download``). Иначе строки пришлось бы
    материализовать здесь целиком — то есть отменить поток.
    """
    return Slice(
        surface="deals",
        title="Воронка",
        header=DEAL_EXPORT_HEADER,
        sql=_DEAL_EXPORT_SQL,
        params={
            "responsible": None if responsible is None else str(responsible),
            "stage": None if stage is None else str(stage),
        },
    )
