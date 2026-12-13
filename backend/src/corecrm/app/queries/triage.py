"""Очередь разбора входящих: список, деталь, кандидаты pg_trgm, счётчик.

Read-поверхность CLIENT-11 (экран 12 UI-SPEC): неопознанное письмо не
пропадает — оно наблюдаемо в очереди, пока человек не решит. Обе вкладки
экрана листают ОДИН вид строки: ключ — ``mail_message_id``, потому что у
шума, отсечённого правилом при ingest, строки очереди нет вовсе, а команды
триажа ключуются письмом (решение блокера плана 03-09, вариант a).
``triage_item.id`` наружу не отдаётся: идентификатор внутренней таблицы,
на который нельзя ни сослаться командой, ни навести деталь, был бы вторым
ключом того же письма.

**Кандидаты «Похоже на» — только ранжирование, никогда решение.** pg_trgm
``word_similarity`` сортирует до пяти видимых спрашивающему клиентов; порог
показа — минимальный технический (``> 0``), порогом ПРИВЯЗКИ он не является
и стать не может: привязывает человек командой (locked decision «over-merge
дороже under-merge»). Числовой скор наружу не выходит — причина похожести
отдаётся словами закрытого словаря (A-12): «похожий адрес: …» / «похожий
домен: …» / «похожее имя: …».

**Видимость кандидатов — предикатом спрашивающего.** Итоговое соединение с
``public.client`` выполняется под RESTRICTIVE-политиками его сессии (тот же
механизм, что у списка клиентов: предикат в тексте запроса не повторяется —
второе место, где изоляция может разойтись с первым, не заводится). Кандидат
с невидимым клиентом был бы оракулом его существования — узел
``test_candidates_scoped_by_visibility``.

**Счётчик очереди — единственный агрегат экрана** (A-11) и он не «показано
N из M»: письма очереди предклиентские, модели видимости по клиентам они не
принадлежат по построению (A-16 — экран доступен всем ролям тенанта), а
второго числа для сравнения в ответе нет. Исключение названо в белом списке
``COUNT_ALLOWED`` (test_client_list) — по той же дисциплине, что
``history_scale`` и ``team``.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from email.utils import getaddresses
from typing import Any, Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.client_card import ACTIVE_CLIENT
from corecrm.app.queries.clients import InvalidCursor

__all__ = [
    "DEFAULT_LIMIT",
    "MAX_CANDIDATES",
    "MAX_LIMIT",
    "CandidateRow",
    "TriageCount",
    "TriageDetail",
    "TriageItemRow",
    "TriagePage",
    "triage_candidates",
    "triage_count",
    "triage_detail",
    "triage_page",
]

#: Размер страницы очереди по умолчанию. Тот же довод, что у списка клиентов:
#: страница заведомо длиннее экрана, «Показать ещё» не превращается в листалку.
DEFAULT_LIMIT: Final = 30

#: Потолок страницы — `?limit=1000000` не выгружает очередь одним запросом.
MAX_LIMIT: Final = 100

#: Кандидатов не больше пяти (UI-SPEC § Экран 12): подсказка, а не список.
MAX_CANDIDATES: Final = 5

#: Разделитель курсора — тот же, что у ленты: в ISO-времени и UUID не встречается.
_CURSOR_SEPARATOR: Final = "|"


class TriageItemRow(BaseModel):
    """Строка очереди (обе вкладки). Ключ — письмо, не строка ``triage_item``."""

    model_config = ConfigDict(frozen=True)

    mail_message_id: uuid.UUID

    #: Адрес — данные, идентифицирующие человека: не обрезается (UI-SPEC).
    from_addr: str

    #: Display-name из заголовка From. ``None`` — заголовок без имени; строка
    #: очереди тогда рисует монограмму из адреса.
    from_display: str | None

    subject_raw: str | None
    occurred_at: datetime
    classification: str

    #: «правило: {паттерн}» для вкладки «Шум» (закрытая форма из copy-контракта).
    #: ``None`` — не шум ИЛИ шум решением человека: причин у ручного решения нет.
    noise_reason: str | None


class TriagePage(BaseModel):
    """Страница очереди: строки и курсор продолжения. Счётчика «из N» нет (D-18)."""

    model_config = ConfigDict(frozen=True)

    items: list[TriageItemRow]

    #: Продолжение вниз. Пусто, когда очередь кончилась. Ключ присутствует
    #: всегда — nullable значение, а не необязательное поле (правило ленты).
    next_cursor: str | None


class TriageDetail(BaseModel):
    """Деталь письма: строка очереди плюс сырое тело целиком (CLIENT-03).

    ``body_text`` отдаётся ТЕКСТОМ и рисуется текстовым ``SourceViewer`` —
    HTML чужого письма не рендерится никогда (T-03-09-03, stored XSS).
    """

    model_config = ConfigDict(frozen=True)

    mail_message_id: uuid.UUID
    from_addr: str
    from_display: str | None
    subject_raw: str | None
    occurred_at: datetime
    classification: str
    noise_reason: str | None

    body_text: str

    #: Message-ID — технический идентификатор (моно в UI, решение A-10).
    message_id: str | None

    #: Сколько писем в группе треда: «письмо (и вся его цепочка)» — человек
    #: видит размер захвата ДО решения о привязке.
    group_size: int


class CandidateRow(BaseModel):
    """Кандидат «Похоже на»: имя, реквизит и причина словами — никаких чисел."""

    model_config = ConfigDict(frozen=True)

    client_id: uuid.UUID
    client_name: str
    tax_id: str | None

    #: Закрытый словарь причин (A-12): «похожий адрес: …» / «похожий домен: …»
    #: / «похожее имя: …». Числового скора нет ни здесь, ни в другом поле.
    reason: str


class TriageCount(BaseModel):
    """Счётчик навигации: только неопознанные (A-11), шум не считается."""

    model_config = ConfigDict(frozen=True)

    pending: int


# ---------------------------------------------------------------------------
# Курсор: та же форма, что у ленты — base64("iso|uuid"), строгий разбор
# ---------------------------------------------------------------------------


def _encode_cursor(occurred_at: datetime, mail_message_id: uuid.UUID) -> str:
    raw = f"{occurred_at.isoformat()}{_CURSOR_SEPARATOR}{mail_message_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Разобрать курсор строго: молча проигнорированный курсор — бесконечная очередь."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as broken:
        raise InvalidCursor("курсор не является корректной строкой") from broken
    when, separator, identifier = raw.partition(_CURSOR_SEPARATOR)
    if not separator:
        raise InvalidCursor("в курсоре нет разделителя позиции")
    try:
        cursor_id = uuid.UUID(identifier)
    except ValueError as broken:
        raise InvalidCursor("вторая часть курсора не идентификатор") from broken
    try:
        cursor_at = datetime.fromisoformat(when)
    except ValueError as broken:
        raise InvalidCursor("первая часть курсора не момент времени") from broken
    return cursor_at, cursor_id


# ---------------------------------------------------------------------------
# SQL. Фильтрации по тенанту нет намеренно — её делает RLS (правило карточки).
# ---------------------------------------------------------------------------

#: Момент письма: Date-заголовок → INTERNALDATE → момент записи. Первая пара
#: nullable, поэтому строка очереди датируется всегда.
_OCCURRED: Final[LiteralString] = "coalesce(m.date_hdr, m.internal_date, m.created_at)"

_ROW_COLUMNS: Final[LiteralString] = "m.id, m.from_addr, m.headers->>'from', m.subject_raw, "

_ROW_TAIL: Final[LiteralString] = ", m.classification, r.rule_kind, r.header_name, r.value"

_KEYSET: Final[LiteralString] = (
    " and (%(cursor_at)s::timestamptz is null"
    "      or ({occ}, m.id) < (%(cursor_at)s::timestamptz, %(cursor_id)s::uuid))"
)

_PENDING_SQL: Final[LiteralString] = (
    "select " + _ROW_COLUMNS + _OCCURRED + _ROW_TAIL + "  from app.triage_item as t"
    "  join app.mail_message as m on m.tenant_id = t.tenant_id and m.id = t.mail_message_id"
    "  left join app.noise_rule as r on r.tenant_id = m.tenant_id and r.id = m.noise_rule_id"
    " where t.status = 'open'"
    + _KEYSET.replace("{occ}", _OCCURRED)
    + " order by "
    + _OCCURRED
    + " desc, m.id desc"
    " limit %(limit)s"
)

_NOISE_SQL: Final[LiteralString] = (
    "select " + _ROW_COLUMNS + _OCCURRED + _ROW_TAIL + "  from app.mail_message as m"
    "  left join app.noise_rule as r on r.tenant_id = m.tenant_id and r.id = m.noise_rule_id"
    " where m.classification = 'noise'"
    + _KEYSET.replace("{occ}", _OCCURRED)
    + " order by "
    + _OCCURRED
    + " desc, m.id desc"
    " limit %(limit)s"
)

_DETAIL_SQL: Final[LiteralString] = (
    "select " + _ROW_COLUMNS + _OCCURRED + _ROW_TAIL + ", m.body_text, m.message_id,"
    "  (select count(g.id) from app.mail_message as g"
    "    where g.tenant_id = m.tenant_id and g.group_id = m.group_id)"
    "  from app.mail_message as m"
    "  left join app.noise_rule as r on r.tenant_id = m.tenant_id and r.id = m.noise_rule_id"
    " where m.id = %(mail_message_id)s"
)

#: Только неопознанные (A-11): агрегат по предклиентским письмам тенанта,
#: белый список COUNT_ALLOWED — см. докстроку модуля.
_COUNT_SQL: Final[LiteralString] = (
    "select count(t.id) from app.triage_item as t where t.status = 'open'"
)

_CANDIDATE_TARGET_SQL: Final[LiteralString] = (
    "select m.from_addr, m.headers->>'from' from app.mail_message as m where m.id = %s"
)

#: Три источника похожести одним запросом. Скор живёт ТОЛЬКО внутри запроса —
#: наружу выходят порядок и причина-источник максимума. Итоговое соединение с
#: ``public.client`` — предикат видимости спрашивающего (RLS) и предикат
#: «карточка в работе» (тот же ACTIVE_CLIENT, что у карточки и списка).
#:
#: Похожесть меряется по ``value`` (печать), а не по ``match_key`` — объявленная
#: граница точки ``identity.canonicalize`` (план ``12-13``, довод — у
#: ``queries/duplicates.py::_IDENTITIES``): ключ — равенство одного вида, а здесь
#: ищется не равенство, а похожие строки.
_CANDIDATES_SQL: Final[LiteralString] = (
    """
