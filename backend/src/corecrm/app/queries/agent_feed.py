"""Очередь «Что происходит»: действия агента по ВСЕМ видимым карточкам.

**Это НОВАЯ поверхность чтения, а не переделка ленты клиента.** Предметы разные:
``history_feed`` отвечает на «что было с ЭТОЙ карточкой», а эта проекция — на
«что агент сделал по всем карточкам, которые я вижу, и что из этого ещё не
разобрано». Переделка ленты фаз 1–3 сломала бы её контракт и её пройденные
приёмки ради поверхности, у которой другой предмет, другой скоуп и другой
порядок.

## Источник строк ОДИН, и он назван

``app.action_log`` — и только он. Довод: **единица ленты — ДЕЙСТВИЕ агента**
(локед-решение координатора), а откат адресует действие. Значит строка обязана
нести ровно то, что откатится; два источника об одном действии разошлись бы, и
разошлись бы молча — кнопка «Откатить» и строка под ней стали бы говорить о
разном.

Заголовок хода при этом собирается из ДРУГИХ таблиц, и это не второй источник
СТРОК, а источники ДРУГИХ величин:

======================================  ==================================
Что                                     Откуда
======================================  ==================================
строки действий                         ``app.action_log``
исход, версии, длительность хода         ``app.agent_run``
факты, вывод, форма эскалации            строка ``agent.propose`` в ленте
состояние разбора                        ``app.agent_feed_triage``
======================================  ==================================

## Объявленное отступление — ЗАМКНУТЫЙ СПИСОК ИМЁН, а не предикат

Несущее множество — действия с ``actor_kind = 'agent'``. Сверх него лента
показывает действия ЧЕЛОВЕКА НАД работой агента: откат, пометку разбора и смену
политики (:data:`HUMAN_OVER_AGENT`). Довод — SC3 требует, чтобы новая версия
политики была «немедленно видна», а AUDIT-04 — чтобы откат сам попадал в аудит;
спрятать их из единственной ленты, где человек разбирает работу агента, значило
бы показать действие и спрятать его отмену.

**Список, а не предикат «все действия человека»**, потому что список замкнут и
проверяется узлом в обе стороны, а предикат втянул бы в очередь обычную правку
карточки руками и превратил бы её в общий лог. Расширение списка без правки узла
невозможно.

Список — ОДИН, а разделение по ветвям запроса механическое: у ``action.revert*``
и ``agent.feed_triage`` субъект — клиент, у ``agent.policy_set`` субъекта-клиента
нет вовсе (``Subject("agent_policy", …)``, ревизия ``0017``). Поэтому вторая
ветвь ``union all`` — не второе множество, а тот же список под другим скоупом:
политика тенанта не принадлежит ни одной карточке, и скоуп ей даёт
тенант-политика ``app.action_log``, а не видимость клиента. Такая строка приходит
с ``client = null`` — ровно тот случай, который UI-контракт называет «действие
без клиента сегмента не имеет».

## Скоуп даёт ПОЛИТИКА, а не ``where`` в коде

``join public.client`` под транзакцией спрашивающего и есть скоуп: невидимую
карточку отсекает RESTRICTIVE-политика ``visibility`` ревизии ``0005`` ДО того,
как строка попадёт в результат (P5-17, D-18). Соединение ВНУТРЕННЕЕ, и это
доказано пробой срывом: замена на ``left join`` немедленно показывает менеджеру
действие по чужой карточке (узел
``test_an_action_over_an_invisible_card_does_not_reach_the_queue``).

Второго предиката видимости в Python здесь нет намеренно: он был бы вторым
источником правды о видимости и разошёлся бы с политикой на первой правке — тот
же довод, что у ``queries/agent_runs.py`` и у ленты.

## Что переключатель НЕ прячет, и почему

Очередь по умолчанию показывает неразобранное: очередь, которая не пустеет,
очередью не является (AUDIT-09). Переключателю НЕ подчиняются две вещи:

1. **полоса «ждут решения»** (``state = 'pending'``) — гейт не «разбирается», он
   блокирует (P6-11);
2. **строки объявленного отступления** — и это РЕШЕНИЕ, принятое здесь, потому
   что план его не назвал. Довод тот же, что у первого пункта: разбор — это
   решение ЧЕЛОВЕКА о работе АГЕНТА, а действие человека уже является решением;
   требовать разобрать разбор значило бы завести бесконечную регрессию. Плюс
   SC3 требует, чтобы смена политики была видна НЕМЕДЛЕННО, а спрятанная под
   переключателем строка немедленно видимой не является.

   **Цена названа вслух:** очередь пустеет по работе АГЕНТА (ход на каждое
   входящее письмо), а строки отступления накапливаются — редко, но
   неограниченно. Если это станет заметно, правильный ответ — привязать строку
   отката к ходу, действия которого она отменила, через ``action_log.undone_by``
   (связь журнальная, второго дома не заводит), а не заводить второй
   переключатель. Записано в ``deferred-items.md``.

## Порядок: ждущие первыми, СТАРЫЕ СВЕРХУ

Внутри полосы «ждут решения» порядок обратный обычному: ждущий дольше всех
важнее (P6-11). Поэтому ключ сортировки — ``band`` плюс ``key``, где ``key``
равен номеру действия у ждущих и ЕГО ОТРИЦАНИЮ у всех остальных. Одно
возрастающее сравнение на обе полосы: курсор тогда — обычное сравнение кортежей,
а не две ветки с разными знаками, которые разъедутся на первой правке.

## Ни одного счётчика с запрещённым именем

``total``/``count``/``total_count``/``results_count`` запрещены везде
(``tests/boundary/test_openapi_contract.py``): «показано 20 из 128» раскрывает
объём невидимого. «Есть ли ещё» определяется курсором, как в ленте и в списке
клиентов.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from typing import Any, Final, Literal, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.clients import InvalidCursor
from corecrm.app.queries.history_feed import AgentFact

__all__ = [
    "DEFAULT_LIMIT",
    "HUMAN_OVER_AGENT",
    "MAX_LIMIT",
    "PENDING_BAND",
    "AgentFeedCounts",
    "AgentFeedPage",
    "AgentFeedRow",
    "AgentFeedRun",
    "FeedClientRef",
    "agent_feed_counts",
    "agent_feed_page",
]

#: Размер страницы очереди по умолчанию — тот же, что у ленты клиента: строка
#: минимум 72px при динамической высоте, значит страница заведомо длиннее
#: экрана и «Показать ещё» не превращается в листалку.
DEFAULT_LIMIT: Final = 50

#: Потолок страницы: ``?limit=1000000`` не должен становиться способом выгрузить
#: весь бессрочный журнал одним запросом в обход курсора.
MAX_LIMIT: Final = 100

#: Полоса «ждут решения». Ноль, потому что она стоит ПЕРВОЙ и не подчиняется
#: переключателю: гейт не «разбирается», он блокирует (P6-11).
PENDING_BAND: Final = 0

#: Хронологическая полоса — всё остальное, новое сверху.
CHRONOLOGICAL_BAND: Final = 1

#: **Объявленное отступление: действия ЧЕЛОВЕКА НАД работой агента.**
#:
#: Список ЗАМКНУТ и перечислен ИМЕНАМИ. Предикат «все действия человека» втянул
#: бы в очередь обычную правку карточки руками — то есть превратил бы очередь
#: разбора в общий лог, у которого нет предмета. Расширение этого списка без
#: правки узла ``test_the_declared_departure_is_a_closed_list_of_names``
#: невозможно: узел сверяет множество ИМЁН, а не поведение на примерах.
#:
#: Почему именно эти четыре. ``action.revert*`` — AUDIT-04 требует, чтобы откат
#: сам попадал в аудит, и спрятать отмену действия из ленты, где показано само
#: действие, значило бы соврать умолчанием. ``agent.feed_triage`` — «кто уже
#: посмотрел» есть часть работы очереди, а не служебная бухгалтерия.
#: ``agent.policy_set`` — SC3 требует, чтобы новая версия политики была
#: немедленно видна, а вход в систему это лента.
HUMAN_OVER_AGENT: Final[tuple[str, ...]] = (
    "action.revert",
    "action.revert_run",
    "action.revert_chain",
    "agent.feed_triage",
    "agent.policy_set",
)

#: Разделитель внутри курсора. Ни в одном из двух чисел не встречается.
_CURSOR_SEPARATOR: Final = "|"


class FeedClientRef(BaseModel):
    """Карточка строки: адрес и короткое имя. Второго словаря имён нет."""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    name: str


class AgentFeedRow(BaseModel):
    """Строка очереди — ровно контракт ``06-UI-SPEC`` § Строка ленты.

    ``client`` пуст у действия, субъект которого не карточка: сегодня это смена
    политики тенанта. Интерфейс тогда не рисует сегмент — а не подставляет
    «неизвестный клиент», которого не существует.
    """

    model_config = ConfigDict(frozen=True)

    #: Адрес отката. Пуст не бывает — строки берутся ИЗ журнала, — но ключ
    #: объявлен nullable по контракту UI: «нет ⇒ кнопки отката нет вовсе».
    action_id: int | None

    #: Группировка в ход. ``None`` — действие человека: отдельная строка без
    #: заголовка хода.
    run_id: uuid.UUID | None

    #: Сколько действий ПОРОЖДЕНО этим. ``> 0`` — «Откатить» открывает диалог
    #: (P6-07). Приезжает СО СТРОКОЙ: обычный путь отдельного запроса не платит.
    caused_count: int

    #: ``pending`` — ход упёрся в порог «спрашивает» и ждёт решения человека;
    #: ``done`` — сделано; ``undone`` — откатано; ``rejected`` — попытка была,
    #: домен или политика отказали.
    state: Literal["pending", "done", "undone", "rejected"]

    #: ``irreversible`` здесь не появляется никогда: шина не даёт агенту вызвать
    #: необратимое, а у человека такой команды в реестре нет.
    reversibility: str | None

    client: FeedClientRef | None

    #: Есть — вместо кнопки метка «Откатано {дата}».
    undone_by_action_id: int | None
    undone_at: datetime | None

    #: Машинное имя команды. Человеческое подставляет закрытый словарь
    #: интерфейса (``FEED_TOOLS``): второго словаря подписей на сервере не
    #: заводится.
    command: str

    #: Атрибуция строки. ``actor_kind`` несущий: по нему интерфейс различает
    #: квадратную монограмму агента и круглую человека, а не по тому, есть ли
    #: у строки заголовок хода.
    actor_kind: str
    actor_name: str | None

    occurred_at: datetime


class AgentFeedRun(BaseModel):
    """Заголовок хода — ровно контракт ``06-UI-SPEC`` § Заголовок хода.

    **Собирается из ДВУХ источников, и это несущее свойство.** Исход, версии и
    длительность — ``app.agent_run``; обоснование (факты, вывод, причина
    остановки, форма эскалации) — строка ``agent.propose`` в бессрочной ленте,
    где оно и живёт с фазы 5. Копия обоснования в этой проекции была бы вторым
    домом того, у чего дом уже есть.

    ``facts`` приезжают БЕЗ цитат (``quote``/``where``/``when`` пусты), и это
    решение: цитата разрешается спаном под видимостью КАРТОЧКИ, а очередь идёт
    по всем карточкам сразу. Разрешать спаны здесь значило бы завести второй дом
    провенанса рядом с :func:`~corecrm.app.queries.history_feed.span_provenance`.
    Очередь показывает УТВЕРЖДЕНИЕ агента, а цитата — в одном клике, в ленте
    карточки, где она уже разрешается.
    """

    model_config = ConfigDict(frozen=True)

    run_id: uuid.UUID
    client: FeedClientRef | None

    #: Закрытый словарь базы: ``proposed`` · ``escalated`` · ``nothing_to_do``.
    #: ``nothing_to_do`` строк ленты не порождает (P5-08), поэтому заголовка без
    #: строк не бывает: ходы приезжают только те, чьи действия попали на
    #: страницу.
    outcome: str | None

    facts: list[AgentFact]
    inference: str | None
    blocker: str | None

    #: Спектр AGENT-13: ``question`` · ``review`` · ``task`` · ``alert``.
    #: Неизвестный вид интерфейс НЕ переводит наугад — строка получает общий
    #: заголовок «Нужен человек».
    escalation_kind: str | None

    #: Ревизия политики, по которой ход действовал. ``None`` — ход не сделал ни
    #: одной попытки (эскалировал до первой команды), и версии у него нет.
    policy_version: int | None

    triage_state: Literal["pending", "triaged"]

    #: Сколько действий у хода ВСЕГО, а не сколько попало на страницу: заголовок
    #: «{N действий}» описывает ход, а не окно прокрутки.
    actions_count: int

    model_file: str | None
    prompt_sha256: str | None
    engine_version: str | None
    duration_ms: int | None
    started_at: datetime | None


class AgentFeedPage(BaseModel):
    """Страница очереди: строки, заголовки ходов и курсор продолжения.

    Ни ``total``, ни ``count``: длина списка — это сам список, а «показано N из
    M» раскрывает объём невидимого (D-18).
    """

    model_config = ConfigDict(frozen=True)

    items: list[AgentFeedRow]

    #: Заголовки ходов, чьи строки есть на этой странице. Список, а не словарь:
    #: OpenAPI-словарь с ключами-UUID не типизируется, а порядок здесь не несёт
    #: смысла — интерфейс кладёт их в ``Map`` по ``run_id``.
    runs: list[AgentFeedRun]

    #: Продолжение вниз. Пусто, когда очередь кончилась. Ключ присутствует
    #: всегда — nullable значение, а не необязательное поле (правило ленты).
    next_cursor: str | None


class AgentFeedCounts(BaseModel):
    """Два числа ленты, и оба считаются под видимостью спрашивающего.

    **Числа ДВА, а ручка ОДНА.** Лента спрашивает её раз в десять секунд; две
    ручки означали бы вдвое больше обращений ради двух чисел, которые считаются
    из одного и того же множества и одним запросом.

    Ни ``total``, ни ``count``: это не «показано N из M». ``appeared`` считает
    появившееся ПОСЛЕ названного номера — то есть разницу с тем, что клиент уже
    держит; ``awaiting_decision`` считает блокировки, и второго числа для
    сравнения с ним в ответе нет. Оба ограничены видимостью спрашивающего:
    агрегат по невидимым записям — оракул существования (P6-26).
    """

    model_config = ConfigDict(frozen=True)

    #: Сколько действий появилось после названного номера. Без ``since`` — ноль:
    #: «нового относительно ничего» не бывает, и выдумывать здесь «всё» значило
    #: бы показать человеку кнопку «Появилось 128 действий» на первой загрузке.
    appeared: int

    #: Бейдж пункта навигации: ТОЛЬКО ждущие решения (P6-24). Неразобранное сюда
    #: не входит намеренно — это работа, а не блокировка, и её объём виден на
    #: самом экране. Вынесенное в навигацию, оно превратило бы бейдж в счётчик
    #: почты, который никогда не ноль.
    awaiting_decision: int


#: **Сколько действий ПОРОЖДЕНО этим.**
#:
#: **Форма связи объявлена НЕ здесь.** Владелец формы — селектор причинной
#: цепочки ``queries/revert_scope._CHAIN_SCOPE_SQL`` (план ``06-03``); там же
#: живёт её доказательство. Здесь она ПОВТОРЕНА текстом, и это записано вслух:
#: два разных объезда одного графа разошлись бы на первой правке, поэтому
#: совпадение держит узел
#: ``test_the_shape_of_the_causal_link_is_owned_by_the_chain_selector``, который
#: читает ОБА исходника и сверяет предикаты.
#:
#: Повторена, а не импортирована, по единственной причине: там это ``select id``
#: рекурсивного обхода, здесь — скалярный подзапрос строки. Общего текста у них
#: нет; общая у них ПАРА ``(action_log.run_id, agent_run.trigger_action_id)``, и
#: сверяется именно она.
#:
#: **Глубина ОДИН уровень, и этого достаточно для того, ради чего число
#: существует.** ``caused_count > 0`` открывает диалог (P6-07), а диалог считает
#: настоящую цепочку сам (``chain_scope``). Эквивалентность «число > 0» ⇔
#: «цепочка непуста» выполняется по построению графа: действие второго уровня
#: существует только у хода, вызванного действием ПЕРВОГО уровня.
#:
#: Условия ``undone_by is null`` и ``outcome = 'ok'`` — те же, что у финального
#: ``select`` цепочки, и по тому же доводу: число обязано совпадать с предметом
#: отката, иначе кнопка обещает больше, чем диалог покажет.
_CAUSED_COUNT: Final[LiteralString] = """
        (select count(*)
           from app.agent_run  as cr
           join app.action_log as ca
             on ca.tenant_id = cr.tenant_id and ca.run_id = cr.id
          where cr.trigger_action_id = a.id
            and ca.undone_by is null
            and ca.outcome = 'ok')::int as caused_count
