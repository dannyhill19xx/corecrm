"""Наблюдаемость агента: кто он, чем думал и чем кончились его ходы.

Три проекции одной таблицы ``app.agent_run`` плюс идентичность актора-агента.
Все четыре обслуживают Экран 17 «Настройки → Агент» и строку ожидания
Экрана 16, и все четыре читаются под транзакцией СПРАШИВАЮЩЕГО ЧЕЛОВЕКА — не
агента и не служебного актора.

**Скоуп журнала и сводки — видимость спрашивающего, и даётся он JOIN'ом, а не
фильтром** (UI-SPEC P5-17, правило D-18). Агрегат, посчитанный по невидимым
записям, — оракул существования: менеджер, который видит трёх клиентов и строку
«Ходов 128», узнаёт объём контура, не получив права ни на одну запись. Поэтому
каждая проекция ходов соединяется с ``public.client``, а RESTRICTIVE-политика
``visibility`` ревизии ``0005`` отфильтровывает невидимого клиента ДО того, как
строка хода попадёт в результат. Второго предиката видимости в Python здесь нет
намеренно: он был бы вторым источником правды о видимости и разошёлся бы с
политикой на первой правке — тот же довод, что у ленты (``history_feed``).

Соединение ВНУТРЕННЕЕ, и это тоже решение: ход без клиента
(``client_id is null`` схемой разрешён) в журнал не попадает, потому что его
нечем показать человеку и не по чему скоупить. Сегодня таких ходов не бывает —
``Trigger`` требует клиента, — а завтра появившийся ход без карточки обязан
остаться невидимым, а не «видимым всем».

**Сводка считает ЗАКРЫТЫЕ ходы, и потому четыре числа на экране сходятся.**
«Ходов 128 · Предложений 34 · Нужен человек 2 · Без предложения 92» — это
34 + 2 + 92 = 128, и человек имеет право проверить это сложением. Открытый ход
исхода ещё не имеет; попади он в ``runs``, сумма перестала бы сходиться, и
расхождение читалось бы как дефект данных, а не как «ход ещё идёт». Идущий ход
при этом не теряется: про него спрашивают :func:`agent_pending`.

**Ни одного счётчика с запрещённым именем.** ``runs``/``proposed``/
``escalated``/``nothing_to_do`` считают ходы СПРАШИВАЮЩЕГО, а не «N из M»:
имена ``total``/``count``/``total_count``/``results_count`` запрещены везде
(``tests/boundary/test_openapi_contract.py``), потому что «показано 20 из 128»
раскрывает объём невидимого.

**«Идёт ход» — состояние, а не запись** (решение координатора K-5). Довод
целиком живёт у :func:`agent_pending`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.ports import UnitOfWork
from corecrm.domain.access import Role
from corecrm.domain.ids import ClientId

__all__ = [
    "JOURNAL_LIMIT",
    "PENDING_WINDOW",
    "SUMMARY_WINDOW",
    "AgentIdentity",
    "AgentJournal",
    "AgentPending",
    "AgentRunItem",
    "AgentRunSummary",
    "AgentVersions",
    "agent_identity",
    "agent_journal",
    "agent_pending",
    "agent_versions",
]

#: Сколько строк показывает «Последние ходы». Двадцать — это список, а не лента:
#: ни фильтров, ни поиска, ни курсора, ни виртуализации (UI-SPEC § Экран 17).
JOURNAL_LIMIT: Final = 20

#: Окно сводки. «За последние сутки» — заголовок секции, и интервал обязан
#: совпадать с ним дословно. Литерал живёт здесь один раз: два интервала в двух
#: запросах разъехались бы молча, и человек сверял бы сумму с другим окном.
SUMMARY_WINDOW: Final[LiteralString] = "24 hours"

#: Окно, за которым ход перестаёт считаться идущим. Ровно бюджет времени хода
#: (``budget.TIME_SECONDS`` — пять минут): строка ожидания в UI не может висеть
#: дольше бюджета (P5-07), и гарантирует это СЕРВЕР, а не таймер браузера.
#: Второй таймер в браузере разошёлся бы с серверным на первой правке бюджета.
PENDING_WINDOW: Final[LiteralString] = "5 minutes"


class AgentIdentity(BaseModel):
    """Кто ходит: имя, учётка, контур. Секция «Кто» Экрана 17."""

    model_config = ConfigDict(frozen=True)

    #: ``None`` — учётка агента в контуре не заведена. Это честное «агента нет»:
    #: без учётки ход невозможен вовсе (ей принадлежит ``actor_id`` строки
    #: хода), и выдуманное имя изобразило бы актора, которого не существует.
    display_name: str | None
    email: str | None

    #: TENANT-06 наблюдаем человеком, а не только в аудите.
    tenant_name: str


class AgentVersions(BaseModel):
    """Модель и движок последнего хода, знавшего их, вместе с моментом.

    Три значения — ОДНА величина, поэтому и приходят они парой с ``as_of``:
    «модель без момента» на экране «то, чем агент думает сейчас» читалась бы
    как текущее состояние процесса, которым она не является (см. докстроку
    ручки ``GET /api/agent/status``).
    """

    model_config = ConfigDict(frozen=True)

    model_file: str | None
    engine_version: str | None
    as_of: datetime | None


class AgentRunSummary(BaseModel):
    """Сводка за сутки — четыре числа, которые обязаны сходиться сложением.

    «Ходов 128 · Предложений 34 · Нужен человек 2 · Без предложения 92»: человек
    имеет право проверить 34 + 2 + 92 = 128 на экране, поэтому ``runs`` считает
    ЗАКРЫТЫЕ ходы. Идущий ход исхода ещё не имеет; попади он в ``runs``, сумма
    перестала бы сходиться, и расхождение читалось бы как дефект данных.
    """

    model_config = ConfigDict(frozen=True)

    runs: int
    proposed: int
    escalated: int
    nothing_to_do: int

    #: Левая граница окна, посчитанная ЧАСАМИ БАЗЫ. Клиент не пересчитывает её
    #: своими: моменты ходов приходят оттуда же, и два источника времени
    #: разошлись бы ровно на границе суток.
    since: datetime


class AgentRunItem(BaseModel):
    """Строка журнала: клиент, исход, момент, длительность и адрес записи."""

    model_config = ConfigDict(frozen=True)

    run_id: uuid.UUID
    client_id: uuid.UUID
    client_name: str

    #: Закрытый словарь: ``proposed`` · ``escalated`` · ``nothing_to_do``.
    #: Человеческие слова подставляет UI (P5-14), не эта проекция: перевод на
    #: бэкенде стал бы вторым словарём рядом с тем, который уже есть у экрана.
    outcome: str

    started_at: datetime

    #: Длительность считает СЕРВЕР: в ответе готовое число, а не пара дат. Иначе
    #: «1 мин 18 с» на экране считалось бы вычитанием в браузере — то есть
    #: часами клиента по меткам базы.
    duration_ms: int

    #: Адрес строки ленты, на которую ведёт клик (``?event=``). ``None`` у
    #: исхода ``nothing_to_do``: записи не существует по построению (P5-08), и
    #: это НЕ «не нашли». Различие названо здесь, чтобы его не приняли за
    #: дефект: клик по такой строке ведёт на карточку, а не на запись.
    event_id: uuid.UUID | None


class AgentJournal(BaseModel):
    """Секция «Последние ходы» целиком: сводка и двадцать строк."""

    model_config = ConfigDict(frozen=True)

    summary: AgentRunSummary
    items: list[AgentRunItem]


#: Скоуп журнала — ОДИН фрагмент на оба запроса.
#:
#: ``join public.client`` под транзакцией спрашивающего и есть скоуп: невидимого
#: клиента отфильтровывает RESTRICTIVE-политика ``visibility`` ревизии ``0005``
#: ДО того, как строка хода попадёт в результат (P5-17, D-18). Фрагмент общий,
#: потому что список и сводка обязаны говорить об ОДНОМ множестве ходов: две
#: копии условия разъехались бы, и человек увидел бы «Ходов 5» над четырьмя
#: строками.
#:
#: Соединение внутреннее: ход без клиента (``client_id`` схемой nullable) в
#: журнал не попадает — его нечем показать и не по чему скоупить.
#:
#: ``outcome is not null`` — сводка и список говорят о ЗАКРЫТЫХ ходах; довод у
#: :class:`AgentRunSummary`.
_SCOPE_FROM: Final[LiteralString] = """
  from app.agent_run r
  join public.client c on c.tenant_id = r.tenant_id and c.id = r.client_id