with source_rows as (
  select ct.client_id as client_id,
         word_similarity(i.value, %(addr)s) as score,
         'addr'::text as reason,
         i.value as matched
    from public.identity as i
    join public.contact as ct on ct.tenant_id = i.tenant_id and ct.id = i.contact_id
   where i.kind = 'email' and %(addr)s <> ''
  union all
  select ct.client_id,
         word_similarity(split_part(i.value, '@', 2), %(domain)s),
         'domain',
         split_part(i.value, '@', 2)
    from public.identity as i
    join public.contact as ct on ct.tenant_id = i.tenant_id and ct.id = i.contact_id
   where i.kind = 'email' and %(domain)s <> ''
  union all
  select c.id, word_similarity(c.legal_name, %(display)s), 'name', c.legal_name
    from public.client as c
   where %(display)s <> ''
  union all
  select c.id, word_similarity(c.short_name, %(display)s), 'name', c.short_name
    from public.client as c
   where %(display)s <> ''
  union all
  select ct.client_id, word_similarity(ct.full_name, %(display)s), 'name', ct.full_name
    from public.contact as ct
   where %(display)s <> ''
),
best as (
  select distinct on (client_id) client_id, score, reason, matched
    from source_rows
   where score > 0
   order by client_id, score desc
)
select b.client_id,
       coalesce(nullif(c.short_name, ''), c.legal_name) as client_name,
       c.inn,
       b.reason,
       b.matched
  from best as b
  join public.client as c on c.id = b.client_id and c."""
    + ACTIVE_CLIENT
    + """
 order by b.score desc, b.client_id
 limit %(limit)s