"""

#: Состояние строки и полоса, в которой она стоит.
#:
#: **``pending`` отличается от ``rejected`` ПРИЧИНОЙ ОСТАНОВКИ ХОДА, и дом у неё
#: один.** Отказ политики «спрашивает» (``PolicyGated``) и отказ «не делает»
#: (``PolicyDenied``) оставляют в журнале ОДИНАКОВУЮ строку: ``outcome='failed'``
#: плюс номер отказавшей ревизии. Различает их ``app.agent_run.blocker``
#: (``gated`` против ``policy_denied``) — то же самое место, из которого форму
#: обращения к человеку берёт ``agent/escalation.py``. Второй способ различения
#: (например, разбор текста отказа) разошёлся бы с первым и разошёлся бы в
#: сторону «человека не спросили».
#:
#: Порядок ветвей: ``undone`` СТАРШЕ ``done``, потому что откатанное действие
#: тоже имеет ``outcome = 'ok'`` — обратный порядок показал бы откатанное как
#: сделанное.
_STATE: Final[LiteralString] = """
        case
          when a.undone_by is not null                       then 'undone'
          when a.outcome = 'ok'                              then 'done'
          when a.outcome = 'failed' and r.blocker = 'gated'   then 'pending'
          else 'rejected'
        end as state
