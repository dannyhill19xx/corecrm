"""OPS-06: состояние контура — пять разделов, посчитанных ОДИН раз и под сессией спрашивающего.

Единственный потребитель ответа — вкладка «Настройки → Здоровье» (``11-UI-SPEC``
§ Экран 41): очереди, каналы, движок, регулярные проходы, последние ошибки.
Определения очередей (:data:`WORK_SQL`, :data:`QUEUE_SOURCES`) читает ещё снимок
бэкапа — числа каждого контура в опись (план ``12.1-18``); дом у них один, здесь.
Ответ собирается ОДНИМ вызовом внутри одной транзакции, на ОДИН момент ``now``,
переданный явно (форма ``cli._import_sweep``): пять ручек на пять разделов дали
бы пять разных «сейчас», и строка «Данные на …» перестала бы быть правдой, а два
обращения к часам внутри одного ответа дали бы строки, верные на разные моменты.

**Фильтрации по тенанту в запросе нет — её делает RLS.** Политика
``tenant_isolation`` на каждой читаемой здесь таблице объявлена с ``using`` по
GUC тенанта транзакции, а роль приложения не владеет таблицами и не имеет
``BYPASSRLS``. Дублировать предикат означало бы завести второе место, где
изоляция может разойтись с первым, — и заодно сделать пробу срывом
бессмысленной: сегодня подмена источника числа на контурный роняет узел
сравнения двух сессий, а с предикатом в запросе он остался бы зелёным. Согласие
кода с этим абзацем стережёт узел, а не ревью:
``test_the_read_model_carries_no_tenant_predicate_of_its_own``.

ЧИСЛА ОЧЕРЕДЕЙ — ИЗ ДОМЕНА ТЕНАНТА, А НЕ У БРОКЕРА (P11-05)
---------------------------------------------------------

Самый простой источник числа очереди — ``CONSUMER.INFO`` брокера — КОНТУРНЫЙ:
durable-консюмер один на весь стрим (``indexer``, ``agent``, ``docparse``,
``stttranscribe``), и его ``num_pending`` растёт от работы ЛЮБОГО заказчика.
Показанный администратору A, он сообщает о работе заказчика B, и выглядит на
экране ровно так же, как тенантный. Поэтому ни одного обращения к брокеру в этом
модуле нет (узел-греп), а ``pending`` — это ДОМЕННЫЕ предметы тенанта, у которых
нет следа работы этой очереди:

* ``indexer`` — события ``interaction.created`` с клиентом, после которых store
  клиента не собирался (``app.index_state.built_at`` раньше события или его нет);
* ``agent`` — события ``interaction.created`` с клиентом и взаимодействием, у
  которых НЕТ строки ``app.agent_run``, возникшие после последнего хода,
  закрытого петлёй. Правило глубины здесь НЕ повторяется: событие, которое ход
  не обернёт по глубине, рождается ВНУТРИ хода и старше его конца, то есть
  стоит до отметки и в счёт не входит по построению отсечки;
* ``docparse`` — документы в ``parsing``; ``stttranscribe`` — звонки, ждущие
  расшифровки; ``tgsend`` — сообщения в очереди отправки; ``relay`` —
  неопубликованные строки outbox тенанта; ``importparse`` — предпросмотры в
  ``parsing``.

**Без этого определения самый громкий узел фазы зелен по случайности.** В
замеренном сценарии роадмапа ход НЕ СОЗДАВАЛСЯ вовсе (``ForeignKeyViolation``
либо «нет учётки с ролью agent»), а двенадцать перевыдач лежали у брокера:
счётчик «взятого в работу» дал бы ноль, состояние выродилось бы в «Ждёт
работы», и мёртвый агент снова выглядел бы живым. Где величины не существует
(у проходов-опросов, у компонента без следа), она приезжает ``null``, а не
нулём: «если величины не существует — она не существует, и это честнее нуля»
(``11-UI-SPEC``, открытый вопрос 3).

ПЯТЬ СОСТОЯНИЙ СЧИТАЕТ ЭТОТ МОДУЛЬ И ТОЛЬКО ОН (P11-04)
-----------------------------------------------------

Правило каждого состояния — абзацем у :func:`classify`. Пороги молчания берутся
у реестра (:attr:`~corecrm.app.health.Component.silent_after`) и на экран НЕ
едут: во фронтенде нет ни одного порога и ни одной арифметики над датами. Это
тот же закон, что у ``queries/channels.py``: повторить правило во втором месте
значило бы завести второй дом, и разошлись бы дома молча — запрос не падает от
того, что отдал не то слово, он отдаёт его уверенно и неправильно.

СТРОКА ДВИЖКА: ЧТО ЭТИМ НЕ СКАЗАНО
---------------------------------

``model`` — НАБЛЮДЕНИЕ, полученное ручкой вкладки до запроса (план ``11-25``) и
переданное сюда значением: слою ``app`` адаптер недоступен, а сеть — дело адаптера.
Ручка спрашивает ``GET /internal/health`` воркера (``engine_answers``) со сроком
ответа ``ENGINE_PROBE_SECONDS`` = 1.0 с, одной задачей пробы на процесс; воркер за
ним один раз спрашивает ``/health`` модели со своим сроком 0.5 с. ``unavailable``
значит любое из трёх: воркер не ответил в срок (или адрес не задан), воркер ответил
«не готов» (счётчик токенов не построен), воркер ответил, что модель не ответила (не
поднята или ещё грузится). Различать их экрану незачем: строка говорит, отвечает ли
модель СЕЙЧАС, а не почему нет. Это не то же, что ``GET /api/system/version``: та
ручка по решению владельца 14 объявляет НАСТРОЙКУ, и согласие двух ручек больше не
утверждается.

``done_24h`` и ``last_success_at`` движка приезжают ``null``, и это ОБЪЯВЛЕННОЕ ограничение
наблюдения: тенантный след ответа ASK — ``app.ask_turn``, а его политика
показывает строку ТОЛЬКО её автору (``user_id = app.actor_id``). Администратор
увидел бы свои ответы под видом ответов контура, то есть число одного человека
под подписью тенанта — звено 7 цепочки критерия 4. Закреплено узлом
``test_the_engine_row_declares_it_has_no_tenant_trace_and_does_not_count_its_own``.

ЦЕНА ЗАПРОСА — ЗАМЕР, А НЕ ОЦЕНКА (P11-12)
-----------------------------------------

Вкладка опрашивается раз в 30 с; запрос, идущий дольше четверти интервала
(7.5 с), — решение контракта, а не деталь. Замер — в :data:`MEASURED_COST`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal, LiteralString

from pydantic import BaseModel, ConfigDict

from corecrm.app.documents.report import STATE_PARSING as DOCUMENT_PARSING
from corecrm.app.failures import RETENTION
from corecrm.app.health import HEALTH_COMPONENTS, Component, HealthState, Marks, SuccessSource
from corecrm.app.imports import parse_run
from corecrm.app.mail.ingest import INTERACTION_CREATED
from corecrm.app.messenger import channels as channel_registry
from corecrm.app.messenger import outbound
from corecrm.app.messenger import stub as stub_home
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.channels import Declaration, channel_declarations, channel_stub
from corecrm.app.telephony import recording
from corecrm.logging import get_logger

__all__ = [
    "DONE_WINDOW",
    "ERRORS_WINDOW_DAYS",
    "MEASURED_COST",
    "QUEUE_SOURCES",
    "WORK_SQL",
    "ChannelHealthRow",
    "ComponentHealthRow",
    "ContourHealthView",
    "EngineHealthRow",
    "EngineModel",
    "ErrorGroup",
    "classify",
    "contour_health",
    "pending_of",
    "work_params",
]

log = get_logger("corecrm.contour.health")

#: Срок раздела ошибок, сутки. Неделя: самое длинное ОСМЫСЛЕННОЕ окно присмотра
#: за контуром — та же неделя, что у дайджеста (``DIGEST_PERIOD_DAYS`` = 7), и
#: выходные целиком помещаются в неё дважды. Число едет на экран полем ответа
#: («За последние 7 дней»), литерала во фронтенде нет (правило ``05-14``).
#:
#: Обязано быть СТРОГО меньше :data:`~corecrm.app.failures.RETENTION` (30 суток):
#: иначе подрезка окна на записи съедала бы группы на границе, и «впервые» у
#: группы было бы неверным. Проверяется при импорте и узлом
#: ``test_contour_journal.py::test_the_retention_is_longer_than_the_longest_screen_window``.
ERRORS_WINDOW_DAYS: Final = 7

if timedelta(days=ERRORS_WINDOW_DAYS) >= RETENTION:  # pragma: no cover - ловит правку
    raise RuntimeError(
        f"окно раздела ошибок {ERRORS_WINDOW_DAYS} сут. не короче хранения журнала "
        f"{RETENTION}: группы терялись бы на границе окна"
    )

#: Окно «сделано за сутки». Ровно сутки, потому что так названо поле контракта
#: (``done_24h``) и так печатает экран («14 ходов за сутки»). Совпадает с окном
#: сессии мессенджера только величиной — исключение названо в гейте
#: ``tests/unit/test_messenger_session.py``.
DONE_WINDOW: Final = timedelta(hours=24)

#: Цена :func:`contour_health` на профиле ``large``, секунды, три прогона подряд
#: (замер ``11-10``, 2026-11-04, прикладная роль, администратор ``demo``, база
#: кластера контура разработки). Сверка — с четвертью интервала опроса (7.5 с).
#:
#: Записан ХУДШИЙ из двух снятых вариантов. Сид outbox и журнал не наполняет,
#: и на нём как есть (200 клиентов, 30 839 взаимодействий, 240 реплик, 240
#: звонков) три прогона дали 0.038, 0.020, 0.038 с — то есть мерили бы пустые
#: таблицы. Поэтому второй вариант доложен до верха объёма: по событию
#: ``interaction.created`` на КАЖДОЕ взаимодействие (30 839, половина не
#: опубликована, ни у одного нет хода — счёт ожидающих агента и индексации идёт
#: по всем) и 74 000 строк журнала за 29 суток (верх ``11-09``: ~2 470 строк в
#: сутки на 12 зависших событий). Три прогона: 0.879, 0.851, 0.844 с — девятая
#: часть бюджета. Решение «опрашиваем раз в 30 с» остаётся в силе.
#:
#: С планом ``11-25`` запрос вкладки — это замер выше ПЛЮС проба движка, которую
#: ручка делает до него и не дольше ``ENGINE_PROBE_SECONDS`` = 1.0 с (срок ответа,
#: ``adapters/worker_client.py``). Итог — не больше ~1.9 с против 7.5 с.
MEASURED_COST: Final[tuple[float, ...]] = (0.879, 0.851, 0.844)

#: Состояние модели — те же ДВА значения, что у ``GET /api/system/version``, но
#: смысл другой: здесь наблюдение пробы (план ``11-25``), там объявленная настройка
#: (решение владельца 14). Согласие двух ручек больше не утверждается. Объявлено
#: здесь заново, потому что тип той ручки живёт в ``api/`` (слою ``app`` недоступен).
EngineModel = Literal["available", "unavailable"]


# --------------------------------------------------------------------- ответ --


class ComponentHealthRow(BaseModel):
    """Строка очереди или регулярного прохода. Необязательных ключей нет."""

    model_config = ConfigDict(frozen=True)

    #: Ключ реестра. Подпись и единица — у фронтенда (``HEALTH_COMPONENTS``,
    #: ``HEALTH_UNITS``), и ключа без подписи не бывает: гейт ``11-05``.
    key: str
    state: HealthState
    #: Ожидающая работа ЭТОГО тенанта по доменному предмету; ``null`` — величины
    #: не существует (опрос, компонент без следа, не подключено).
    pending: int | None
    #: Сделано для ЭТОГО тенанта за :data:`DONE_WINDOW`; ``0`` и ``null`` — разные
    #: утверждения: ноль — «работало, ничего не пришлось», null — «не наблюдается».
    done_24h: int | None
    #: Последний успех по адресу реестра; `null` — «успеха ещё не было»
    #: ТОЛЬКО при `success_traced`; у строки без следа `null` значит «не наблюдается» (D-11-32).
    #: У строки ``off`` ``null`` ВСЕГДА и значит «не наблюдается»: компонента в контуре
    #: нет, чтение опроса берёт только включённые строки конфига, и дату, которую знает
    #: отметка работы, ветка «не подключено» снимает. Даты у ``off`` экран не печатает
    #: (WR-G02 ревью закрытия разрыва, исключение P11-26).
    last_success_at: datetime | None
    #: Есть ли у записи реестра адрес успеха. ``False`` — следа нет
    #: (``success_source=None``): ``last_success_at = null`` значит «не наблюдается»,
    #: а не «успеха не было» (D-11-32). Значение выводится из реестра и нигде больше
    #: не объявляется.
    success_traced: bool
    #: Канал, к которому привязан проход (второй сегмент названия строки).
    channel: str | None


class ChannelHealthRow(BaseModel):
    """Строка раздела «Каналы». Пометки контура здесь НЕТ — она у вкладки канала."""

    model_config = ConfigDict(frozen=True)

    channel: str
    state: HealthState
    #: Причина заглушки — у ``off``-строки; отдаёт единственный дом приоритета.
    stub_reason: stub_home.ChannelStubReason | None
    #: Момент последнего УСПЕШНОГО ОПРОСА, а не последней записи (решение 5).
    last_success_at: datetime | None
    #: Записей канала за сутки. Ноль при свежем успехе — законное состояние.
    done_24h: int | None


class EngineHealthRow(BaseModel):
    """Строка движка. Ключа реестра у неё нет (P11-07) — только три поля."""

    model_config = ConfigDict(frozen=True)

    model: EngineModel
    done_24h: int | None
    last_success_at: datetime | None


class ErrorGroup(BaseModel):
    """Группа отказов (компонент, код) за окно раздела. Ключ — из реестра."""

    model_config = ConfigDict(frozen=True)

    component: str
    code: str
    #: Готовая русская строка с сервера — словарь причин во фронтенде был бы
    #: вторым источником правды о том, ЧТО отказало.
    reason: str
    #: Сколько строк журнала в группе — то же, что группирует, и ничего больше.
    repeats: int
    first_at: datetime
    last_at: datetime


class ContourHealthView(BaseModel):
    """Ответ вкладки целиком: момент, срок ошибок и пять разделов."""

    model_config = ConfigDict(frozen=True)

    as_of: datetime
    errors_window_days: int
    queues: list[ComponentHealthRow]
    passes: list[ComponentHealthRow]
    channels: list[ChannelHealthRow]
    engine: EngineHealthRow
    errors: list[ErrorGroup]


# ------------------------------------------------------------- классификация --


def classify(
    *,
    configured: bool,
    marks: Marks | None,
    last_success_at: datetime | None,
    expected_since: datetime | None,
    pending: int | None,
    oldest_pending_at: datetime | None,
    silent_after: timedelta,
    now: datetime,
) -> HealthState:
    """Слово состояния строки. Единственный дом правила — здесь.

    Ветки проверяются В ЭТОМ ПОРЯДКЕ, и порядок несущий: правило, стоящее ниже,
    применяется только к тому, что не забрали правила выше. ``horizon`` —
    ``now − порог`` записи реестра.

    1. **``off`` — компонента в этом контуре нет**: канал не подключён (или
       заглушен по праву либо по топологии), ящика нет, приёмник не настроен.
       Чисел у такой строки нет вовсе.
    2. **Компонент без тенантного следа — ``waiting``**, и только так. Работы
       никто не наблюдал, поэтому «Работает» строка печатать не вправе, а
       «Молчит» — не на чем основать (объявленное ограничение реестра).
    3. **``stuck`` — работа есть и НЕ проходит**: ожидающих больше нуля, самое
       старое из них ждёт дольше порога, и успеха за порог не случилось. Это
       дефект 1 роадмапа в одном слове. Возраст самого старого ожидающего — не
       украшение: без него первое же письмо после тихих выходных называло бы
       исправного агента стоящим в ту секунду, когда оно легло.
    4. **``working`` — успех свежее порога.**
    5. **``silent`` — работа есть либо ожидается, а успеха за порог нет.** У
       отметки ОПРОСА работа ожидается всегда, пока компонент подключён:
       молчит строка, у которой последний успех старше порога — или успеха не
       было, а подключена она раньше порога (ящик, сломанный с первого дня, не
       выглядит «ждущим»). У отметки РАБОТЫ работа ожидается, когда есть
       ожидающие, а ждут они меньше порога. Это ``CHAN-12`` в одном слове.
    6. **``waiting`` — всё остальное: работы нет, и свежего успеха нет.** Свежий
       контур выглядит именно так, и это не отказ; так же выглядит очередь,
       которой давно нечего было делать, — ей и правда нечего ждать.
    """
    if not configured:
        return "off"
    if marks is None:
        return "waiting"
    horizon = now - silent_after
    fresh = last_success_at is not None and last_success_at > horizon
    waiting_long = (
        pending is not None
        and pending > 0
        and oldest_pending_at is not None
        and oldest_pending_at <= horizon
    )
    if waiting_long and not fresh:
        return "stuck"
    if fresh:
        return "working"
    if marks == "poll":
        expected = expected_since is not None and expected_since <= horizon
        return "silent" if expected else "waiting"
    return "silent" if pending else "waiting"


# --------------------------------------------------------------------- чтение --

#: Адрес uuid в payload события — БЕЗ приведения, которое могло бы упасть на
#: испорченном событии: ``case`` в Postgres вычисляется по порядку, а голое
#: ``::uuid`` рядом с проверкой формы в ``where`` — нет. Испорченное событие
#: обязано не уронить вкладку, а не попасть в счёт.
_PAYLOAD_CLIENT: Final[LiteralString] = (
    "(case when o.payload->>'client_id'"
    " ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
    " then (o.payload->>'client_id')::uuid end)"
)
_PAYLOAD_INTERACTION: Final[LiteralString] = (
    "(case when o.payload->>'interaction_id'"
    " ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
    " then (o.payload->>'interaction_id')::uuid end)"
)

#: Чтение отметки РАБОТЫ: ``(последний успех, сделано за сутки, ожидающих,
#: самое старое ожидающее)``. По одному запросу на адрес реестра; ключ —
#: адрес, а не ключ компонента: правило «что считается успехом» живёт у записи.
#:
#: **Публично с плана ``12.1-18``, и у определений по-прежнему один дом.** Вкладка
#: читает их асинхронно через ``UnitOfWork`` (:func:`_read_work`), снимок бэкапа —
#: синхронным соединением владельца в своей транзакции ``REPEATABLE READ``, встав
#: в роль приложения и тенанта каждого контура (``cli._snapshot_queues``, критерий
#: 11 § Phase 12.1, ``D-11-44``). Второе определение «ожидающего» в ``cli`` было бы
#: вторым домом правила, и опись разошлась бы с вкладкой молча. Параметры —
#: :func:`work_params`, число ожидающих из строки — :func:`pending_of`.
WORK_SQL: Final[Mapping[str, LiteralString]] = {
    # Индексация: событие покрыто, если store его клиента собран ПОСЛЕ события.
    "app.index_state.built_at": (
        "with built as ("
        "  select s.scope_id, max(s.built_at) as built_at"
        "    from app.index_state as s group by s.scope_id"
        "), events as ("
        "  select o.created_at, b.built_at"
        "    from app.outbox as o"
        "    left join built as b on b.scope_id = " + _PAYLOAD_CLIENT + ""
        "   where o.subject = %(interaction_created)s"
        "     and o.payload->>'client_id' is not null"
        "     and o.created_at <= %(now)s"
        ")"
        " select (select max(s.built_at) from app.index_state as s"
        "          where s.built_at <= %(now)s),"
        "        count(*) filter (where e.built_at >= e.created_at"
        "                           and e.created_at > %(since)s),"
        "        count(*) filter (where e.built_at is null or e.built_at < e.created_at),"
        "        min(e.created_at) filter (where e.built_at is null"
        "                                     or e.built_at < e.created_at)"
        "   from events as e"
    ),
    # Ход агента: успех — ход, закрытый ПЕТЛЁЙ (`finished_by` — закрытый словарь
    # CHECK ревизии 0014: 'loop' | 'watchdog'). Ожидающие — события после него.
    "app.agent_run.finished_at": (
        "with last_run as ("
        "  select max(r.finished_at) as at from app.agent_run as r"
        "   where r.finished_by = 'loop' and r.finished_at <= %(now)s"
        ")"
        " select l.at,"
        "        (select count(*) from app.agent_run as r"
        "          where r.finished_by = 'loop'"
        "            and r.finished_at > %(since)s and r.finished_at <= %(now)s),"
        "        count(o.id),"
        "        min(o.created_at)"
        "   from last_run as l"
        "   left join app.outbox as o"
        "     on o.subject = %(interaction_created)s"
        "    and o.created_at <= %(now)s"
        "    and (l.at is null or o.created_at > l.at)"
        "    and " + _PAYLOAD_CLIENT + " is not null"
        "    and " + _PAYLOAD_INTERACTION + " is not null"
        "    and not exists (select 1 from app.agent_run as r"
        "                     where r.trigger_event_id = " + _PAYLOAD_INTERACTION + ")"
        "  group by l.at"
    ),
    # Разбор документа: успех — записанная страница; ожидающие — `parsing`.
    "app.document_page.created_at": (
        "select (select max(p.created_at) from app.document_page as p"
        "         where p.created_at <= %(now)s),"
        "       (select count(distinct p.document_id) from app.document_page as p"
        "         where p.created_at > %(since)s and p.created_at <= %(now)s),"
        "       count(d.id),"
        "       min(d.created_at)"
        "  from app.document as d"
        " where d.parse_state = %(document_parsing)s and d.created_at <= %(now)s"
    ),
    # Расшифровка: успех — легла строка расшифровки; ожидающие — звонки в
    # очереди и в работе (момент ожидания — момент звонка: колонки «встал в
    # очередь» у звонка нет, и порог `stttranscribe` — час — это покрывает).
    "app.call_transcript.made_at": (
        "select (select max(t.made_at) from app.call_transcript as t"
        "         where t.made_at <= %(now)s),"
        "       (select count(*) from app.call_transcript as t"
        "         where t.made_at > %(since)s and t.made_at <= %(now)s),"
        "       count(c.id),"
        "       min(c.created_at)"
        "  from app.call as c"
        " where c.transcript_state = any(%(call_waiting)s) and c.created_at <= %(now)s"
    ),
    # Отправка: успех — ушедшее сообщение канала прохода; ожидающие — очередь.
    "app.outbound_message.sent_at": (
        "select max(m.sent_at) filter (where m.state = %(sent)s and m.sent_at <= %(now)s),"
        "       count(*) filter (where m.state = %(sent)s"
        "                          and m.sent_at > %(since)s and m.sent_at <= %(now)s),"
        "       count(*) filter (where m.state = any(%(outbound_waiting)s)"
        "                          and m.created_at <= %(now)s),"
        "       min(m.created_at) filter (where m.state = any(%(outbound_waiting)s)"
        "                                   and m.created_at <= %(now)s)"
        "  from app.outbound_message as m"
        " where m.channel = %(channel)s"
    ),
    # Публикация: успех — опубликованная строка outbox тенанта; ожидающие —
    # неопубликованные.
    "app.outbox.published_at": (
        "select max(o.published_at) filter (where o.published_at <= %(now)s),"
        "       count(*) filter (where o.published_at > %(since)s"
        "                          and o.published_at <= %(now)s),"
        "       count(*) filter (where o.published_at is null and o.created_at <= %(now)s),"
        "       min(o.created_at) filter (where o.published_at is null"
        "                                   and o.created_at <= %(now)s)"
        "  from app.outbox as o"
    ),
    # Разбор загруженного файла: успех — предпросмотр, выведенный из `parsing`.
    "app.import_batch.updated_at": (
        "select max(b.updated_at) filter (where b.state = any(%(import_parsed)s)"
        "                                   and b.updated_at <= %(now)s),"
        "       count(*) filter (where b.state = any(%(import_parsed)s)"
        "                          and b.updated_at > %(since)s and b.updated_at <= %(now)s),"
        "       count(*) filter (where b.state = %(import_parsing)s"
        "                          and b.created_at <= %(now)s),"
        "       min(b.created_at) filter (where b.state = %(import_parsing)s"
        "                                   and b.created_at <= %(now)s)"
        "  from app.import_batch as b"
    ),
}

#: Чтение отметки ОПРОСА — сырые агрегаты по строкам конфига, а свёртку делает
#: питон по полю реестра: ``(максимум, минимум, у каждой ли строки был успех,
#: самый ранний «молчит с», первое подключение, строк, записей за сутки)``.
#: Свёртка в SQL была бы вторым домом правила «канал — минимум, проход —
#: максимум», которое реестр держит полем записи.
_POLL_SQL: Final[Mapping[str, LiteralString]] = {
    "app.mailbox.last_success_at": (
        "select max(m.last_success_at), min(m.last_success_at),"
        "       coalesce(bool_and(m.last_success_at is not null), false),"
        "       min(coalesce(m.last_success_at, m.created_at)),"
        "       min(m.created_at), count(*),"
        "       (select count(*) from app.mail_message as g"
        "         where g.created_at > %(since)s and g.created_at <= %(now)s)"
        "  from app.mailbox as m"
        " where m.enabled"
    ),
    "app.messenger_channel.last_success_at": (
        "select max(c.last_success_at), min(c.last_success_at),"
        "       coalesce(bool_and(c.last_success_at is not null), false),"
        "       min(coalesce(c.last_success_at, c.created_at)),"
        "       min(c.created_at), count(*),"
        "       (select count(*) from app.messenger_message as g"
        "         where g.channel = %(channel)s"
        "           and g.created_at > %(since)s and g.created_at <= %(now)s)"
        "  from app.messenger_channel as c"
        " where c.channel = %(channel)s and c.enabled"
    ),
    # Строка конфига телефонии одна на тенант; «подключено с» — её последняя
    # правка (колонки момента заведения у неё нет).
    "app.telephony_config.last_success_at": (
        "select max(t.last_success_at), min(t.last_success_at),"
        "       coalesce(bool_and(t.last_success_at is not null), false),"
        "       min(coalesce(t.last_success_at, t.updated_at)),"
        "       min(t.updated_at), count(*),"
        "       (select count(*) from app.call as g"
        "         where g.created_at > %(since)s and g.created_at <= %(now)s)"
        "  from app.telephony_config as t"
    ),
}

#: Группы отказов за окно — по (компонент, код). Причина — самой свежей строки
#: группы: коды и причины пишет один перечень, и у одного кода она одна.
_ERRORS_SQL: Final[LiteralString] = (
    "select e.component, e.code,"
    "       (array_agg(e.reason order by e.occurred_at desc, e.id desc))[1],"
    "       count(*), min(e.occurred_at), max(e.occurred_at)"
    "  from app.contour_error as e"
    " where e.occurred_at > %(errors_since)s and e.occurred_at <= %(now)s"
    " group by e.component, e.code"
    " order by max(e.occurred_at) desc, e.component, e.code"
)


def _agreed() -> None:
    """Каждый адрес реестра читается запросом СВОЕГО рода, и сирот нет.

    Падение при импорте, а не красный узел потом: адрес без чтения отдал бы
    строку без чисел молча, а чтение без адреса — мёртвый код, который однажды
    «починят» под другой компонент.
    """
    named = {
        (c.success_source.marks, c.success_source.address)
        for c in HEALTH_COMPONENTS
        if c.success_source is not None
    }
    read = {("work", address) for address in WORK_SQL} | {
        ("poll", address) for address in _POLL_SQL
    }
    if named != read:
        raise RuntimeError(
            f"адреса успеха реестра и чтения разошлись: без чтения {sorted(named - read)}, "
            f"без адреса {sorted(read - named)}"
        )
    folded = sorted(
        c.key
        for c in HEALTH_COMPONENTS
        if c.success_source is not None
        and c.success_source.marks == "work"
        and c.success_source.rollup != "max"
    )
    if folded:
        raise RuntimeError(f"отметка работы сводится только максимумом: {folded}")


_agreed()


def _queue_sources() -> tuple[tuple[str, str], ...]:
    """Строки раздела «Очереди» в порядке реестра: ``(ключ компонента, адрес работы)``.

    Очередь без адреса отметки работы бэкап счесть не смог бы — и опись промолчала бы о
    ней, выглядя полной. Поэтому падение при импорте, а не пропуск: раздел «Очереди»
    считается ТОЛЬКО отметкой работы.
    """
    sources: list[tuple[str, str]] = []
    for component in HEALTH_COMPONENTS:
        if component.section != "queue":
            continue
        source = component.success_source
        if source is None or source.marks != "work":
            raise RuntimeError(
                f"очередь {component.key} без адреса отметки работы: её ожидающих не счесть"
            )
        sources.append((component.key, source.address))
    return tuple(sources)


#: Раздел «Очереди» вкладки — ``(ключ компонента, адрес работы)`` в порядке реестра.
#: Его же числа пишет опись снимка (``corecrm-backup/2``, план ``12.1-18``): что
#: ждало работы в каждом контуре на момент снимка (``D-11-28`` — числом).
QUEUE_SOURCES: Final[tuple[tuple[str, str], ...]] = _queue_sources()


@dataclass(frozen=True, slots=True)
class _WorkTrace:
    last_success_at: datetime | None
    done_24h: int
    pending: int
    oldest_pending_at: datetime | None


@dataclass(frozen=True, slots=True)
class _PollTrace:
    latest: datetime | None
    earliest: datetime | None
    every_row_succeeded: bool
    oldest_reference: datetime | None
    first_configured_at: datetime | None
    rows: int
    done_24h: int


def work_params(*, now: datetime, channel: str | None = None) -> dict[str, Any]:
    """Параметры чтения :data:`WORK_SQL` (и :data:`_POLL_SQL`): ОДИН момент и словари состояний.

    Словари состояний — из их домов, а не копией: снимок бэкапа зовёт ту же функцию.
    ``channel`` нужен только адресу, читающему один канал (``app.outbound_message``).
    """
    return {
        "now": now,
        "since": now - DONE_WINDOW,
        "channel": channel,
        "interaction_created": INTERACTION_CREATED,
        "document_parsing": DOCUMENT_PARSING,
        "call_waiting": [recording.STATE_AFTER_ATTACH, recording.STATE_WHILE_TRANSCRIBING],
        "sent": outbound.STATE_SENT,
        "outbound_waiting": [outbound.STATE_QUEUED, outbound.STATE_SENDING],
        "import_parsing": parse_run.PARSING,
        "import_parsed": [parse_run.READY, parse_run.FAILED],
    }


def _work_trace(row: Sequence[Any] | None) -> _WorkTrace:
    """Строка :data:`WORK_SQL` — след работы. Нет строки — ничего не сделано и не ждёт."""
    last, done, pending, oldest = row if row is not None else (None, 0, 0, None)
    return _WorkTrace(
        last_success_at=last,
        done_24h=int(done or 0),
        pending=int(pending or 0),
        oldest_pending_at=oldest,
    )


def pending_of(row: Sequence[Any] | None) -> int:
    """Число ожидающих из строки :data:`WORK_SQL` — тем же разбором, что у вкладки."""
    return _work_trace(row).pending


async def _read_work(
    uow: UnitOfWork, address: str, *, now: datetime, channel: str | None
) -> _WorkTrace:
    cursor = await uow.execute(WORK_SQL[address], work_params(now=now, channel=channel))
    return _work_trace(await cursor.fetchone())


async def _read_poll(
    uow: UnitOfWork, address: str, *, now: datetime, channel: str | None
) -> _PollTrace:
    cursor = await uow.execute(_POLL_SQL[address], work_params(now=now, channel=channel))
    row = await cursor.fetchone()
    assert row is not None, "агрегат без group by отдаёт строку всегда"
    latest, earliest, every, oldest, first, rows, done = row
    return _PollTrace(
        latest=latest,
        earliest=earliest,
        every_row_succeeded=bool(every),
        oldest_reference=oldest,
        first_configured_at=first,
        rows=int(rows),
        done_24h=int(done or 0),
    )


def _folded(trace: _PollTrace, rollup: str) -> tuple[datetime | None, datetime | None]:
    """``(последний успех, «работа ожидается с»)`` по правилу свёртки записи.

    ``max`` — «получилось хотя бы у одной строки»: успех — самый свежий, а если
    успеха не было ни у кого, работа ожидается с первого подключения. ``min`` —
    «получилось у каждой»: успех — самый старый и только если он есть у КАЖДОЙ
    строки (иначе ``null``), а «молчит с» — самый ранний из «последний успех
    либо подключение» по всем строкам. Один сломанный ящик поэтому делает канал
    молчащим, а проход — нет.
    """
    if rollup == "max":
        return trace.latest, trace.latest or trace.first_configured_at
    return (trace.earliest if trace.every_row_succeeded else None), trace.oldest_reference


def _stub(key: str, declarations: Mapping[str, Declaration]) -> stub_home.ChannelStubReason | None:
    """Причина заглушки канала — та же функция и тот же аргумент, что у вкладки «Мессенджеры».

    Своего вызова правила у «Здоровья» НЕТ (быстрая задача ``261108-u11``): до
    неё здесь стоял второй вызов с аргументом ``enabled`` из конфига, а у
    «Мессенджеров» — с ``channel_is_working``, и соседние вкладки говорили про
    один канал «не подключён» и «молчит». Теперь обе зовут
    :func:`~corecrm.app.queries.channels.channel_stub`, и согласие держит узел
    ``test_the_three_tabs_say_one_thing_about_one_channel``. У почты причин
    заглушки нет вовсе (в реестре мессенджеров её нет), и это ответ, а не пропуск.
    """
    if key == channel_registry.MAIL_LABEL_KEY:
        return None
    return channel_stub(key, declarations)


#: Чтение опроса с кэшем на один вызов: проход и канал читают один адрес.
PollReader = Callable[[SuccessSource, str | None], Awaitable[_PollTrace]]


async def _component_row(
    uow: UnitOfWork,
    component: Component,
    *,
    now: datetime,
    declarations: Mapping[str, Declaration],
    poll: PollReader,
) -> ComponentHealthRow:
    """Строка очереди или прохода — по адресу успеха ЕЁ записи реестра."""
    source = component.success_source
    # Признак «следа нет» (D-11-32, план `11-27`): единственный дом — реестр.
    traced = component.success_source is not None
    stubbed = None if component.channel is None else _stub(component.channel, declarations)
    if source is None:
        state = classify(
            configured=stubbed is None,
            marks=None,
            last_success_at=None,
            expected_since=None,
            pending=None,
            oldest_pending_at=None,
            silent_after=component.silent_after,
            now=now,
        )
        return ComponentHealthRow(
            key=component.key,
            state=state,
            pending=None,
            done_24h=None,
            last_success_at=None,
            success_traced=traced,
            channel=component.channel,
        )
    if source.marks == "work":
        work = await _read_work(uow, source.address, now=now, channel=component.channel)
        configured = stubbed is None
        last: datetime | None = work.last_success_at
        state = classify(
            configured=configured,
            marks=source.marks,
            last_success_at=last,
            expected_since=None,
            pending=work.pending,
            oldest_pending_at=work.oldest_pending_at,
            silent_after=component.silent_after,
            now=now,
        )
        pending: int | None = work.pending
        done: int | None = work.done_24h
    else:
        trace = await poll(source, component.channel)
        configured = trace.rows > 0 and stubbed is None
        last, expected_since = _folded(trace, source.rollup)
        state = classify(
            configured=configured,
            marks=source.marks,
            last_success_at=last,
            expected_since=expected_since,
            pending=None,
            oldest_pending_at=None,
            silent_after=component.silent_after,
            now=now,
        )
        # Числа у прохода-ОПРОСА нет (быстрая задача ``261108-u11``). Его единица —
        # ПРОГОН (``HEALTH_UNITS``), а прогонов домен не хранит: отметка опроса —
        # одна переписываемая колонка. ``trace.done_24h`` — ЗАПИСИ канала, и их
        # печатает строка канала (:func:`_channel_row`); здесь они повторяли бы её
        # дословно («Приём почты · 0 записей» под «Почта · 0 записей», UI-ревью).
        pending, done = None, None
    if not configured:
        # ``off``: ни чисел, ни даты — компонента в контуре нет. ``null`` даты здесь
        # «не наблюдается», а не «успеха не было» (контракт поля, WR-G02): у опроса
        # выключенная строка конфига не читается вовсе, и дата была бы у одних
        # выключенных строк и не была бы у других.
        return ComponentHealthRow(
            key=component.key,
            state=state,
            pending=None,
            done_24h=None,
            last_success_at=None,
            success_traced=traced,
            channel=component.channel,
        )
    return ComponentHealthRow(
        key=component.key,
        state=state,
        pending=pending,
        done_24h=done,
        last_success_at=last,
        success_traced=traced,
        channel=component.channel,
    )


def _channel_keys() -> tuple[str, ...]:
    """Строки раздела «Каналы»: почта, затем реестр мессенджеров в ЕГО порядке.

    Порядок спрашивается у реестра, а не выписывается здесь: выписанный список
    остался бы зелёным ровно до следующего канала.
    """
    return (channel_registry.MAIL_LABEL_KEY, *channel_registry.CHANNELS)


def _feeder(key: str) -> Component | None:
    """Проход, чей адрес успеха кормит строку канала, — либо ``None``."""
    for component in HEALTH_COMPONENTS:
        source = component.success_source
        if source is not None and source.channel_key == key:
            return component
    return None


async def _channel_row(
    key: str, *, now: datetime, declarations: Mapping[str, Declaration], poll: PollReader
) -> ChannelHealthRow:
    """Строка канала. Не подключён ⇒ ``off`` и причина; иначе — свёртка КАНАЛА."""
    feeder = _feeder(key)
    source = None if feeder is None else feeder.success_source
    trace = None if source is None else await poll(source, key)
    # «Подключено» — ДЕКЛАРАЦИЯ того же читателя, что у вкладки «Мессенджеры»
    # (быстрая задача ``261108-u11``). У почты декларации в реестре каналов нет:
    # её подключённость — включённые ящики, то есть строки той же свёртки опроса.
    if key == channel_registry.MAIL_LABEL_KEY:
        enabled = trace is not None and trace.rows > 0
    else:
        enabled = key in declarations and declarations[key].declared
    reason = _stub(key, declarations)
    if feeder is None or source is None or trace is None or not enabled or reason is not None:
        return ChannelHealthRow(
            channel=key,
            state="off" if not enabled or reason is not None else "waiting",
            stub_reason=reason,
            last_success_at=None,
            done_24h=None,
        )
    rollup = source.channel_rollup or source.rollup
    last, expected_since = _folded(trace, rollup)
    state = classify(
        configured=True,
        marks=source.marks,
        last_success_at=last,
        expected_since=expected_since,
        pending=None,
        oldest_pending_at=None,
        silent_after=feeder.silent_after,
        now=now,
    )
    return ChannelHealthRow(
        channel=key,
        state=state,
        stub_reason=None,
        last_success_at=last,
        done_24h=trace.done_24h,
    )


async def _error_groups(uow: UnitOfWork, *, now: datetime) -> list[ErrorGroup]:
    """Группы отказов окна — по свежести. Ключ вне реестра ОТВЕРГАЕТСЯ явно.

    Строка с неизвестным компонентом в ответ не попадает и пишется в лог:
    подписи у неё нет, и на экране она обеднела бы молча — звено 2 цепочки,
    которое гейт словарей и краснит. Дверь журнала такой ключ не пропускает,
    поэтому сегодня ветка достижима только сужением реестра при живых строках.
    """
    known = {component.key for component in HEALTH_COMPONENTS}
    cursor = await uow.execute(
        _ERRORS_SQL,
        {"now": now, "errors_since": now - timedelta(days=ERRORS_WINDOW_DAYS)},
    )
    groups: list[ErrorGroup] = []
    for component, code, reason, repeats, first_at, last_at in await cursor.fetchall():
        if str(component) not in known:
            log.warning(
                "health.errors.unknown_component",
                component=str(component),
                code=str(code),
                repeats=int(repeats),
            )
            continue
        groups.append(
            ErrorGroup(
                component=str(component),
                code=str(code),
                reason=str(reason),
                repeats=int(repeats),
                first_at=first_at,
                last_at=last_at,
            )
        )
    return groups


async def contour_health(
    uow: UnitOfWork, *, now: datetime, engine: EngineModel
) -> ContourHealthView:
    """Состояние контура тенанта, в контексте которого открыта транзакция.

    Тенант не принимается аргументом и принят быть не может: он уже стоит в
    контексте транзакции (``Database.unit_of_work``), а второй его источник —
    это второй ответ на вопрос «чьё это состояние». ``now`` — один на весь
    ответ; ``engine`` — наблюдённое состояние модели, которое ручка получила
    пробой до транзакции (план ``11-25``); запрос его не считает и не пробует.

    Порядок строк ОБЪЯВЛЕН и устойчив между опросами (открытый вопрос 8):
    компоненты — в порядке реестра, каналы — почта и затем реестр мессенджеров,
    ошибки — по свежести ``last_at``.
    """
    declarations = await channel_declarations(uow)
    polls: dict[tuple[str, str | None], _PollTrace] = {}

    async def poll(source: SuccessSource, channel: str | None) -> _PollTrace:
        key = (source.address, channel)
        if key not in polls:
            polls[key] = await _read_poll(uow, source.address, now=now, channel=channel)
        return polls[key]

    queues: list[ComponentHealthRow] = []
    passes: list[ComponentHealthRow] = []
    for component in HEALTH_COMPONENTS:
        row = await _component_row(uow, component, now=now, declarations=declarations, poll=poll)
        (queues if component.section == "queue" else passes).append(row)
    channels = [
        await _channel_row(key, now=now, declarations=declarations, poll=poll)
        for key in _channel_keys()
    ]
    return ContourHealthView(
        as_of=now,
        errors_window_days=ERRORS_WINDOW_DAYS,
        queues=queues,
        passes=passes,
        channels=channels,
        engine=EngineHealthRow(
            model=engine,
            done_24h=None,
            last_success_at=None,
        ),
        errors=await _error_groups(uow, now=now),
    )