"""
)

#: Закрытый словарь причин (A-12). Ключи — источники похожести из запроса.
_REASON_WORDS: Final[dict[str, str]] = {
    "addr": "похожий адрес",
    "domain": "похожий домен",
    "name": "похожее имя",
}


def _display_of(raw_from: Any) -> str | None:
    """Display-name из сырого заголовка From — тем же stdlib, что parse.py.

    RFC 2047 уже снят на разборе (``policy.default``), здесь только отделение
    имени от адреса. Пустое имя — ``None``: «имени нет» и «имя пустое» — один
    факт для монограммы.
    """
    if raw_from is None:
        return None
    pairs = getaddresses([str(raw_from)])
    display = pairs[0][0].strip() if pairs else ""
    return display or None


def _noise_reason(rule_kind: Any, header_name: Any, value: Any) -> str | None:
    """«правило: {паттерн}» — только если решило правило; словами, не кодом."""
    if rule_kind is None:
        return None
    pattern = header_name if str(rule_kind) == "header" and header_name else value
    return f"правило: {pattern}"


def _row(raw: Any) -> TriageItemRow:
    return TriageItemRow(
        mail_message_id=uuid.UUID(str(raw[0])),
        from_addr=str(raw[1]),
        from_display=_display_of(raw[2]),
        subject_raw=None if raw[3] is None else str(raw[3]),
        occurred_at=raw[4],
        classification=str(raw[5]),
        noise_reason=_noise_reason(raw[6], raw[7], raw[8]),
    )


async def triage_page(
    uow: UnitOfWork,
    *,
    tab: str = "pending",
    cursor: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> TriagePage:
    """Страница вкладки очереди: «Неопознанные» — открытые строки, «Шум» — письма.

    Разные источники — одно намеренно: у rule-classified шума строки очереди
    нет (item заводится только неопознанному), а вкладка «Шум» обязана
    показывать ВЕСЬ шум, включая отсечённый правилами. «Есть ли ещё»
    определяется лишней строкой, как везде (LIMIT n+1, без счётчика).
    """
    if tab not in ("pending", "noise"):
        raise ValueError(f"неизвестная вкладка очереди: {tab!r}")
    page_size = min(max(limit, 1), MAX_LIMIT)

    cursor_at: datetime | None = None
    cursor_id: uuid.UUID | None = None
    if cursor is not None:
        cursor_at, cursor_id = _decode_cursor(cursor)

    result = await uow.execute(
        _PENDING_SQL if tab == "pending" else _NOISE_SQL,
        {
            "cursor_at": None if cursor_at is None else cursor_at.isoformat(),
            "cursor_id": None if cursor_id is None else str(cursor_id),
            "limit": page_size + 1,
        },
    )
    rows = await result.fetchall() or []

    has_more = len(rows) > page_size
    items = [_row(raw) for raw in rows[:page_size]]
    return TriagePage(
        items=items,
        next_cursor=(
            _encode_cursor(items[-1].occurred_at, items[-1].mail_message_id)
            if has_more and items
            else None
        ),
    )


async def triage_detail(uow: UnitOfWork, mail_message_id: uuid.UUID) -> TriageDetail | None:
    """Деталь письма или ``None`` — для несуществующего и чужого одинаково (D-18)."""
    result = await uow.execute(_DETAIL_SQL, {"mail_message_id": str(mail_message_id)})
    raw = await result.fetchone()
    if raw is None:
        return None
    return TriageDetail(
        mail_message_id=uuid.UUID(str(raw[0])),
        from_addr=str(raw[1]),
        from_display=_display_of(raw[2]),
        subject_raw=None if raw[3] is None else str(raw[3]),
        occurred_at=raw[4],
        classification=str(raw[5]),
        noise_reason=_noise_reason(raw[6], raw[7], raw[8]),
        body_text=str(raw[9]),
        message_id=None if raw[10] is None else str(raw[10]),
        group_size=int(raw[11]),
    )


async def triage_candidates(
    uow: UnitOfWork, mail_message_id: uuid.UUID
) -> list[CandidateRow] | None:
    """До пяти кандидатов «Похоже на», причина — источник максимума похожести.

    ``None`` — письма нет или не видно (та же неразличимость, что у детали).
    Пустой список — письмо есть, похожих не нашлось: у блока кандидатов это
    разные состояния экрана («Похожих клиентов не нашлось» против 404).
    """
    result = await uow.execute(_CANDIDATE_TARGET_SQL, (str(mail_message_id),))
    target = await result.fetchone()
    if target is None:
        return None
    address = str(target[0])
    domain = address.rsplit("@", 1)[1] if "@" in address else ""
    display = _display_of(target[1]) or ""

    result = await uow.execute(
        _CANDIDATES_SQL,
        {"addr": address, "domain": domain, "display": display, "limit": MAX_CANDIDATES},
    )
    rows = await result.fetchall() or []
    return [
        CandidateRow(
            client_id=uuid.UUID(str(raw[0])),
            client_name=str(raw[1]),
            tax_id=None if raw[2] is None else str(raw[2]),
            reason=f"{_REASON_WORDS[str(raw[3])]}: {raw[4]}",
        )
        for raw in rows
    ]


async def triage_count(uow: UnitOfWork) -> TriageCount:
    """Число неразобранных писем — счётчик пункта «Разбор» в навигации (A-11)."""
    result = await uow.execute(_COUNT_SQL)
    raw = await result.fetchone()
    return TriageCount(pending=0 if raw is None else int(raw[0]))