"""

#: Колонки журнала — общие у обеих ветвей ``union all``.
_JOURNAL_COLUMNS: Final[LiteralString] = f"""
        a.id                                  as action_id,
        a.run_id,
        a.command,
        a.actor_kind,
        p.display_name                        as actor_name,
        a.reversibility,
        a.undone_by                           as undone_by_action_id,
        coalesce(u.finished_at, u.started_at) as undone_at,
        coalesce(a.finished_at, a.started_at) as occurred_at,
        {_CAUSED_COUNT},
"""

#: Соединения, общие у обеих ветвей: автор действия и действие, которым это
#: откатано. Оба ЛЕВЫЕ: у системного актора человека за строкой нет, а откат
#: случился не у всех.
_JOURNAL_JOINS: Final[LiteralString] = """
   left join app.app_user   as p on p.tenant_id = a.tenant_id and p.id = a.actor_id
   left join app.action_log as u on u.tenant_id = a.tenant_id and u.id = a.undone_by
"""

#: **Несущая ветвь: действия по КАРТОЧКЕ, и скоуп ей даёт ВНУТРЕННЕЕ соединение.**
#:
#: ``join public.client`` под транзакцией спрашивающего — это и есть скоуп
#: (P5-17, D-18). Замена на ``left join`` немедленно показывает менеджеру
#: действие по чужой карточке: узел
#: ``test_an_action_over_an_invisible_card_does_not_reach_the_queue`` краснеет.
#:
#: Соединение с ходом ЛЕВОЕ: у действия человека хода нет вовсе. Соединение с
#: разбором — тоже левое и по той же причине плюс второй: неразобранный ход
#: строки в ``app.agent_feed_triage`` не имеет по построению.
#:
#: ``AGENT_OUTPUT_COMMANDS`` вычитается из несущего множества, и это не фильтр
#: «мусора»: ``agent.propose`` — способ ЗАПИСАТЬ вывод хода (K-6), а не действие
#: по домену. Строка о нём дублировала бы заголовок собственного хода, в который
#: она же и разворачивается.
_CLIENT_BRANCH: Final[LiteralString] = f"""
  select {_JOURNAL_COLUMNS}
         {_STATE},
         c.id                as client_id,
         c.short_name        as client_name,
         g.run_id is not null as triaged
    from app.action_log as a
    join public.client  as c on c.tenant_id = a.tenant_id and c.id = a.subject_id
    left join app.agent_run         as r on r.tenant_id = a.tenant_id and r.id = a.run_id
    left join app.agent_feed_triage as g on g.tenant_id = a.tenant_id and g.run_id = a.run_id
    {_JOURNAL_JOINS}
   where a.subject_kind = 'client'
     and (
           (a.actor_kind = 'agent' and not (a.command = any(%(output)s)))
           or a.command = any(%(over_agent)s)
         )