"""

#: Отбор ходов — тоже один на оба запроса, по тому же доводу.
_SCOPE_WHERE: Final[LiteralString] = " where r.outcome is not null"

#: Сводка за сутки. ``since`` возвращается тем же запросом, что и числа: граница
#: окна обязана быть посчитана теми же часами, что и сравнение.
_SUMMARY_SQL: Final[LiteralString] = f"""
select now() - interval '{SUMMARY_WINDOW}' as since,
       count(*)                                           as runs,
       count(*) filter (where r.outcome = 'proposed')      as proposed,
       count(*) filter (where r.outcome = 'escalated')     as escalated,
       count(*) filter (where r.outcome = 'nothing_to_do') as nothing_to_do
{_SCOPE_FROM}
{_SCOPE_WHERE}
   and r.started_at >= now() - interval '{SUMMARY_WINDOW}'
"""

#: Двадцать последних ходов — независимо от суток.
#:
#: Порядок ``started_at desc, id desc`` повторяет индекс
#: ``agent_run_tenant_started_ix`` (ревизия ``0014``): это единственный запрос
#: журнала, который обязан быть индексным на длинной истории агента.
#:
#: ``event_id`` берётся ``left join lateral`` по ``payload->>'run_id'`` — тем же
#: способом, каким связывает ход и ленту проекция ленты. Предикат
#: ``source_kind = 'agent_run'`` повторяет предикат частичного индекса
#: ``history_event_agent_run_ix``: без него связь была бы сканом ленты. Строка
#: ленты при этом закрыта политикой видимости — но клиент здесь уже видимый,
#: иначе строки хода в результате бы не было.
#: ``duration_ms`` считается через ``coalesce``, а не отбором по
#: ``finished_at is not null``: закрытый ход без метки завершения схемой
#: возможен (``outcome`` и ``finished_at`` не связаны), и отбор выбросил бы его
#: из СПИСКА, оставив в СВОДКЕ — то есть «Ходов 5» над четырьмя строками.
#: Ноль честнее исчезновения: он говорит «длительность неизвестна», а не
#: «хода не было».
_ITEMS_SQL: Final[LiteralString] = f"""
select r.id,
       c.id,
       c.legal_name,
       r.outcome,
       r.started_at,
       (extract(epoch from (coalesce(r.finished_at, r.started_at) - r.started_at))
        * 1000)::bigint as duration_ms,
       e.id as event_id
{_SCOPE_FROM}
  left join lateral (
    select h.id
      from public.history_event h
     where h.source_kind = 'agent_run'
       and h.payload ->> 'run_id' = r.id::text
     order by h.id
     limit 1
  ) e on true
{_SCOPE_WHERE}
 order by r.started_at desc, r.id desc
 limit {JOURNAL_LIMIT}
