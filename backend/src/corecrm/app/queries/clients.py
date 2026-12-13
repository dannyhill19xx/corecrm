"""Список клиентов: keyset-пагинация без единого счётчика «из N».

Два свойства, ради которых модуль выглядит именно так.

**`LIMIT n+1` вместо `COUNT(*)`.** «Есть ли ещё» определяется лишней строкой.
`COUNT(*)` дал бы «показано 12 из 40» — формулировку, запрещённую D-18 везде,
потому что она раскрывает объём невидимого: менеджер узнаёт, что в контуре
сорок клиентов, видя двенадцать. Заодно `COUNT(*)` на трёхлетней базе — это
полный проход по индексу на каждой странице.

**Курсор, а не смещение.** `OFFSET` на растущей таблице «сдвигает страницу»:
запись, вставленная между двумя запросами, вытесняет одну на границе, и человек
её никогда не увидит. Курсор описывает **позицию в порядке**, а не количество
пропущенного.

Порядок — `last_activity_at desc nulls last, id desc`. `nulls last` не
косметика: умолчание PostgreSQL для `desc` — `nulls first`, то есть клиенты, с
которыми ещё ничего не происходило, оказались бы в самом верху списка. Индексы
ревизии `0003` объявлены с той же оговоркой, иначе планировщик их не возьмёт.

Курсор непрозрачен для потребителя и **валидируется** на входе (`T-01-07-03`).
Подписи у него нет намеренно: содержимое курсора — не секрет (это метка времени
и идентификатор уже показанной строки), а границу видимости держит RLS, а не
курсор. Что обязательно — не принимать разобранный «как получится» курсор:
молча проигнорированный курсор возвращает первую страницу, то есть бесконечную
ленту, которая никогда не заканчивается.

**Почему в тексте запроса НЕТ повторного вызова ``app.can_see``.** План `01-09`
предписывал добавить предикат видимости прямо в SQL «чтобы план был индексным».
Замер на профиле в 20 000 клиентов это опроверг, и опроверг в обе стороны:

* план **и без** повтора индексный — ``Index Scan using client_tenant_activity_idx``,
  потому что ``LIMIT 31`` поверх объявленного порядка сортировки дешевле, чем
  сортировка выборки целиком;
* повтор **дорожает** запрос в 2.4–4.8 раза (0.63 → 3.02 мс), потому что
  ``app.can_see`` в фильтре оказывается ДВАЖДЫ: PostgreSQL добавляет предикат
  политики отдельно от пользовательского и не схлопывает их.

Причина, по которой «семиджойн по индексу» из исследования не наступает:
SQL-функция, читающая таблицы, **не встраивается** в запрос — ``inline_function``
отказывается инлайнить тело с подзапросами (``hasSubLinks``) и с ``FROM``. То
есть ``app.can_see`` остаётся вызовом-фильтром при любом способе её упоминания,
и единственный выигрыш даёт не повтор предиката, а порядок, по которому строки
приходят из индекса. Числа и полный план — в `01-09-SUMMARY.md`; свойство
закреплено тестом ``test_the_list_plan_stays_indexed_on_the_large_profile``.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.exports import Slice
from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import ClientId, UserId

__all__ = [
    "CLIENT_EXPORT_HEADER",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "ClientListItem",
    "ClientPage",
    "InvalidCursor",
    "clients_export",
    "list_clients",
]

#: Столько строк отдаётся, если размер страницы не задан. При 1440×900 в
#: видимой области помещается ≥10 строк (UI-SPEC § Density Acceptance), поэтому
#: страница заведомо длиннее экрана и «Показать ещё» не превращается в
#: постраничную листалку.
DEFAULT_LIMIT: Final = 30

#: Потолок размера страницы. Существует затем, чтобы `?limit=1000000` не стал
#: способом выгрузить контур одним запросом в обход курсора.
MAX_LIMIT: Final = 100

#: Разделитель внутри курсора. Ни в ISO-времени, ни в UUID не встречается,
#: поэтому разбор однозначен.
_CURSOR_SEPARATOR: Final = "|"


class InvalidCursor(ValueError):
    """Курсор не разбирается. Отдельный тип, чтобы граница API отвечала 400, а не 500."""


class ClientListItem(BaseModel):
    """Строка списка: ровно то, что видно в UI-SPEC § Экран 2.

    Счётчика контактных лиц здесь нет: анатомия строки из плана называет
    название, ИНН, ответственного и последнюю активность. Подсчёт связанных
    записей потребовал бы агрегата в списке — того самого, от которого этот
    модуль избавлен.
    """

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    legal_name: str
    short_name: str
    inn: str | None
    responsible_name: str
    last_activity_at: datetime | None


#: Страница списка объявлена ниже, а объяснение живёт здесь, а не в докстроке
#: класса, и это не стилистика: докстрока модели уезжает в `description` схемы
#: OpenAPI. Контракт-тест плана `01-09` (`test_no_total_counters`) сканирует
#: документ на слово «total», и пояснение, почему это слово запрещено,
#: покраснело бы вместе с настоящим нарушением. Ровно тот отказ, от которого
#: защищаются сканер вокабуляра и гейт дизайн-системы (Pitfall 5).
#:
#: Правило: у страницы ровно два поля — строки и курсор на следующую. Счётчик
#: любой формы раскрывает объём невидимого и запрещён D-18 на всех
#: поверхностях. Свойство проверяется тестом, а не соблюдается на память.
class ClientPage(BaseModel):
    """Страница списка: строки и курсор на продолжение."""

    model_config = ConfigDict(frozen=True)

    items: list[ClientListItem]
    next_cursor: str | None


def _encode_cursor(item: ClientListItem) -> str:
    """Позиция последней выданной строки в порядке сортировки."""
    when = "" if item.last_activity_at is None else item.last_activity_at.isoformat()
    raw = f"{when}{_CURSOR_SEPARATOR}{item.id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime | None, uuid.UUID]:
    """Разобрать курсор строго. Любое отклонение — :class:`InvalidCursor`.

    Строгость здесь важнее снисходительности: курсор приходит из адресной
    строки, и «почти разобрался» означает страницу, которая не продолжает
    предыдущую.
    """
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as broken:
        raise InvalidCursor("курсор не является корректной строкой") from broken

    when, separator, identifier = raw.partition(_CURSOR_SEPARATOR)
    if not separator:
        raise InvalidCursor("в курсоре нет разделителя позиции")

    try:
        client_id = uuid.UUID(identifier)
    except ValueError as broken:
        raise InvalidCursor("вторая часть курсора не идентификатор") from broken

    if not when:
        return None, client_id
    try:
        return datetime.fromisoformat(when), client_id
    except ValueError as broken:
        raise InvalidCursor("первая часть курсора не момент времени") from broken


#: Запрос страницы.
#:
#: Предикат keyset'а раздвоен по тому, есть ли у позиции курсора время.
#: Причина — `nulls last`: строки без активности идут ПОСЛЕ всех строк с
#: активностью, поэтому «дальше по порядку» для них означает другое сравнение.
#: Сравнение кортежей `(a, b) < (x, y)` в PostgreSQL лексикографическое, то есть
#: ровно то, что нужно для составного ключа сортировки.
#:
#: Результат собирается в один `jsonb`-массив: строки читаются по ИМЕНАМ
#: колонок (`to_jsonb(page)`), а не по индексам кортежа, и `pydantic` проверяет
#: их целиком.
#:
#: `archived_at is null` — убранные из работы карточки не показываются. Условие
#: стоит в запросе, а не в предикате RLS, потому что архив не является границей
#: доступа: журнал действий, before-образы и лента такой карточки читаются как
#: прежде, и план `01-14` обязан уметь показать её при откате архивации.
#:
#: `merged_into_id is null` — ПОГЛОЩЁННАЯ карточка не показывается, и это не
#: второй архив. Довод прикладной и измеримый: без предиката один клиент виден
#: в списке ДВАЖДЫ, то есть объединение не сделало ровно того, ради чего его
#: нажали. Адрес поглощённой при этом остаётся рабочим НАВСЕГДА (`P10-22`,
#: ревизия `0039`): из списка она уходит, из продукта — нет. Тот же предикат и
#: по тому же доводу стоит в очереди кандидатов-дублей
#: (`app/queries/duplicates.py`), заведённой раньше этого фильтра.
_LIST_SQL: Final[LiteralString] = """
with page as (
  select c.id,
         c.legal_name,
         c.short_name,
         c.inn,
         c.last_activity_at,
         u.display_name as responsible_name
    from public.client c
    join app.app_user u on u.tenant_id = c.tenant_id and u.id = c.responsible_user_id
   where c.archived_at is null
     and c.merged_into_id is null
     and (%(responsible)s::uuid is null or c.responsible_user_id = %(responsible)s::uuid)
     and (%(query)s::text is null
          or c.legal_name ilike %(pattern)s
          or c.short_name ilike %(pattern)s
          or c.inn like %(pattern)s)
     and (%(cursor_id)s::uuid is null
          or case
               when %(cursor_at)s::timestamptz is null
                 then c.last_activity_at is null and c.id < %(cursor_id)s::uuid
               else c.last_activity_at is null
                 or (c.last_activity_at, c.id)
                    < (%(cursor_at)s::timestamptz, %(cursor_id)s::uuid)
             end)
   order by c.last_activity_at desc nulls last, c.id desc
   limit %(limit)s
)
select coalesce(
         jsonb_agg(to_jsonb(page)
                   order by page.last_activity_at desc nulls last, page.id desc),
         '[]'::jsonb)
  from page