"""

#: **Вторая ветвь: то же ОБЪЯВЛЕННОЕ ОТСТУПЛЕНИЕ, у которого нет карточки.**
#:
#: Сегодня это ровно ``agent.policy_set``: её субъект — ревизия политики
#: (``Subject("agent_policy", …)``, ревизия ``0017``), а политика принадлежит
#: ТЕНАНТУ, а не карточке. Скоуп ей даёт тенант-политика ``app.action_log``, и
#: другого скоупа у неё быть не может: спрятать смену политики от менеджера
#: значило бы спрятать правило, по которому агент работает с ЕГО карточками.
#:
#: Ветвь читает ТОТ ЖЕ список имён :data:`HUMAN_OVER_AGENT` — разделение идёт по
#: виду субъекта, механически. Второго списка не заводится: он и был бы тем
#: местом, где отступление перестало бы быть замкнутым.
#:
#: ``r`` в этой ветви отсутствует, поэтому ``_STATE`` не может дать ``pending``:
#: у действия человека хода нет, а «ждёт решения» — свойство хода агента.
_TENANT_WIDE_BRANCH: Final[LiteralString] = f"""
  select {_JOURNAL_COLUMNS}
         {_STATE},
         null::uuid  as client_id,
         null::text  as client_name,
         false       as triaged
    from app.action_log as a
    left join app.agent_run as r on r.tenant_id = a.tenant_id and r.id = a.run_id
    {_JOURNAL_JOINS}
   where a.subject_kind is distinct from 'client'
     and a.command = any(%(over_agent)s)