"""


class AgentPending(BaseModel):
    """Идущий ход по клиенту — то, из чего клиент рисует строку ожидания."""

    model_config = ConfigDict(frozen=True)

    #: Момент начала хода. «Обычно занимает одну–две минуты» — текст UI, а не
    #: расчёт по этой метке: ход ≈76 с, и обещать точность продукт не вправе.
    since: datetime

    #: Тема письма-триггера. ``None`` — темы у триггера нет (или триггер не
    #: письмо): UI берёт запасной заголовок (§ Copywriting), а не показывает
    #: пустые кавычки.
    subject: str | None


#: Идущий ход ЭТОГО клиента — и довод K-5 целиком.
#:
#: **Почему это запрос, а не строка ленты.** Человеку нужна заглушка на месте
#: будущего предложения: ход идёт ≈76 с, а молчащие полторы минуты и запись,
#: появившаяся из ниоткуда, читаются как магия — «магии нет» правило продукта.
#: Но строку «агент разбирает письмо» в APPEND-ONLY ленту писать нельзя: её
#: пришлось бы либо ПРАВИТЬ, когда ход кончится (лента этого не позволяет), либо
#: оставить ВТОРОЙ строкой об одном ходе (два утверждения об одном событии).
#: Поэтому состояние СПРАШИВАЕТСЯ, а лента не получает ни одной записи. Без
#: этого абзаца следующий читатель «упростит» решение до строки в ленте и
#: сломает append-only; узел ``test_the_feed_gets_no_row_about_a_started_turn``
#: краснеет ровно в этот день.
#:
#: ``outcome is null`` — ход не закрыт; ``started_at > now() - PENDING_WINDOW``
#: — и не просрочен. За пределом окна ход считается завершающимся: его подберёт
#: ``reconcile_stale_runs``, и человек увидит ИСХОД, а не вечную заглушку.
#:
#: Скоуп — тот же JOIN к ``public.client``: невидимый клиент не даёт строки, то
#: есть отвечается «хода нет». Различие «нет хода» и «нет клиента» наружу не
#: выходит (D-18), и достигается это отсутствием ВЕТВЛЕНИЯ, а не одинаковыми
#: текстами в двух ветвях.
#:
#: Тема берётся у письма-триггера ``left join``'ом. Соединение по
#: ``r.trigger_event_id = i.id`` опирается на объявленное равенство: у события
#: ``interaction.created`` ключ дедупа совпадает с идентификатором записи
#: (``Trigger.trigger_event_id``). Соединение ЛЕВОЕ именно поэтому: следующий
#: вид триггера этого равенства не даст, и тогда ход останется идущим с пустой
#: темой — заглушка с запасным заголовком, а не пропавшая строка ожидания.
_PENDING_SQL: Final[LiteralString] = f"""
select r.started_at, i.subject
  from app.agent_run r
  join public.client c on c.tenant_id = r.tenant_id and c.id = r.client_id
  left join public.interaction i
         on i.tenant_id = r.tenant_id and i.id = r.trigger_event_id
 where r.client_id = %s
   and r.outcome is null
   and r.started_at > now() - interval '{PENDING_WINDOW}'
 order by r.started_at desc, r.id desc
 limit 1