"""


async def list_clients(
    uow: UnitOfWork,
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_LIMIT,
    responsible_user_id: UserId | None = None,
    query: str | None = None,
) -> ClientPage:
    """Страница списка клиентов и курсор на следующую.

    ``next_cursor`` равен ``None`` ровно тогда, когда следующей страницы нет, и
    это известно из лишней строки, а не из подсчёта остатка.

    ``query`` ищет по юрлицу, короткому имени и ИНН — по тому же, что видно в
    строке списка. Пустая выдача поиска и выдача, опустошённая правами, обязаны
    быть неотличимы (D-18), поэтому здесь нет и не будет отдельного признака
    «нашлось, но не показано».
    """
    if limit < 1:
        raise ValueError("размер страницы не может быть меньше одной строки")
    page_size = min(limit, MAX_LIMIT)

    cursor_at: datetime | None = None
    cursor_id: uuid.UUID | None = None
    if cursor is not None:
        cursor_at, cursor_id = _decode_cursor(cursor)

    pattern = None if query is None or not query.strip() else f"%{query.strip()}%"

    result = await uow.execute(
        _LIST_SQL,
        {
            "responsible": None if responsible_user_id is None else str(responsible_user_id),
            "query": None if pattern is None else query,
            "pattern": pattern,
            "cursor_at": None if cursor_at is None else cursor_at.isoformat(),
            "cursor_id": None if cursor_id is None else str(cursor_id),
            # Лишняя строка — весь механизм «есть ли ещё».
            "limit": page_size + 1,
        },
    )
    row = await result.fetchone()
    rows = [] if row is None else list(row[0])

    items = [ClientListItem.model_validate(raw) for raw in rows[:page_size]]
    has_more = len(rows) > page_size
    return ClientPage(
        items=items,
        next_cursor=_encode_cursor(items[-1]) if has_more and items else None,
    )


def client_id_of(item: ClientListItem) -> ClientId:
    """Идентификатор строки в доменном типе.

    Существует затем, чтобы потребитель списка не приводил `uuid.UUID` к
    `ClientId` руками в каждом месте: `NewType` без единой точки приведения
    перестаёт что-либо гарантировать уже на третьем вызове.
    """
    return ClientId(item.id)


# ---------------------------------------------------------------------------
# Выгрузка списка клиентов в файл (Экран 2, план 10-12)
# ---------------------------------------------------------------------------

#: Колонки файла — ровно анатомия строки списка (§ Экран 2) плюс юрлицо,
#: которое в строке печатается вместе с коротким именем. Ни одного поля сверх:
#: выгружается ТЕКУЩАЯ выдача с текущими фасетами (P10-26).
CLIENT_EXPORT_HEADER: Final[tuple[str, ...]] = (
    "Клиент",
    "Юрлицо",
    "ИНН",
    "Ответственный",
    "Последняя активность",
)

#: Запрос выгрузки: тот же скоуп, те же фасеты и ТОТ ЖЕ порядок, что у
#: :data:`_LIST_SQL`, — но без окна и без курсора. Выгрузка страницами это не
#: выгрузка; ``LIMIT`` здесь означал бы файл, молча обрезанный на пятидесятой
#: строке.
#:
#: Тенанта в ``where`` нет — его ставит RLS. ``archived_at is null`` и
#: ``merged_into_id is null`` стоят ровно там же, где у списка: убранная из
#: работы и поглощённая карточки не показываются, и файл обязан СОВПАДАТЬ с
#: экраном, а не быть его расширенной версией (``P10-26``). Забытый здесь
#: второй предикат дал бы выгрузку, в которой один клиент считается дважды, —
#: и заметить это можно было бы только сверкой файла с экраном руками.
_CLIENT_EXPORT_SQL: Final[LiteralString] = """
select c.short_name,
       c.legal_name,
       c.inn,
       u.display_name,
       c.last_activity_at
  from public.client c
  join app.app_user u on u.tenant_id = c.tenant_id and u.id = c.responsible_user_id
 where c.archived_at is null
   and c.merged_into_id is null
   and (%(responsible)s::uuid is null or c.responsible_user_id = %(responsible)s::uuid)
   and (%(query)s::text is null
        or c.legal_name ilike %(pattern)s
        or c.short_name ilike %(pattern)s
        or c.inn like %(pattern)s)
 order by c.last_activity_at desc nulls last, c.id desc
"""


def clients_export(*, responsible: UserId | None, query: str | None) -> Slice:
    """Срез списка клиентов к выгрузке: те же фасеты, что у :func:`list_clients`.

    Запрос НЕ исполняется здесь: :class:`~corecrm.app.exports.Slice` — это
    описание среза, а читает его серверным курсором тело ответа, ВНУТРИ своей
    транзакции. Иначе строки пришлось бы материализовать целиком, то есть
    отменить поток.
    """
    pattern = None if query is None or not query.strip() else f"%{query.strip()}%"
    return Slice(
        surface="clients",
        title="Клиенты",
        header=CLIENT_EXPORT_HEADER,
        sql=_CLIENT_EXPORT_SQL,
        params={
            "responsible": None if responsible is None else str(responsible),
            "query": None if pattern is None else query,
            "pattern": pattern,
        },
    )