"""

#: Страница очереди.
#:
#: ``band``/``key`` считаются НАД объединением, а не в каждой ветви: правило
#: порядка одно, и две его копии разъехались бы ровно на той правке, ради
#: которой порядок и трогают.
#:
#: ``key`` — номер действия у ждущих и его ОТРИЦАНИЕ у всех прочих. Так обе
#: полосы сортируются одним возрастающим сравнением, а курсор становится
#: обычным сравнением кортежей ``(band, key) > (…, …)`` вместо двух веток с
#: разными знаками.
#:
#: Переключателю не подчиняются ждущие (гейт блокирует, а не разбирается) и
#: строки объявленного отступления (``run_id is null``): довод целиком — в
#: докстроке модуля.
#: **Состав очереди объявлен ОДИН раз, и обе ручки читают это объявление.**
#:
#: Страница и счётчики обязаны говорить об ОДНОМ множестве: две копии предиката
#: разъехались бы, и человек увидел бы бейдж «3» над двумя строками — ровно тот
#: класс расхождения, от которого ``queries/agent_runs`` защищается общим
#: фрагментом ``_SCOPE_FROM``.
_FEED_CTE: Final[LiteralString] = f"""
feed as (
{_CLIENT_BRANCH}
  union all
{_TENANT_WIDE_BRANCH}
)
"""

_PAGE_SQL: Final[LiteralString] = f"""
with {_FEED_CTE}, ordered as (
  select feed.*,
         case when state = 'pending' then {PENDING_BAND}
              else {CHRONOLOGICAL_BAND} end as band,
         case when state = 'pending' then action_id
              else -action_id end           as key
    from feed
)
select action_id, run_id, command, actor_kind, actor_name, reversibility,
       undone_by_action_id, undone_at, occurred_at, caused_count, state,
       client_id, client_name, band, key
  from ordered
 where (band = {PENDING_BAND} or run_id is null or %(with_triaged)s or not triaged)
   and (%(cursor_band)s::int is null
        or (band, key) > (%(cursor_band)s::int, %(cursor_key)s::bigint))
 order by band, key
 limit %(limit)s