"""

#: Идентичность агента и имя контура одним запросом.
#:
#: Учётка ищется ПО РОЛИ, а не по адресу: адрес служебной учётки — данные сида,
#: а роль ``agent`` — четвёртый код ревизии ``0014``, то есть объявление
#: продукта. ``left join lateral`` — потому что контур без заведённого агента
#: существует (свежий тенант до онбординга), и он обязан отвечать «агента нет»,
#: а не пустой страницей настроек.
#:
#: Тенант в тексте не упоминается: его ставит RLS (``tenant_isolation`` на
#: ``app.tenant`` и на ``app.app_user``), поэтому строка ровно одна.
_IDENTITY_SQL: Final[LiteralString] = """
select t.display_name as tenant_name, a.display_name, a.email
  from app.tenant t
  left join lateral (
    select u.display_name, u.email
      from app.app_user u
      join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id
     where u.tenant_id = t.id and r.code = %s
     order by u.created_at, u.id
     limit 1
  ) a on true
 where t.deleted_at is null
"""

#: Последний закрытый ход, КОТОРЫЙ ЗНАЛ МОДЕЛЬ.
#:
#: ``model_file is not null`` в условии, а не «последний закрытый вообще»: ход,
#: эскалировавший до первого ответа модели, версий не знает, и выбор его дал бы
#: пустую модель с непустым моментом — то есть метку времени под значением,
#: которого нет. Три величины отвечаются как одна.
#:
#: ``coalesce(finished_at, started_at)`` — исход схемой не связан с меткой
#: завершения (``outcome`` без ``NOT NULL``, довод в ревизии ``0014``), и
#: порядок обязан быть определён даже у строки, закрытой без метки.
_VERSIONS_SQL: Final[LiteralString] = """
select model_file, engine_version, coalesce(finished_at, started_at) as as_of
  from app.agent_run
 where outcome is not null and model_file is not null
 order by coalesce(finished_at, started_at) desc, id desc
 limit 1
