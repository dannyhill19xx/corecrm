"""Поверхность наблюдаемости агента. Только чтение.

Экран 17 «Настройки → Агент» и строка ожидания Экрана 16 получают свои данные
отсюда; с плана ``06-05`` отсюда же приезжает секция политики Экрана 20.
Мутационных ручек здесь нет и не будет: shadow-режим снимается
конфигурацией контура и правкой узла (фаза 6), а не тумблером в браузере —
режим доверия не пульт (правило A-09 фазы 3). Поверхность, у которой нет ни
одного POST, нельзя использовать для правки: это свойство конструкции, а не
проверка.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict

from corecrm.api.clients import FORBIDDEN_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.agent import budget as budget_module
from corecrm.app.agent.prompt import AGENT_PROMPT_VERSION, prompt_sha256
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.commands.agent_policy_set import rules_now, unrecoverable_commands
from corecrm.app.policy import PolicyMode, acting_policy
from corecrm.app.queries.agent_metrics import (
    DEFAULT_PERIOD_DAYS,
    DIGEST_PERIOD_DAYS,
    AgentMetrics,
    agent_metrics,
    digest_last_sent,
    digest_recipient,
    metrics_window,
)
from corecrm.app.queries.agent_policy import policy_author
from corecrm.app.queries.agent_runs import (
    AgentJournal,
    AgentPending,
    agent_identity,
    agent_journal,
    agent_pending,
    agent_versions,
)
from corecrm.app.tool_registry import all_tool_schemas
from corecrm.domain.access import capability
from corecrm.domain.ids import ClientId
from corecrm.settings import agent_shadow_enabled

__all__ = ["router"]

router = APIRouter(tags=["agent"])

#: Право поверхности — ``client:read``, то же, что у вкладки «Почта» и у формы
#: карточки. Довод: вкладка «Агент» показывает состояние КОНТУРА (режим,
#: бюджеты, версии) и журнал ходов, СКОУПЛЕННЫЙ видимостью спрашивающего, —
#: то есть не раскрывает менеджеру ни одного класса сведений, которого у него
#: ещё нет в ленте клиента. Ролевой гейт вкладки — дефолт контракта UI-SPEC
#: (Q4): те же роли, что видят остальные настройки.
READ_AGENT = capability("client:read")

#: Право секции «Как справляется» — АДМИНСКОЕ, и это выбор, а не наследование.
#:
#: Критерий 4 роадмапа называет администратора, и секция подтверждает это своим
#: составом: кроме долей в ней адрес получателя дайджеста и расписание — факты о
#: КОНТУРЕ, а не о карточках спрашивающего. Право взято ТО ЖЕ, которым
#: администратор правит политику агента на том же экране: заводить второе
#: админское право ради одной секции значило бы менять модель прав ради строки.
#:
#: **Сужение стоит ноль для остального экрана**, и это условие выбора: секция
#: живёт СВОЕЙ ручкой, поэтому у менеджера пропадает секция, а не экран (узел
#: ``test_the_section_is_admin_only_and_its_absence_is_not_a_403_on_the_screen``
#: утверждает обе половины: 403 на метриках И 200 на статусе).
READ_METRICS = capability("agent_policy:update")

#: Закрытый список периодов секции. Не «сколько угодно дней»: произвольное окно
#: стало бы способом заказать полный проход по бессрочному журналу одним GET'ом
#: (замер плана — полсекунды на 200 000 строк), а страница ленты закрывает ту же
#: дыру потолком ``limit``.
MetricsPeriod = Literal["7d", "30d", "90d"]

#: Разбор периода в дни — ОДНОЙ таблицей рядом с закрытым списком: второй разбор
#: (например, срезание буквы «d») принял бы значение, которого нет в контракте.
PERIOD_DAYS: dict[str, int] = {"7d": 7, "30d": 30, "90d": 90}

#: Период по умолчанию. Собирается ИЗ числа окна, а не набирается литералом:
#: «За последние 30 дней» на экране и умолчание ручки — одно число.
DEFAULT_PERIOD: MetricsPeriod = f"{DEFAULT_PERIOD_DAYS}d"  # type: ignore[assignment]


class AgentWho(BaseModel):
    """Секция «Кто»: имя, учётка, контур и закрытый список предлагаемого."""

    model_config = ConfigDict(frozen=True)

    display_name: str | None
    email: str | None
    tenant_name: str

    #: Имена команд, которые агент вправе ПРЕДЛОЖИТЬ. Берутся из того же
    #: контракта инструментов, который уезжает в промпт, поэтому канал вывода
    #: (``agent.propose``) в списке отсутствует: он способ записать вывод хода,
    #: а не действие по домену (K-6). Человеческие имена команд подставляет UI
    #: своим закрытым словарём (P5-14) — второго словаря переводов на бэкенде
    #: не заводится.
    proposable: list[str]


class AgentBudgets(BaseModel):
    """ШЕСТЬ бюджетов хода числами. Пять — это потерянный шестой.

    ``REQUIREMENTS.md`` перечисляет шесть: ≤3 обращения к модели, ≤5 команд,
    один субъект, ≤5 минут, глубина ≤2 и **cooldown на сущность**. Шестой был
    потерян молча — ``05-CONTEXT`` и критерий 3 роадмапа назвали пять, — и
    восстановлен планом ``05-07``. Здесь он назван полем, потому что критерий
    «границы автономности объявлены» иначе непроверяем человеком.
    """

    model_config = ConfigDict(frozen=True)

    model_calls: int
    commands: int
    subjects: int
    seconds: float
    depth: int
    cooldown_seconds: float


class AgentMode(BaseModel):
    """Секция «Режим»: право записи и границы автономности."""

    model_config = ConfigDict(frozen=True)

    #: ``false`` — «Запись выключена. Агент предлагает, но ничего не меняет.»
    #: Значение приходит из ТОГО ЖЕ переключателя, который держит предикат
    #: шины: утверждение на экране и поведение продукта имеют один источник.
    write_enabled: bool
    budgets: AgentBudgets

    #: СЕДЬМОЙ потолок — действий агента в час на тенанта (``AGENT-16``).
    #:
    #: **Стоит РЯДОМ с шестью, а не внутри них.** Экран 20 рисует все семь одной
    #: секцией и одним видом строки, поэтому величина обязана приезжать тем же
    #: ответом; но внутри :class:`AgentBudgets` она сломала бы соответствие
    #: «ключ причины остановки ↔ поле бюджета», на котором стоит узел
    #: ``test_the_six_budgets_come_from_the_constants_and_there_are_six``:
    #: причины ``actions_per_hour`` в закрытом словаре нет и не будет, потому
    #: что этот потолок ограничивает ТЕНАНТА за окно времени, а не ход.
    #: Довод формы записан у самой константы в модуле бюджетов.
    actions_per_hour: int


class AgentThinking(BaseModel):
    """Секция «Чем думает»: промпт живой, модель и движок — с меткой момента."""

    model_config = ConfigDict(frozen=True)

    prompt_version: str
    prompt_sha256: str
    model_file: str | None
    engine_version: str | None

    #: Момент хода, из которого взяты ``model_file`` и ``engine_version``.
    #: ``null`` — ходов, знавших модель, в контуре ещё не было.
    as_of: datetime | None


class AgentPolicy(BaseModel):
    """Что тенант разрешил СВОЕМУ агенту — второй режим доверия, не первый.

    **Блок отдельный от** :class:`AgentMode` **намеренно.** ``write_enabled``
    — свойство ПРОЦЕССА (``CORECRM_AGENT_SHADOW``), а это — свойство ДАННЫХ
    тенанта. Скоупы разные, правит их разный человек в разное время, и слитые в
    одну секцию они дали бы экран, на котором нельзя понять, что именно держит
    запись (Pitfall 10). Экран 20 показывает их двумя секциями по той же
    причине.

    Значения — ДЕЙСТВУЮЩИЕ, то есть уже нормализованные владельцем правила
    (:func:`~corecrm.app.policy.acting_policy`): порог, которого продукт не
    знает, приезжает сюда как ``deny``, потому что именно ``deny`` и применит
    шина. Экран, показавший бы сырое значение, разошёлся бы с поведением
    продукта ровно там, где это дороже всего.
    """

    model_config = ConfigDict(frozen=True)

    #: Номер действующей ревизии. ``null`` — ревизии нет вовсе, и это НЕ то же
    #: самое, что «ревизия запрещает»: различить их можно только по номеру, и
    #: разговор с администратором в этих двух случаях разный.
    version: int | None

    #: Пауза агента. ТО ЖЕ поле политики, а не второй выключатель: два
    #: независимых выключателя рассинхронизируются, и человек не поймёт, какой
    #: из них держит (``06-CONTEXT``).
    paused: bool

    #: Порог для действий, не названных поимённо.
    default_mode: PolicyMode

    #: Пороги по именам действий агента — те, что правило 1 ``agent.policy_set`` примет
    #: обратно: только инструменты, которые в установке есть. Писатели политики (пульт и
    #: оба переключателя паузы) отправляют этот словарь как есть (CR-F01).
    rules: dict[str, PolicyMode]

    #: Имена, которым действующая ревизия называет порог, а инструмента в установке больше
    #: нет (выпуск слоя снял или переименовал его), — по алфавиту (CR-F01, ревью фазы 12).
    #:
    #: **Отдельно от** ``rules``, **а не внутри**: правило 1 отказывает всему снимку с таким
    #: именем, и пульт, вернувший его обратно, не мог бы ни сохранить порог, ни поставить
    #: паузу. Порог такого имени не действует (вердикт спрашивают только у
    #: зарегистрированных команд); экран показывает его строкой без вариантов и
    #: предупреждает, что следующая ревизия его не понесёт.
    orphaned: list[str]

    #: Кто поставил действующую ревизию и когда. Две величины на ДВЕ строки
    #: Экрана 20 — «Версия {N} · {Автор} · {дата}» и «На паузе с {дата}. {Имя}
    #: поставил.»: пауза есть поле той же ревизии, и второй пары взяться неоткуда.
    #:
    #: ``changed_by`` — ИМЯ, а не идентификатор: ``created_by`` в базе — ``uuid``
    #: без внешнего ключа (D-15, ревизия переживает учётку), и разрешать его в
    #: имя на клиенте значило бы завести второй способ узнать, как зовут
    #: человека. ``null`` — автора не существует (учётка удалена) либо строку
    #: положил не человек (владелец, миграция данных); момент при этом остаётся,
    #: потому что он свойство РЕВИЗИИ, а не человека.
    changed_by: str | None
    changed_at: datetime | None

    #: Команды, которым «Делает сам» НЕДОСТУПНО, — множество, а не подсказка.
    #:
    #: Экран 20 обязан гасить этот вариант заранее: администратор, кликнувший в
    #: него, получит 422 от валидатора ``agent.policy_set`` (план ``06-04``,
    #: правила 2 и 3) — рубеж живёт в модели команды, потому что экран забыть
    #: можно, а модель нет. Но объяснить отказ ПОСЛЕ клика хуже, чем не дать
    #: кликнуть.
    #:
    #: **Имя в этом списке — факт МОДЕЛИ, и потому едет с сервера.** Набранное во
    #: фронтенде, оно стало бы вторым домом того же факта на другом языке и
    #: разошлось бы с моделью в день, когда у ``email.send`` появится
    #: компенсация. Считается ТОЙ ЖЕ функцией, которой пользуются оба правила
    #: валидатора (:func:`~corecrm.app.commands.agent_policy_set.unrecoverable_commands`).
    #:
    #: Отсортировано: порядок множества недетерминирован, а экран по нему рисует.
    unrecoverable: list[str]


class AgentStatus(BaseModel):
    """Секции Экрана 17 и 20 одним ответом."""

    model_config = ConfigDict(frozen=True)

    who: AgentWho
    mode: AgentMode
    policy: AgentPolicy
    thinking: AgentThinking


def _budgets() -> AgentBudgets:
    """Бюджеты ИЗ МОДУЛЯ БЮДЖЕТОВ, а не второй копией чисел в API.

    Константы читаются через модуль (``budget_module.MAX_COMMANDS``), а не
    импортированы поимённо, и это не стиль: имя, связанное импортом, замерло бы
    на значении момента импорта, и узел «подмени константу — ответ изменится»
    оказался бы непрогоняемым. Копия числа здесь означала бы, что экран
    настроек показывает одно, а ход считает другим.
    """
    return AgentBudgets(
        model_calls=budget_module.MAX_MODEL_CALLS,
        commands=budget_module.MAX_COMMANDS,
        subjects=budget_module.MAX_SUBJECTS,
        seconds=budget_module.TIME_SECONDS,
        depth=budget_module.MAX_DEPTH,
        cooldown_seconds=budget_module.COOLDOWN_SECONDS,
    )


@router.get("/api/agent/status", response_model=AgentStatus)
async def agent_status(profile: Session) -> AgentStatus:
    """Кто ходит, в каком режиме и чем думает — Экран 17.

    `model_file` и `engine_version` — величины ВОРКЕРА, и живого способа
    спросить их у бэкенда в этой фазе нет. Поэтому они отвечаются из последнего
    хода, который их знал, вместе с `as_of` — моментом этого хода. Строка «то,
    чем агент думает сейчас» обязана показывать `as_of` рядом со значениями:
    без метки она оказалась бы сильнее данных, которые под ней лежат.

    `prompt_version` и `prompt_sha256` компромисса не требуют: их владелец —
    бэкенд, они всегда живые.
    """
    # Довод про право живёт в комментарии, а не в докстроке: докстрока уезжает в
    # `description` публичного документа OpenAPI, и рассуждение о правах
    # оказалось бы в контракте браузера (правило `02-01`, см. `api/history.py`).
    #
    # Проверка стоит ДО обращения к домену: отказ не должен стоить запроса в БД.
    try:
        require_capability(profile.actor, READ_AGENT, command="settings.agent")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        identity = await agent_identity(connection)
        versions = await agent_versions(connection)
        # Список предлагаемого берётся у КОНТРАКТА ИНСТРУМЕНТОВ, а не у второго
        # перечня имён: он же уезжает в промпт хода, поэтому «что агент вправе
        # предложить» на экране и в его голове — одно множество по построению.
        proposable = [str(schema["name"]) for schema in await all_tool_schemas(connection)]
        # Политика читается ПОД ТРАНЗАКЦИЕЙ СПРАШИВАЮЩЕГО, значит чужой тенант
        # невидим по RLS, а не по фильтру в питоне. И читается она той же
        # функцией, которой её читает предикат шины: у утверждения на экране и у
        # поведения продукта один источник.
        policy = await acting_policy(connection, profile.actor)
        # Имя автора разрешается ЗДЕСЬ, а не в `acting_policy`: та функция стоит
        # на горячем пути (её зовёт предикат шины на каждом шаге хода), и join к
        # `app.app_user` ради строки на экране настроек ей не нужен. Решение «чья
        # это ревизия» при этом остаётся в одном доме — сюда приезжает уже
        # выбранный `created_by`.
        author = await policy_author(connection, policy.changed_by)

    # Пороги делятся тем же множеством, которым отказывает правило 1 валидатора
    # (CR-F01): писатель политики получает только то, что сервер у него примет.
    named = rules_now(policy.rules)

    # Контурный режим спрашивается у настроек, а не у переменной модуля: волна 4
    # снимает shadow конфигурацией, и место вызова при этом не переписывается.
    # Он отвечается ОТДЕЛЬНО от политики: это два разных режима доверия, и
    # экран, показывающий один, врёт администратору ровно наполовину.
    write_enabled = not agent_shadow_enabled()

    return AgentStatus(
        who=AgentWho(
            display_name=identity.display_name,
            email=identity.email,
            tenant_name=identity.tenant_name,
            proposable=proposable,
        ),
        mode=AgentMode(
            write_enabled=write_enabled,
            budgets=_budgets(),
            # Через модуль, а не связанным именем, — по тому же доводу, что у
            # `_budgets`: имя замерло бы на значении момента импорта.
            actions_per_hour=budget_module.MAX_ACTIONS_PER_HOUR,
        ),
        policy=AgentPolicy(
            version=policy.revision,
            paused=policy.paused,
            default_mode=policy.default_mode,
            rules=named.live,
            orphaned=named.orphaned,
            changed_by=author,
            changed_at=policy.changed_at,
            # Множество читается У РЕЕСТРА, а не у данных тенанта: оно одинаково
            # для всех контуров и меняется только вместе с кодом команд.
            unrecoverable=sorted(unrecoverable_commands()),
        ),
        thinking=AgentThinking(
            prompt_version=AGENT_PROMPT_VERSION,
            prompt_sha256=prompt_sha256(),
            model_file=versions.model_file,
            engine_version=versions.engine_version,
            as_of=versions.as_of,
        ),
    )


@router.get("/api/agent/runs", response_model=AgentJournal)
async def agent_runs(profile: Session) -> AgentJournal:
    """Двадцать последних ходов и сводка за сутки — Экран 17.

    Журнал и сводка показывают ходы по клиентам, ВИДИМЫМ спрашивающему: ход по
    чужой карточке не появляется ни строкой, ни единицей в счёте. Иначе строка
    «Ходов 128» при трёх видимых клиентах называла бы объём контура.

    `event_id` есть у исходов «предложение» и «нужен человек» — клик ведёт на
    саму запись (`?event=`). У исхода «предложений нет» записи не существует по
    построению, поэтому поле `null`, и это не дефект: клик ведёт на карточку.

    Ходов нет — пустой список и нули, а не 404.
    """
    # Право и порядок проверки — те же, что у статуса: довод в комментарии, а не
    # в докстроке (докстрока уезжает в публичный документ OpenAPI).
    try:
        require_capability(profile.actor, READ_AGENT, command="settings.agent")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await agent_journal(connection)


@router.get("/api/clients/{client_id}/agent-pending", response_model=AgentPending | None)
async def client_agent_pending(profile: Session, client_id: uuid.UUID) -> AgentPending | None:
    """Идёт ли ход агента по этому клиенту прямо сейчас. `null` — не идёт.

    Из ответа лента рисует строку ожидания на месте будущего предложения.
    Строкой ленты «идёт ход» не является и не станет: лента append-only, и
    запись о начатом ходе пришлось бы либо править по его окончании, либо
    оставить второй записью об одном событии. Поэтому состояние спрашивается,
    а лента не получает о начатом ходе ни одной строки.

    Ход, идущий дольше пяти минут, идущим не считается: бюджет хода исчерпан,
    ход эскалирует, и человек увидит исход, а не вечную заглушку.

    `null` отвечается и тогда, когда клиента не видно или его не существует:
    различать эти случаи наружу нельзя.
    """
    # Право то же, что у ленты и у карточки: строка ожидания — часть ленты
    # клиента, и роли, которая видит ленту, но не имеет права узнать, что по
    # этой карточке идёт ход, в модели прав не существует.
    try:
        require_capability(profile.actor, READ_AGENT, command="clients.agent_pending")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await agent_pending(connection, ClientId(client_id))


class AgentDigest(BaseModel):
    """Две read-only строки дайджеста под долями (``AUDIT-11``).

    «Дайджест уходит {раз в N дней} на {адрес}» и «Последний ушёл {когда}».
    Настраивается конфигом поставки, а не из UI (правило A-09 фазы 3), поэтому
    полей на запись здесь нет и не появится: секция ОТЧИТЫВАЕТСЯ о расписании,
    а не задаёт его.
    """

    model_config = ConfigDict(frozen=True)

    #: Раз в сколько дней уходит письмо. Константа поставки — тот же класс
    #: величин, что семь потолков соседней секции.
    every_days: int

    #: Адрес, на который уходит. ``null`` — получателя в контуре нет
    #: (администратора с адресом не заведено), и дайджест не уходит вовсе.
    #: Это честное «некому», а не пустая строка.
    recipient: str | None

    #: Момент последней успешной отправки. ``null`` — не уходил ни разу.
    #: Читается ЗАПРОСОМ к журналу, а не колонкой: довод — докстрока
    #: :mod:`corecrm.app.queries.agent_metrics`.
    last_sent_at: datetime | None


class AgentMetricsAnswer(BaseModel):
    """Секция «Как справляется» целиком: период, пять пар и дайджест."""

    model_config = ConfigDict(frozen=True)

    #: Период, за который посчитаны доли, — тем же ответом. Экран пишет «За
    #: последние 30 дней» из него, а не из своего умолчания.
    period: MetricsPeriod

    metrics: AgentMetrics
    digest: AgentDigest


@router.get("/api/agent/metrics", response_model=AgentMetricsAnswer)
async def agent_metrics_section(
    profile: Session,
    period: Annotated[MetricsPeriod, Query(description="Окно секции.")] = DEFAULT_PERIOD,
) -> AgentMetricsAnswer:
    """Как справляется агент: пять пар чисел и две строки дайджеста — Экран 17.

    Доли приходят ПАРАМИ «числитель, знаменатель», а не процентами: доля без
    знаменателя на маленьком тенанте — шум, выдающий себя за сигнал. Процент
    считает экран.

    Ручка отдельная от `GET /api/agent/status` намеренно: статус дешёвый и
    грузится с экраном, метрики считаются запросом по бессрочному журналу и
    грузятся сами. Секция показывает скелетоны, пока считает, и вкладка её не
    ждёт.

    Числа скоуплены видимостью спрашивающего: доля, посчитанная по невидимым
    записям, сообщала бы объём контура. Пустой период отвечает нулями, а не
    404: «пока нечего считать» — состояние экрана.
    """
    # Довод про право живёт в комментарии, а не в докстроке: докстрока уезжает в
    # `description` публичного документа OpenAPI (правило `02-01`).
    #
    # Право АДМИНСКОЕ — разбор у `READ_METRICS`. Проверка стоит ДО обращения к
    # домену: отказ не должен стоить запроса в БД, тем более этого.
    try:
        require_capability(profile.actor, READ_METRICS, command="settings.agent.metrics")
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        window = await metrics_window(connection, days=PERIOD_DAYS[period])
        measured = await agent_metrics(connection, window)
        recipient = await digest_recipient(connection)
        last_sent = await digest_last_sent(connection)

    return AgentMetricsAnswer(
        period=period,
        metrics=measured,
        digest=AgentDigest(
            every_days=DIGEST_PERIOD_DAYS,
            recipient=None if recipient is None else recipient.email,
            last_sent_at=last_sent,
        ),
    )