"""

#: Два числа ленты — ОДНИМ запросом над ТЕМ ЖЕ объявлением состава очереди.
#:
#: Переключатель разбора здесь не участвует, и это решение: «появилось» — про
#: НОВОЕ, а новое разобранным не бывает; «ждут решения» — про блокировку, которая
#: переключателю не подчиняется вовсе (P6-11). Ручка, зависящая от состояния
#: переключателя, давала бы бейдж, меняющийся от того, что человек нажал на
#: другом экране.
#:
#: ``since`` — НОМЕР ДЕЙСТВИЯ, а не курсор страницы, и это тоже решение. Номер
#: уже едет в каждой строке (``action_id``), то есть у клиента он есть; курсор
#: страницы указывает на её НИЗ, а «что нового» спрашивают про ВЕРХ, и второй
#: адрес того же места был бы второй валютой.
_COUNTS_SQL: Final[LiteralString] = f"""
with {_FEED_CTE}
select count(*) filter (where state = 'pending')::int as awaiting_decision,
       count(*) filter (
         where %(since)s::bigint is not null and action_id > %(since)s::bigint
       )::int as appeared
  from feed
"""

#: Заголовки ходов, чьи строки попали на страницу.
#:
#: **Батч по странице, а не запрос на строку.** Тот же приём и тот же довод, что
#: у цитат ленты (``history_feed._with_quotes``): N+1 к бессрочному журналу — это
#: не «медленнее», это отказ в обслуживании на длинной истории агента.
#:
#: Соединение с лентой идёт через ``payload ->> 'run_id'`` и предикат
#: ``source_kind = 'agent_run'`` — тот же способ и тот же частичный индекс
#: (``history_event_agent_run_ix``), которыми ход связывает с лентой проекция
#: ``queries/agent_runs``. Через ``group_id`` связь не идёт: колонка занята
#: JWZ-тредом письма (CHAN-04).
#:
#: ``actions_count`` считает действия ХОДА целиком, а не попавшие на страницу:
#: заголовок «{N действий}» описывает ход, а не окно прокрутки.
#:
#: ``policy_version`` — ревизия, по которой ход ДЕЙСТВОВАЛ, и берётся она из
#: строк журнала этого хода. Своей колонки у хода нет и заводить её нельзя:
#: версия принадлежит ДЕЙСТВИЮ (ревизия ``0016``), потому что политика могла
#: смениться посреди хода. ``max`` — потому что заголовок один, а действий
#: несколько; расхождение внутри хода наблюдаемо строками.
_RUNS_SQL: Final[LiteralString] = """
select r.id,
       c.id   as client_id,
       c.short_name,
       r.outcome,
       r.model_file,
       r.prompt_sha256,
       r.engine_version,
       r.started_at,
       case when r.finished_at is null then null
            else round(extract(epoch from (r.finished_at - r.started_at)) * 1000)::bigint
       end as duration_ms,
       g.run_id is not null as triaged,
       (select count(*)
          from app.action_log as ra
         where ra.tenant_id = r.tenant_id and ra.run_id = r.id
           and ra.actor_kind = 'agent'
           and not (ra.command = any(%(output)s)))::int as actions_count,
       (select max(ra.policy_revision)
          from app.action_log as ra
         where ra.tenant_id = r.tenant_id and ra.run_id = r.id) as policy_version,
       e.payload as proposal
  from app.agent_run as r
  join public.client as c on c.tenant_id = r.tenant_id and c.id = r.client_id
  left join app.agent_feed_triage as g
         on g.tenant_id = r.tenant_id and g.run_id = r.id
  left join lateral (
    select h.payload
      from public.history_event h
     where h.source_kind = 'agent_run'
       and h.payload ->> 'run_id' = r.id::text
     order by h.id
     limit 1
  ) e on true
 where r.id = any(%(run_ids)s)