"""


async def agent_identity(uow: UnitOfWork) -> AgentIdentity:
    """Имя, учётка и контур агента — из тенанта спрашивающего (его ставит RLS)."""
    cursor = await uow.execute(_IDENTITY_SQL, (Role.AGENT.value,))
    row = await cursor.fetchone()
    if row is None:
        # Невозможное состояние: актор собран из ``app.app_user`` этого тенанта,
        # значит строка тенанта существует. Отказ громкий и named — тихий
        # ``None`` превратился бы в пустое имя контура на экране настроек.
        raise LookupError(
            "тенант спрашивающего не читается: RLS или GUC не выставлены, либо контур удалён"
        )

    tenant_name, display_name, email = row
    return AgentIdentity(
        display_name=None if display_name is None else str(display_name),
        email=None if email is None else str(email),
        tenant_name=str(tenant_name),
    )


async def agent_journal(uow: UnitOfWork) -> AgentJournal:
    """Сводка за сутки и двадцать последних ходов — в границах видимости.

    Скоуп даёт JOIN к ``public.client`` под транзакцией спрашивающего, а не
    фильтр в Python: политика видимости уже умеет ровно это, а второй предикат
    разошёлся бы с ней на первой правке. Пустой контур отвечает нулями и
    пустым списком — это ответ, а не ошибка.
    """
    cursor = await uow.execute(_SUMMARY_SQL)
    row = await cursor.fetchone()
    # Агрегат без ``group by`` возвращает строку всегда, даже на пустой выборке;
    # ветка существует ради типов, а не ради случая.
    since, runs, proposed, escalated, nothing_to_do = (
        row if row is not None else (datetime.now(UTC), 0, 0, 0, 0)
    )
    summary = AgentRunSummary(
        runs=int(runs),
        proposed=int(proposed),
        escalated=int(escalated),
        nothing_to_do=int(nothing_to_do),
        since=since,
    )

    cursor = await uow.execute(_ITEMS_SQL)
    items = [
        AgentRunItem(
            run_id=run_id,
            client_id=client_id,
            client_name=str(client_name),
            outcome=str(outcome),
            started_at=started_at,
            duration_ms=int(duration_ms),
            event_id=event_id,
        )
        for run_id, client_id, client_name, outcome, started_at, duration_ms, event_id in (
            await cursor.fetchall()
        )
    ]
    return AgentJournal(summary=summary, items=items)


async def agent_pending(uow: UnitOfWork, client_id: ClientId) -> AgentPending | None:
    """Идёт ли ход по этому клиенту прямо сейчас. ``None`` — не идёт.

    ``None`` отвечается на три разные ситуации: хода нет, клиент не виден,
    клиента не существует. Различать их наружу нельзя — по разнице ответов
    узнавалось бы существование карточки (D-18), — и достигается это
    отсутствием ветвления: невидимый клиент просто не даёт строки.
    """
    cursor = await uow.execute(_PENDING_SQL, (str(client_id),))
    row = await cursor.fetchone()
    if row is None:
        return None

    started_at, subject = row
    return AgentPending(since=started_at, subject=None if subject is None else str(subject))


async def agent_versions(uow: UnitOfWork) -> AgentVersions:
    """Модель, движок и момент последнего хода, знавшего их. Ходов нет — ``null``."""
    cursor = await uow.execute(_VERSIONS_SQL)
    row = await cursor.fetchone()
    if row is None:
        return AgentVersions(model_file=None, engine_version=None, as_of=None)

    model_file, engine_version, as_of = row
    return AgentVersions(
        model_file=None if model_file is None else str(model_file),
        engine_version=None if engine_version is None else str(engine_version),
        as_of=as_of,
    )