"""


#: Параметры состава очереди: канал вывода хода и объявленное отступление.
#:
#: Словарь, а не два аргумента в двух местах: состав множества объявлен ОДИН раз
#: (:data:`_FEED_CTE`), и его параметры обязаны приезжать оттуда же. Забытый
#: параметр у одной из двух ручек означал бы бейдж и страницу о разных
#: множествах, и отказ был бы не падением, а расхождением чисел.
_MEMBERSHIP: Final[dict[str, list[str]]] = {
    "output": sorted(AGENT_OUTPUT_COMMANDS),
    "over_agent": list(HUMAN_OVER_AGENT),
}


def _encode(band: int, key: int) -> str:
    """Курсор — пара «полоса, ключ», и обе половины несущие.

    Одной полосы мало: ключ ждущего и ключ обычной строки берутся из одного
    диапазона номеров, и курсор без полосы перескочил бы с конца первой полосы в
    середину второй. Base64 — чтобы курсор не выглядел адресом записи и не
    провоцировал перебор.
    """
    return base64.urlsafe_b64encode(f"{band}{_CURSOR_SEPARATOR}{key}".encode()).decode()


def _decode(cursor: str | None) -> tuple[int | None, int | None]:
    """Разобрать курсор. Битый — отказ, а не тихий возврат к началу.

    Тихий возврат к началу выглядел бы как бесконечная лента: клиент листал бы
    первую страницу вечно и не узнал бы об этом.
    """
    if cursor is None:
        return None, None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        band, _, key = raw.partition(_CURSOR_SEPARATOR)
        return int(band), int(key)
    except (binascii.Error, UnicodeDecodeError, ValueError) as broken:
        raise InvalidCursor(f"курсор очереди не разбирается: {cursor!r}") from broken


def _client_of(client_id: Any, name: Any) -> FeedClientRef | None:
    """Ссылка на карточку или ``None`` — у действия, субъект которого не карточка."""
    if client_id is None:
        return None
    return FeedClientRef(id=client_id, name=str(name))


def _facts_of(payload: Any) -> list[AgentFact]:
    """Факты обоснования из ``payload`` строки ``agent.propose``.

    Форма payload не «валидируется на всякий случай»: её пишет команда, чья
    модель уже ограничила состав. Здесь читаются ключи с умолчаниями — запись
    ленты бессрочна, и строка, написанная прошлой версией команды, обязана
    остаться читаемой, а не уронить страницу.

    Цитаты не разрешаются — довод у :class:`AgentFeedRun`.
    """
    if not isinstance(payload, dict):
        return []
    return [
        AgentFact(
            span_id=fact["span_id"],
            claim=str(fact.get("claim") or ""),
            quote=None,
            where=None,
            when=None,
            chunker_version=None,
            # Страница пуста здесь по той же причине, что цитата и «где»: очередь
            # «Что происходит» провенанс НЕ разрешает (довод у `AgentFeedRun`),
            # и подставить сюда число было бы неоткуда. Умолчания у поля нет
            # намеренно — иначе этот четвёртый дом факта промолчал бы, а
            # `page=None` уехало бы в браузер как «страницы не бывает».
            page=None,
            # Момент разговора — по тому же доводу и с тем же следствием:
            # очередь провенанс не разрешает, а `ts_from=None` в браузере
            # читается как «источник не звуковой». Пятый дом факта обязан был
            # покраснеть на появлении поля, и покраснел — умолчания у поля нет.
            ts_from=None,
        )
        for fact in payload.get("facts") or []
        if fact.get("span_id")
    ]


async def agent_feed_page(
    uow: UnitOfWork,
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_LIMIT,
    with_triaged: bool = False,
) -> AgentFeedPage:
    """Страница очереди «Что происходит» под видимостью спрашивающего.

    Пустая очередь — это ответ, а не ошибка: интерфейс рисует по нему «Всё
    разобрано» либо «Агент пока ничего не делал», и различает их сам по тому,
    показывались ли когда-нибудь разобранные.
    """
    band, key = _decode(cursor)
    page_size = max(1, min(limit, MAX_LIMIT))
    rows = await (
        await uow.execute(
            _PAGE_SQL,
            {
                **_MEMBERSHIP,
                "with_triaged": with_triaged,
                "cursor_band": band,
                "cursor_key": key,
                "limit": page_size,
            },
        )
    ).fetchall()

    items = [
        AgentFeedRow(
            action_id=int(row[0]),
            run_id=row[1],
            command=str(row[2]),
            actor_kind=str(row[3]),
            actor_name=None if row[4] is None else str(row[4]),
            reversibility=None if row[5] is None else str(row[5]),
            undone_by_action_id=None if row[6] is None else int(row[6]),
            undone_at=row[7],
            occurred_at=row[8],
            caused_count=int(row[9]),
            state=str(row[10]),  # type: ignore[arg-type]
            client=_client_of(row[11], row[12]),
        )
        for row in rows
    ]
    next_cursor = _encode(int(rows[-1][13]), int(rows[-1][14])) if len(rows) == page_size else None

    run_ids = [str(item.run_id) for item in items if item.run_id is not None]
    return AgentFeedPage(items=items, runs=await _runs_of(uow, run_ids), next_cursor=next_cursor)


async def _runs_of(uow: UnitOfWork, run_ids: list[str]) -> list[AgentFeedRun]:
    """Заголовки ходов страницы — ОДНИМ запросом на всю страницу.

    Пустой список ходов не стоит ни одного обращения к БД: страница из одних
    действий человека (полоса отката, смена политики) заголовков не имеет и
    платить за них не должна.
    """
    if not run_ids:
        return []
    rows = await (
        await uow.execute(_RUNS_SQL, {"run_ids": run_ids, "output": _MEMBERSHIP["output"]})
    ).fetchall()
    headers: list[AgentFeedRun] = []
    for row in rows:
        payload = row[12] if isinstance(row[12], dict) else {}
        headers.append(
            AgentFeedRun(
                run_id=row[0],
                client=_client_of(row[1], row[2]),
                outcome=None if row[3] is None else str(row[3]),
                model_file=None if row[4] is None else str(row[4]),
                prompt_sha256=None if row[5] is None else str(row[5]),
                engine_version=None if row[6] is None else str(row[6]),
                started_at=row[7],
                duration_ms=None if row[8] is None else int(row[8]),
                triage_state="triaged" if row[9] else "pending",
                actions_count=int(row[10]),
                policy_version=None if row[11] is None else int(row[11]),
                facts=_facts_of(payload),
                inference=payload.get("inference") or None,
                blocker=payload.get("blocker"),
                escalation_kind=payload.get("escalation_kind"),
            )
        )
    return headers


async def agent_feed_counts(uow: UnitOfWork, *, since: int | None = None) -> AgentFeedCounts:
    """Два числа ленты под видимостью спрашивающего. Пустой контур — два нуля.

    Оба считаются ОДНИМ запросом над тем же объявлением состава очереди
    (:data:`_FEED_CTE`), что и страница: две копии предиката разъехались бы, и
    человек увидел бы бейдж «3» над двумя строками.
    """
    cursor = await uow.execute(_COUNTS_SQL, {**_MEMBERSHIP, "since": since})
    row = await cursor.fetchone()
    # Агрегат без ``group by`` возвращает строку всегда, даже на пустой выборке;
    # ветка существует ради типов, а не ради случая.
    awaiting, appeared = row if row is not None else (0, 0)
    return AgentFeedCounts(appeared=int(appeared), awaiting_decision=int(awaiting))
