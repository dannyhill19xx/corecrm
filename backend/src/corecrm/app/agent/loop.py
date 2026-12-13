"""Автомат хода агента: восемь шагов, шесть бюджетов, три исхода.

**Форма автомата — Action-Selector** (arXiv 2506.08837, § Pattern 4). Модель
выбирает из заранее объявленного множества действий, и результат действия ей НЕ
возвращается. Это не описание кода задним числом, а его гарантия: инъекция в
недоверенном тексте письма не может изменить, КАКОЕ действие исполнится, — только
какое из объявленных будет ВЫБРАНО, и каждое из них в фазе 5 отклоняется шиной.
Незакрытая поверхность названа авторами прямо и повторяется здесь: «tool
parameters remain vulnerable» — аргументы и текст обоснования; их рубежи —
pydantic-модель команды, бюджет одного субъекта, RLS и полоса инъекций.

**Петля зовёт НАСТОЯЩУЮ шину и ловит отказ** (attempt-and-reject), а не
спрашивает у шины, отклонила бы она. Довод: критерий фазы говорит «на уровне
шины»; отказ, который в проде не происходит, доказан только тестом — то есть тем
же обещанием на другом языке. Плюс фаза 6 не заводит нового кодового пути: снять
shadow = выключить один предикат.

**Ловятся ОБА отказа.** ``require_capability`` стоит в ``execute`` ДО ``try``, а
у роли ``agent`` нет ни одной write-capability (ревизия ``0014``) — значит в бою
первым отказывает CAPABILITY (``Forbidden``), и строки ``action_log`` от этого
отказа не остаётся вовсе. ``ShadowRejected`` станет живым рубежом в фазе 6,
когда права будут выданы. Для хода оба означают одно: попытка была, домен не
тронут — и след попытки живёт в ``app.agent_run``, а не в журнале действий.

**Транзакций у хода НЕСКОЛЬКО, и все короткие.** Ход длится минуты; транзакция,
объемлющая его целиком, держала бы соединение и снимок всё это время. Главное
следствие названо вслух: **транзакция петли НИКОГДА не объемлет транзакцию
шины** — шина открывает ``unit_of_work`` сама внутри ``_run`` и внешней не
принимает, и принимать не должна, иначе «шина владеет своей транзакцией»
перестаёт быть правилом. Значит между записью предложения и простановкой исхода
есть окно, и оно ЗАКРЫВАЕТСЯ тремя механизмами, а не отрицается:

1. **шаг 0 различает завершённый ход и открытый:** ``outcome IS NOT NULL`` →
   повтор доставки, хода нет; ``outcome IS NULL`` → ВОЗОБНОВЛЕНИЕ;
2. **идемпотентность канала вывода по ``run_id``:** возобновление зовёт
   ``agent.propose`` повторно, шина отвечает ``replayed=True`` и прошлым
   ``action_id``, второй строки ленты не возникает;
3. **watchdog СВЕРЯЕТ, а не штампует:** :func:`reconcile_stale_runs` читает
   строку ленты этого хода и берёт исход ИЗ НЕЁ.

**Видимость петли — та же, что у шины, и это ОДНО объявление.** Учётка агента не
стоит в дереве подчинения, в scope ``user`` она не увидела бы ни одного факта
(``D-19``). Транзакцию петля берёт у :meth:`~corecrm.app.bus.CommandBus.
unit_of_work_for`, который делегирует единственному носителю границы; своего
расширения видимости до тенанта здесь нет и быть не должно — это был бы третий
носитель D-19 и второе место, где правило можно изменить наполовину. Гейт
носителей считает вхождения по исходнику, поэтому даже упоминание аргумента
литералом в этой докстроке было бы нарушением — и это правильно: гейт, который
можно обойти комментарием, неотличим от выключенного.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final, Literal, LiteralString, Protocol

from pydantic import ValidationError

from corecrm.app.agent.budget import BudgetExhausted, RunBudget
from corecrm.app.agent.confidence import confident, has_content
from corecrm.app.agent.document_fields import (
    Attempt,
    DocumentTrigger,
    document_of,
    extract_and_write,
)
from corecrm.app.agent.escalation import escalation_for, names_a_due_date
from corecrm.app.agent.explanation import (
    MAX_ACTION_ARGS,
    MAX_LABEL,
    MAX_VALUE,
    ExplanationUnverifiable,
    Fact,
    LabelledValue,
    resolve_facts,
)
from corecrm.app.agent.prompt import AGENT_PROMPT_VERSION, prompt_sha256, render_prompt
from corecrm.app.authz import Forbidden
from corecrm.app.bus import (
    AgentIrreversibleRejected,
    CommandOutcome,
    ShadowRejected,
    registered_commands,
    subject_of,
)
from corecrm.app.clients.chain import merge_chain
from corecrm.app.commands import Command, Reversibility
from corecrm.app.commands.agent_propose import MAX_TRIGGER_SUBJECT, AgentPropose
from corecrm.app.commands.base import CommandRejected
from corecrm.app.commands.client_update_fields import CORE_FIELDS
from corecrm.app.defaults import capabilities_of
from corecrm.app.policy import PolicyDenied, PolicyGated
from corecrm.app.ports import (
    Decision,
    DecisionPort,
    DecisionRequest,
    DecisionUnavailable,
    ExtractionPort,
    RetrievalPort,
    UnitOfWork,
    Window,
)
from corecrm.app.tool_registry import AGENT_SURFACE, all_tool_schemas, model_facing_commands
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.client import ClientInvariantError
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.logging import get_logger

__all__ = [
    "NO_ACTION",
    "STALE_AFTER",
    "WINDOW_LIMIT",
    "AgentDeps",
    "CommandGateway",
    "Outcome",
    "Trigger",
    "finish",
    "reconcile_stale_runs",
    "run_agent_turn",
]


log = get_logger("corecrm.agent.loop")

#: Имя, которым модель отвечает «делать нечего». Литерал, а не импорт из
#: воркера: бэкенд не имеет права импортировать ``corecrm_worker`` (``D-16``), а
#: строка входит в грамматику стадии A и в фикстуру инструментов — совпадение
#: держит гейт паритета фикстуры, а не общий модуль, которого быть не может.
NO_ACTION: Final = "no_action"

#: Сколько фрагментов просить у индекса. Число — потолок окна, а не цель: у
#: клиента без архива окно окажется пустым, и ход эскалирует, а не сочинит.
WINDOW_LIMIT: Final = 8

#: Через сколько незакрытый ход считается крашнувшимся. Совпадает с бюджетом
#: времени хода не случайно: ход, уложившийся в бюджет, закрывает себя сам,
#: значит открытый ход старше бюджета не работает, а лежит.
STALE_AFTER: Final = timedelta(minutes=5)

#: Подписи аргументов предложения. Технических имён колонок интерфейс не
#: показывает (``AgentArg``: «подпись приезжает готовой»), а сама подпись обязана
#: жить в бэкенде: строка едет в бессрочную ленту, а лента — под сканером
#: вокабуляра заказчика.
#:
#: **Словарь повторяет ``REVERT_FIELD_LABELS`` фронтенда по СОДЕРЖАНИЮ и не
#: повторяет по РОЛИ:** тот подписывает поле в диффе отката, этот — аргумент
#: предложенного действия. Гейт совпадения принадлежит плану, который владеет
#: словарями интерфейса (``05-08``); запись об этом — в ``deferred-items.md``.
#:
#: Умолчание — техническое имя поля, и это осознанно: предложение, скрывшее
#: аргумент, хуже предложения, назвавшего его ``kpp``.
#:
#: **Ключ бывает двух видов, и поиск — в два шага** (:func:`_labelled`, план
#: ``12.2-07``): сначала ``{команда}.{поле}``, затем голое ``{поле}``. Голый ключ
#: подписывает поле у ВСЕХ команд, и для ``to_stage_id`` это было бы ложью:
#: «Этап» переподписал бы и ход по СДЕЛКЕ, а у сделок слово — «стадия» (P10-30,
#: RESEARCH фазы 12.2, Поправка 5). Квалифицированный ключ — ровно для такого поля;
#: однозначное поле (``task_id``) живёт голым. Гейт совпадения с
#: ``REVERT_FIELD_LABELS`` сверяет пересечение ГОЛЫХ ключей — квалифицированный в
#: него не входит и не должен.
ARG_LABELS: Final[Mapping[str, str]] = {
    "legal_name": "Название юридического лица",
    "short_name": "Короткое название",
    "inn": "ИНН",
    "kpp": "КПП",
    "ogrn": "ОГРН",
    "legal_address": "Юридический адрес",
    "responsible_user_id": "Ответственный",
    "body": "Текст заметки",
    "interaction_id": "Взаимодействие",
    "client_id": "Карточка клиента",
    "reason": "Причина",
    # План 12.2-07: аргументы хода `task.move_stage` (UI-SPEC фазы 12.2, звено 6).
    "task_id": "Задача",
    "task.move_stage.to_stage_id": "Этап",
}

#: Ключи, которыми ход останавливается не по счётчику. Все живут в том же
#: закрытом словаре, что и бюджеты (``budget.AGENT_BLOCKERS``).
_UNVERIFIED: Final = "unverified_fact"
_MODEL_DOWN: Final = "model_down"
_OUT_OF_SCOPE: Final = "out_of_scope"

#: Ответ модели не уложился в форму бессрочной записи. Девятый ключ того же
#: словаря, приехал ревизией ``0015``. Отличается от :data:`_OUT_OF_SCOPE` тем,
#: что тот про ПОЛНОМОЧИЯ («модель предложила то, чего ей нельзя»), а этот про
#: ФОРМУ: действие в полномочиях, но запись о нём не строится.
_ANSWER_UNUSABLE: Final = "answer_unusable"

#: Бюджет времени. Константа, а не литерал по месту: до плана ``06-06`` строка
#: ``"budget_time"`` стояла в ТРЁХ местах возобновления и сверки, и одно из них
#: называло причину, которой не было (см. :func:`_resume`).
_BUDGET_TIME: Final = "budget_time"

#: Три ключа, которыми ход закрывается при отказе ШИНЫ. Приехали ревизией
#: ``0018`` вместе с правом записи, и это одно решение, а не два: пока агенту не
#: выдана ни одна write-capability, доменный отказ не наступает ни разу — shadow
#: режет исполнение раньше обработчика.
#:
#: Различаются они ВНУТРИ одной ветки ``except``, при выборе ключа, а не
#: отдельными ветками: ``PolicyDenied`` и ``PolicyGated`` — подклассы
#: ``CommandRejected``, и перечисление подкласса рядом с базой было бы вторым
#: объявлением одного множества.
_DOMAIN_REJECTED: Final = "domain_rejected"
_GATED: Final = "gated"
_POLICY_DENIED: Final = "policy_denied"

#: Тринадцатый ключ того же словаря: политика РАЗРЕШИЛА автономию, а обоснование
#: неполно — конъюнкция четырёх предикатов ложна (:mod:`corecrm.app.agent.
#: confidence`). Приехал ревизией ``0018`` вместе с тремя предыдущими.
#:
#: **Отдельный ключ, а не переиспользованный** :data:`_GATED`. У них разные
#: причины: ``gated`` — «администратор поставил порог `спрашивает`», решение
#: ЧЕЛОВЕКА; ``not_confident`` — «обоснование не сошлось», состояние ХОДА.
#: Слитый ключ сделал бы ленту и метрику «Нужен человек» неразличимыми ровно
#: там, где человек обязан различать, — и повторил бы ошибку, от которой уже
#: разведены ``out_of_scope`` (про ПОЛНОМОЧИЯ) и ``answer_unusable`` (про ФОРМУ).
_NOT_CONFIDENT: Final = "not_confident"

# ---------------------------------------------------------------------------
# SQL хода. Весь — в одном месте, как в шине.
# ---------------------------------------------------------------------------

#: Шаг 0. ``on conflict do nothing`` вместо ловли ``23505``: исход конфликта
#: здесь не «повтор», а «надо посмотреть, чем кончился прошлый ход», и
#: исключение, откатывающее транзакцию, заставило бы открывать вторую.
#:
#: Версии ПРОМПТА пишутся уже здесь: они известны до первого обращения к модели
#: и не зависят от него. Ход, крашнувшийся посередине, поэтому всё равно
#: отвечает на «какая редакция промпта действовала» (``AUDIT-03``).
#:
#: ``trigger_action_id`` стоит РЯДОМ с ``trigger_event_id`` и пишется тем же
#: шагом 0 по тому же доводу: провенанс хода известен ДО первого обращения к
#: модели, и ход, крашнувшийся посередине, обязан отвечать на «чем порождён».
#: Ключом идемпотентности при этом остаётся один ``trigger_event_id`` — колонка
#: провенанса в ``on conflict`` не входит и входить не должна.
_START_SQL: Final[LiteralString] = (
    "insert into app.agent_run"
    " (id, tenant_id, trigger_event_id, trigger_action_id, client_id, actor_id, depth,"
    "  prompt_sha256, prompt_version)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " on conflict (tenant_id, trigger_event_id) do nothing"
    " returning id"
)

_EXISTING_SQL: Final[LiteralString] = (
    "select id, outcome from app.agent_run where tenant_id = %s and trigger_event_id = %s"
)

#: Возраст последнего ЗАВЕРШЁННОГО хода по этой карточке и текущий момент —
#: одним запросом. Оба момента обязаны приехать из одного источника: часы
#: приложения и часы базы расходятся, и на десятиминутном окне это заметно.
_COOLDOWN_SQL: Final[LiteralString] = (
    "select max(finished_at), now() from app.agent_run"
    " where tenant_id = %s and client_id = %s and outcome is not null"
)

#: Версии МОДЕЛИ пишутся сразу, как только модель ответила, и отдельной
#: транзакцией. Ждать конца хода нельзя: краш между ответом модели и исходом —
#: объявленное окно, а «какая модель действовала» обязано пережить его.
_VERSIONS_SQL: Final[LiteralString] = (
    "update app.agent_run set model_file = %s, engine_version = %s where tenant_id = %s and id = %s"
)

#: Тема, тело, ПИСЬМО и КАРТОЧКА триггера одним запросом. Соединений два, и они
#: РАЗНОГО рода — это не небрежность, а разные утверждения о данных.
#:
#: Соединение с письмом ЛЕВОЕ: письма может не быть (взаимодействие заводится не
#: только почтой), и его отсутствие — не отказ, а пустая половина собственной
#: идентичности хода.
#:
#: Соединение с карточкой ОБЫЧНОЕ: ``public.interaction.client_id`` — внешний
#: ключ, поэтому карточка обязана существовать, и её отсутствие означает не
#: «карточка без данных», а поломку. Пустой блок карточки в промпте дал бы
#: предложение с пустым ``fields``, выглядящее работающим.
#:
#: Шесть колонок ядра перечислены В ПОРЯДКЕ ``CORE_FIELDS`` и перечислены
#: ЛИТЕРАЛОМ: ``LiteralString`` не позволяет собрать запрос интерполяцией из
#: константы — и запрещает правильно. Связь между этим списком и объявлением
#: команды держит узел
#: ``test_the_columns_of_the_trigger_query_are_the_keys_the_command_declares``,
#: разбирающий строку запроса, а не интерполяция.
#:
#: ``app.mail_message.interaction_id`` связывает письмо со ВЗАИМОДЕЙСТВИЕМ, а не
#: с карточкой, — именно поэтому письмо принадлежит ходу, начатому этим
#: взаимодействием, и находится ЗАПРОСОМ, а не догадкой.
#:
#: ``order by m.id limit 1`` стоит не для красоты: уникального индекса по
#: ``interaction_id`` в ревизии ``0013`` нет (приёмник почты умеет привязать
#: второе письмо к существующему взаимодействию, ``_LINK_INTERACTION_SQL``), а
#: ``fetchone()`` без порядка взял бы любую строку — то есть собственная
#: идентичность хода зависела бы от плана запроса.
_TRIGGER_SQL: Final[LiteralString] = (
    "select i.subject, i.body, m.id,"
    " c.legal_name, c.short_name, c.inn, c.kpp, c.ogrn, c.legal_address"
    " from public.interaction i"
    " join public.client c on c.id = i.client_id"
    " left join app.mail_message m on m.interaction_id = i.id"
    " where i.id = %s and i.client_id = %s"
    " order by m.id limit 1"
)

_QUOTES_SQL: Final[LiteralString] = (
    "select id, text from public.content_span where id = any(%s::uuid[])"
)

#: Строка ленты ЭТОГО хода. Предикат ``source_kind`` повторяет предикат
#: частичного индекса ``history_event_agent_run_ix`` — без него связь была бы
#: сканом ленты.
_FEED_SQL: Final[LiteralString] = (
    "select payload from public.history_event"
    " where source_kind = 'agent_run' and payload->>'run_id' = %s order by id limit 1"
)

#: Тронул ли ход ДОМЕН — вопрос к бессрочному журналу по ``run_id``.
#:
#: **Это ВТОРОЙ независимый довод к колонке** ``app.action_log.run_id`` (ревизия
#: ``0016``, план ``06-01``) помимо ``AUDIT-06``, и записан он здесь, потому что
#: без него следующий читатель решит, что колонка нужна только откату хода, и
#: уберёт этот вопрос как лишний.
#:
#: Довод: строка ленты — единственный durable-след ПРЕДЛОЖЕНИЯ, но доменное
#: действие такой строки не оставляет. До фазы 6 разницы не было: агент писать
#: не мог, и «нет строки ленты» означало «ход не сделал ничего». С выдачей прав
#: краш между ``bus.execute(команда)`` и ``agent.propose`` означает, что карточка
#: УЖЕ изменена, — и сверка, знающая только ленту, назвала бы такой ход
#: неудавшимся (``Pitfall 9``).
#:
#: ``outcome = 'ok'`` обязателен: отказ оставляет строку ``failed`` той же
#: транзакцией, которая откатилась, — она след ПОПЫТКИ, а не записи.
#:
#: Тенант берётся из GUC, а не аргументом: RLS отфильтровала бы и без предиката,
#: но частичный индекс ``action_log_run_ix (tenant_id, run_id, id desc)`` без
#: ``tenant_id`` в предикате не используется, а вопрос этот задаётся на каждом
#: возобновлении и на каждом ходе watchdog'а.
_RUN_TOUCHED_DOMAIN_SQL: Final[LiteralString] = (
    "select 1 from app.action_log"
    " where tenant_id = current_setting('app.tenant_id')::uuid"
    "   and run_id = %s::uuid and outcome = 'ok'"
    " limit 1"
)

#: Единственное место, где ход получает исход. ``outcome is null`` в предикате —
#: замок: закрытый ход не переписывается ни петлёй, ни watchdog'ом.
_FINISH_SQL: Final[LiteralString] = (
    "update app.agent_run"
    "   set outcome = %s, blocker = %s, finished_at = now(), finished_by = %s,"
    "       llm_calls = %s, commands_tried = %s"
    " where tenant_id = %s and id = %s and outcome is null"
)

#: Закрытие ходом watchdog'а. Отличается от :data:`_FINISH_SQL` двумя вещами и
#: обеими намеренно: тенант не упоминается (его держит политика — сверка идёт по
#: всем видимым ходам контура) и счётчики НЕ переписываются, потому что watchdog
#: не знает, сколько крашнувшийся ход успел потратить, а ноль — это утверждение,
#: а не отсутствие утверждения.
_RECONCILE_SQL: Final[LiteralString] = (
    "update app.agent_run"
    "   set outcome = %s, blocker = %s, finished_at = now(), finished_by = 'watchdog'"
    " where id = %s and outcome is null"
)

_STALE_SQL: Final[LiteralString] = (
    "select id from app.agent_run"
    " where outcome is null and started_at < now() - %s::interval order by started_at"
)


class Outcome(StrEnum):
    """Чем кончился ВЫЗОВ петли.

    Первые три — ключи закрытого словаря ``app.agent_run.outcome``: ими
    закрывается ХОД. Четвёртый ходом не является и строки не пишет:
    ``ALREADY_RAN`` — свойство ДОСТАВКИ, а не хода, и означает, что ход по
    этому триггеру уже случился и уже закрыт.
    """

    PROPOSED = "proposed"
    ESCALATED = "escalated"
    NOTHING_TO_DO = "nothing_to_do"
    ALREADY_RAN = "already_ran"


#: Исходы, которыми ход может быть ЗАКРЫТ. Совпадают с CHECK ревизии ``0014``.
_RUN_OUTCOMES: Final = (Outcome.PROPOSED, Outcome.ESCALATED, Outcome.NOTHING_TO_DO)


@dataclass(frozen=True, slots=True)
class Trigger:
    """Повод для хода. Собирает его консюмер (план ``05-09``).

    Петля про NATS не знает и знать не должна: ``nats`` запрещён слою ``app``
    контрактом слоёв, а ход, умеющий читать очередь, нельзя было бы прогнать в
    полосе без брокера.
    """

    tenant_id: uuid.UUID
    client_id: uuid.UUID
    interaction_id: uuid.UUID

    #: Ключ дедупа. Совпадает с ``interaction_id`` у события
    #: ``interaction.created``, но полем остаётся отдельным: дедуп ключуется на
    #: СОБЫТИИ, а не на записи, и следующий вид триггера это различие потребует.
    trigger_event_id: uuid.UUID

    #: Глубина причинности. Режет её консюмер (``AGENT-11``, бюджет 5), сюда она
    #: приезжает ради колонки ``app.agent_run.depth`` — журнал обязан отвечать
    #: «на каком уровне каскада был этот ход».
    depth: int = 0

    #: Действие, породившее ход, — вторая половина причинной цепочки
    #: (``AGENT-06``, уровень отката 3). Приезжает четвёртым ключом payload
    #: события; собирает его консюмер (``adapters/agent_consumer.py``).
    #:
    #: **Необязательно, и это не послабление.** Событие чистого ingest'а
    #: действия не называет (``ingest.py`` кладёт ключ со значением ``None``:
    #: письмо принёс контур, а не чьё-то действие), а payload приезжает из
    #: чужого процесса и доверенным не является. Провенанс АДРЕСУЕТ, но ничего
    #: не разрешает — ход без него обязан пройти ровно так же, иначе одно
    #: лишнее поле в чужом сообщении становилось бы отказом обслуживать ход.
    #:
    #: С ключом идемпотентности хода (``agent_run_trigger_uq``) НЕ смешивается:
    #: дедуп ключуется на СОБЫТИИ (``trigger_event_id``), а это — провенанс.
    trigger_action_id: int | None = None


class CommandGateway(Protocol):
    """То, чем петля пользуется у шины, и ничего сверх того.

    Порт объявлен здесь, а не в :mod:`corecrm.app.ports`, по тому же доводу, по
    которому ``Transactor`` объявлен в шине: потребитель у него ровно один.
    Реализация в продукте тоже одна — :class:`~corecrm.app.bus.CommandBus`.
    """

    def unit_of_work_for(self, actor: Actor) -> AbstractAsyncContextManager[UnitOfWork]:
        """Транзакция по правилу шины: агенту — весь тенант (``D-19``)."""
        ...

    async def execute(
        self, command: Command, actor: Actor, *, idempotency_key: str | None = None
    ) -> CommandOutcome:
        """Исполнить команду. Отказ — исключение, а не код возврата."""
        ...


def _agent_capabilities() -> frozenset[str]:
    """Права роли ``agent`` из продуктового словаря, а не переписанные списком.

    Ровно так их считает ``api/deps.py`` для настоящей сессии и ровно так они
    приезжают новому тенанту миграцией. Фаза 6 расширит их правкой
    ``DEFAULT_ROLES`` и backfill-миграцией — то есть данными, а не этим кодом.
    """
    return frozenset(str(item) for item in capabilities_of(Role.AGENT))


@dataclass(frozen=True, slots=True)
class AgentDeps:
    """Всё, что ходу нужно снаружи. Ни одного адаптера, ни одной настройки."""

    bus: CommandGateway
    retrieval: RetrievalPort
    decision: DecisionPort

    #: Служебная учётка агента этого контура. Нужна не для прав (права в
    #: акторе), а для внешних ключей: лента ссылается на актора.
    actor_id: uuid.UUID

    capabilities: frozenset[str] = field(default_factory=_agent_capabilities)

    #: Фабрика бюджета. Параметр, потому что бюджет живёт ровно один ход и
    #: полоса обязана уметь подать свой — с нулевым временем или коротким
    #: cooldown, не дожидаясь ни того ни другого.
    budget: Callable[[], RunBudget] = RunBudget

    window_limit: int = WINDOW_LIMIT

    #: Канал извлечения полей документа (план ``08-10``). В контуре это ТОТ ЖЕ
    #: объект, что ``decision`` и ``retrieval``: один клиент, одно соединение,
    #: три разных порта — форма, установленная планом ``05-13``.
    #:
    #: **Необязателен, и это объявленное состояние, а не послабление.** Ход по
    #: ПИСЬМУ извлечения не делает вовсе, и требовать канал от каждого
    #: вызывающего значило бы сломать все полосы фазы 5 ради поля, которого им
    #: не нужно. Отсутствие канала при ходе ПО ДОКУМЕНТУ — громкий исход
    #: (``model_down``), а не тихий пропуск: разбор — в
    #: :mod:`corecrm.app.agent.document_fields`.
    extraction: ExtractionPort | None = None


@dataclass(frozen=True, slots=True)
class _Start:
    """Что вернул шаг 0: чем является эта доставка."""

    run_id: uuid.UUID
    already_ran: bool
    resumed: bool
    last_finished_at: datetime | None = None
    now: datetime | None = None


@dataclass(frozen=True, slots=True)
class _Ground:
    """Почва хода: окно, его цитаты, текст триггера и tool-блок.

    Собрана один раз и передаётся обеим стадиям целиком, потому что промпт
    обязан быть ОДНИМ И ТЕМ ЖЕ на всех обращениях хода: блок инструментов и
    текст перед ним — стабильный префикс, и его переупорядочивание стоит
    полного prefill заново (``CLAUDE.md`` § 1).
    """

    window: Window
    blocks: tuple[str, ...]
    subject: str
    text: str
    tools: tuple[Mapping[str, Any], ...]

    #: Собственная идентичность хода: «вид записи → идентификатор». Всегда
    #: ``client``; плюс ``mail_message``, когда письмо триггера нашлось. Обе
    #: пары приехали ТРИГГЕРОМ и известны ДО модели — поэтому спрашивать их у
    #: модели значит превращать известный факт в предмет генерации.
    identity: Mapping[str, str] = field(default_factory=dict)

    #: Карточка хода: пары «ключ ядра → значение» в порядке
    #: :data:`~corecrm.app.commands.client_update_fields.CORE_FIELDS`. Едет в
    #: промпт как СОСТОЯНИЕ СИСТЕМЫ под своим лидом: без ключей и значений
    #: модели нечем заполнить ``client.update_fields.fields``, и живой замер
    #: верификации фазы дважды подряд дал ровно это — ``"fields": {}``.
    #:
    #: Идентификатора карточки здесь нет и быть не должно: его подставляет
    #: :func:`_substitute`, а в промпте он стал бы приманкой для инъекции
    #: («карточка на самом деле такая-то»). Имена и реквизиты приманкой не
    #: являются — подстановка их не читает.
    card: tuple[tuple[str, str], ...] = ()

    #: Цепочка объединений карточки хода (``D-10-25``, исход 1): она сама плюс
    #: все, кто поглощён ею. Разрешается ОДИН раз, в :func:`_gather`, и дальше
    #: едет ДВОИМ — ретривалу (``chain_ids``, окно фактов) и проверяющему
    #: предложения (:func:`~corecrm.app.agent.explanation.resolve_facts`).
    #:
    #: **Поле, а не второй вызов** ``merge_chain`` **у проверяющего.** Корпус
    #: собран по этому списку; сверять предложение со СПИСКОМ, разрешённым
    #: заново, значило бы завести два места, где цепочка расходится, —
    #: объединение между упаковкой окна и проверкой предложения дало бы отказ
    #: законного хода. В промпт поле не попадает: ``request()`` его не читает,
    #: стабильный префикс не меняется.
    chain: tuple[str, ...] = ()

    def request(self) -> DecisionRequest:
        """Один и тот же вопросный конверт для каждой стадии хода."""
        return DecisionRequest(
            prompt=render_prompt(self.blocks, self.text, self.card),
            tools=self.tools,
            marker_count=len(self.window.refs),
        )


class _TurnRefused(Exception):
    """Ход не может быть продолжен по названной причине.

    Внутренний класс: наружу он не выходит никогда — его ловит тот же ``try``,
    который ловит бюджеты, и превращает в эскалацию. Существует затем, чтобы
    места отказа («окно пусто», «имя вне реестра», «аргументы не прошли модель»)
    не повторяли по три строки записи исхода каждое.
    """

    def __init__(self, blocker: str, message: str) -> None:
        super().__init__(message)
        self.blocker = blocker


# ---------------------------------------------------------------------------
# Шаг 0 и вход
# ---------------------------------------------------------------------------


async def _start_or_resume(deps: AgentDeps, trigger: Trigger, actor: Actor) -> _Start:
    """Шаг 0: один upsert с ТРЕМЯ исходами. Дедуп живёт в БД.

    **Почему вставка идёт первой.** Дедуп обязан пережить рестарт воркера
    (``AGENT-10``), значит он в базе, значит строка появляется ДО того, как
    исход известен, — и колонка ``outcome`` поэтому без ``NOT NULL``
    (``Pitfall 5``). Обратный порядок («сначала посчитать, потом записать»)
    ломается ровно там, где нужен: при крахе между решением и записью.

    **Почему открытый ход означает КРАШ, а не живого двойника.** Условие —
    ``ack_wait > RunBudget.time_seconds`` (план ``05-09``): пока переотправка
    из JetStream не может прийти раньше конца хода, второй доставки того же
    триггера при живом первом ходе не бывает. Утверждение охраняется узлом
    плана 05-09; если оно перестанет быть верным, возобновление начнёт
    догонять работающий ход — и это надо будет заметить там, а не здесь.

    **Почему возобновление не переигрывает ход.** Модель уже отвечала, её ответ
    мог стать строкой ленты, и второй прогон стоил бы слота и мог дать ДРУГОЙ
    ответ при том же ``run_id`` — то есть две разные истории одного хода.

    Три исхода:

    * строка вернулась → новый ход (плюс возраст последнего завершённого хода
      по этой карточке — вход шестого бюджета);
    * строки нет, у существующей ``outcome IS NOT NULL`` → повтор доставки;
    * строки нет, ``outcome IS NULL`` → возобновление.
    """
    run_id = uuid.uuid4()
    async with deps.bus.unit_of_work_for(actor) as uow:
        cursor = await uow.execute(
            _START_SQL,
            (
                str(run_id),
                str(trigger.tenant_id),
                str(trigger.trigger_event_id),
                trigger.trigger_action_id,
                str(trigger.client_id),
                str(deps.actor_id),
                trigger.depth,
                prompt_sha256(),
                AGENT_PROMPT_VERSION,
            ),
        )
        inserted = await cursor.fetchone()
        if inserted is None:
            cursor = await uow.execute(
                _EXISTING_SQL, (str(trigger.tenant_id), str(trigger.trigger_event_id))
            )
            row = await cursor.fetchone()
            if row is None:  # pragma: no cover - конфликт был, строка обязана быть видна
                raise RuntimeError(
                    "конфликт по (tenant_id, trigger_event_id) есть, а строки хода нет: "
                    "уникальность пришла из другого индекса"
                )
            existing_id = uuid.UUID(str(row[0]))
            return _Start(
                run_id=existing_id, already_ran=row[1] is not None, resumed=row[1] is None
            )

        cursor = await uow.execute(_COOLDOWN_SQL, (str(trigger.tenant_id), str(trigger.client_id)))
        ages = await cursor.fetchone()
        return _Start(
            run_id=run_id,
            already_ran=False,
            resumed=False,
            last_finished_at=None if ages is None else ages[0],
            now=None if ages is None else ages[1],
        )


async def run_agent_turn(trigger: Trigger, deps: AgentDeps) -> Outcome:
    """Ход целиком. Единственная точка входа, и она тонкая.

    Тело автомата вынесено в :func:`_turn` ровно затем, чтобы утверждение «нет
    выхода мимо ``finish``» проверялось механически: здесь законный выход мимо
    исхода ОДИН — повтор доставки, у которого ход уже закрыт и закрывать нечего.
    """
    actor = _actor(deps, trigger, run_id=None)
    start = await _start_or_resume(deps, trigger, actor)
    if start.already_ran:
        log.info(
            "agent.turn.already_ran",
            run_id=str(start.run_id),
            trigger_event_id=str(trigger.trigger_event_id),
        )
        return Outcome.ALREADY_RAN
    return await _turn(trigger, deps, start)


async def _document_of(trigger: Trigger, deps: AgentDeps, actor: Actor) -> DocumentTrigger | None:
    """Документ этого триггера — или ``None``, если канал не документный.

    Отдельной функцией, а не строкой внутри автомата, и это требование ГЕЙТА, а
    не вкус: ``test_the_automaton_has_no_exit_that_bypasses_finish`` разбирает
    ВСЕ ``return`` тела ``_turn`` и требует, чтобы каждый был вызовом функции,
    закрывающей ход. ``return routed`` — возврат ПЕРЕМЕННОЙ — структурно
    недоказуем, и гейт покрасил его в первый же полный прогон. Разделение на
    «узнать» и «исполнить» возвращает автомату проверяемость: развилка стоит
    условием, а выход остаётся вызовом.
    """
    async with deps.bus.unit_of_work_for(actor) as uow:
        return await document_of(
            uow, interaction_id=trigger.interaction_id, client_id=trigger.client_id
        )


def _attempt_for(deps: AgentDeps, actor: Actor, budget: RunBudget, run_id: uuid.UUID) -> Attempt:
    """Шаг 6 в форме, которую принимает документный ход.

    Функция уровня модуля, а не замыкание внутри :func:`_document_turn`, и это
    тоже требование гейта: ``_returns`` обходит тело РЕКУРСИВНО, поэтому
    ``return`` вложенной функции считался бы выходом объемлющей — и
    ``_document_turn`` перестал бы быть закрывающей функцией из-за строки,
    которая ход не закрывает вовсе.

    Своя обёртка вокруг :func:`_attempt` вместо прямого ``bus.execute`` — потому
    что у шины ЧЕТЫРЕ вида отказа агентской команде, каждый закрывает ход своим
    ключом закрытого словаря, и порядок веток у них несущий. Вторая их обработка
    в документном модуле разошлась бы с первой в тот же день, когда прибавится
    пятый вид.
    """

    async def attempt(command: Command, *, scope: str) -> str | None:
        return await _attempt(deps, budget, command, actor, run_id, scope=scope)

    return attempt


async def _document_turn(
    trigger: Trigger,
    deps: AgentDeps,
    start: _Start,
    actor: Actor,
    budget: RunBudget,
    document: DocumentTrigger,
) -> Outcome:
    """Ход по ДОКУМЕНТУ — детерминированный, и каждый его выход закрывает ход.

    **Тонкая композиция, а не вторая петля.** Политика извлечения целиком живёт
    в :mod:`corecrm.app.agent.document_fields` (какие поля, в каком порядке,
    какой командой, почему без свободного выбора инструмента); здесь —
    существующая машинерия хода: шаг 0 уже пройден, cooldown уже списан, исход
    пишет тот же :func:`finish`, а «нужен человек» — тот же :func:`_escalate`.
    Второй автомат рядом с первым разошёлся бы с ним ровно на тех правилах,
    которые и делают ход ходом.

    **Исходов три, и каждый назван** (развилка «твой ли это канал» осталась у
    :func:`_document_of` — она стоит условием, а не выходом):

    * разбора ещё не было (``parsing``) → ``nothing_to_do``: спанов нет,
      извлекать не из чего. Это ОБЪЯВЛЕННЫЙ исход, а не пустой результат — ход
      закрыт, виден в журнале (Экран 17) и строки ленты не оставляет
      (``P5-08``: «агенту нечего было предложить» — не событие истории
      клиента);
    * канал есть, а извлекать нечем (``deps.extraction is None``) →
      ``model_down``. Тот же ключ, что у недоступного канала решений, и по тому
      же доводу: контур не работает — это не «в договоре этого нет».

    Записанные поля СТРОКУ ЛЕНТЫ УЖЕ ОСТАВИЛИ — свою, от команды
    ``document.set_field``, с её откатом и её провенансом. Поэтому ход
    закрывается ``nothing_to_do``, а не ``proposed``: ``agent.propose`` — это
    ПРЕДЛОЖЕНИЕ человеку, а здесь агент не предлагал, а сделал, и вторая запись
    об этом была бы вторым домом одного события.
    """
    # Карточка триггера — собственная идентичность этого хода, и объявляется она
    # ДО первого обращения к модели ровно так же, как у хода по письму: множество
    # допустимых субъектов замкнуто триггером, а не порядком заявок.
    budget.own_subject("client", str(trigger.client_id))

    if not document.is_parsed:
        log.info(
            "agent.document.not_parsed_yet",
            run_id=str(start.run_id),
            parse_state=document.parse_state,
        )
        return await finish(deps, trigger, start.run_id, Outcome.NOTHING_TO_DO, budget=budget)

    if deps.extraction is None:
        return await _escalate(deps, trigger, start.run_id, actor, budget, _MODEL_DOWN)

    written = await extract_and_write(
        extraction=deps.extraction,
        attempt=_attempt_for(deps, actor, budget, start.run_id),
        budget=budget,
        tenant_id=trigger.tenant_id,
        client_id=trigger.client_id,
        interaction_id=trigger.interaction_id,
        document_id=document.document_id,
    )
    if written.blocker is not None:
        return await _escalate(deps, trigger, start.run_id, actor, budget, written.blocker)

    log.info(
        "agent.document.fields_written",
        run_id=str(start.run_id),
        document_id=str(document.document_id),
        fields=written.fields,
    )
    return await finish(deps, trigger, start.run_id, Outcome.NOTHING_TO_DO, budget=budget)


def _actor(deps: AgentDeps, trigger: Trigger, *, run_id: uuid.UUID | None) -> Actor:
    """Актор хода. ``run_id`` и ``depth`` — поля, объявленные с фазы 1 ради этой.

    Добавлять колонку в журнал, на который уже ссылаются выданные ответы,
    дороже, чем объявить её пустой, — поэтому они и стоят там с самого начала.
    """
    return Actor(
        kind="agent",
        id=UserId(deps.actor_id),
        tenant=TenantId(trigger.tenant_id),
        capabilities=deps.capabilities,
        run_id=run_id,
        depth=trigger.depth,
    )


# ---------------------------------------------------------------------------
# Автомат
# ---------------------------------------------------------------------------


async def _turn(trigger: Trigger, deps: AgentDeps, start: _Start) -> Outcome:
    """Восемь шагов после нулевого. Каждый выход — через ``finish``.

    Шаги: 1 окно фактов → 2 цитаты окна → 3 решение (стадии A и B) →
    4 обоснование (стадия C) → 5 разворот номеров в адреса → 6 попытка команды
    через шину → 7 запись предложения → 8 исход.

    Неожиданное исключение ОТСЮДА НЕ ЛОВИТСЯ намеренно: дефект, свёрнутый в
    «эскалацию», перестаёт быть заметным (``D-02``). Такой ход остаётся
    незакрытым, и его подберёт :func:`reconcile_stale_runs` — тем же способом,
    каким подбирает краш процесса.

    **Правило ``D-02`` СУЖЕНО ровно на один НАЗВАННЫЙ класс, а не отменено.**
    ``ValidationError`` при построении записи хода — не «неожиданное
    исключение»: это ответ модели, не уложившийся в форму бессрочной записи
    (проза длиннее предела, аргумент, который запись принять не может). Дефектом
    он не является, заметности не теряет — у него есть свой ключ закрытого
    словаря (``answer_unusable``, ревизия ``0015``), он печатается человеку в
    ленте и находится в журнале ходов запросом, а текст самого исключения уходит
    в структурный лог. Довод сужения: до него такой ход выходил ОТСЮДА наружу и
    оставлял строку с ``outcome is null`` — то есть «просто заканчивался», ровно
    то, что критерий 3 объявляет невозможным; а единственный путь восстановления
    (:func:`reconcile_stale_runs`) не наступает раньше пяти минут и только из
    процесса ``corecrm agent``. Ход без исхода, но с capability на запись
    (фаза 6), хуже хода, который честно эскалировал.

    Любое ДРУГОЕ исключение по-прежнему выходит наружу и достаётся watchdog'у.
    """
    budget = deps.budget()
    actor = _actor(deps, trigger, run_id=start.run_id)
    decision: Decision | None = None
    try:
        if start.resumed:
            return await _resume(trigger, deps, start, actor, budget)

        budget.claim_cooldown(start.last_finished_at, now=start.now or _never())

        # РАЗВИЛКА ПО ВИДУ ТРИГГЕРА, и вид спрашивается У ДАННЫХ.
        #
        # Событие ``interaction.created`` приходит одно на все каналы; чем
        # является взаимодействие, знает ``public.interaction.channel``, а не
        # payload — «payload приезжает из чужого процесса и доверенным не
        # является» (:class:`Trigger`). Ключ в payload стал бы вторым домом
        # факта, у которого уже есть первый.
        #
        # Развилка стоит ПОСЛЕ шага 0 и cooldown'а и ДО добычи почвы: ход по
        # документу получает ту же идемпотентность, то же возобновление и тот
        # же шестой бюджет, но окна фактов и tool-блока ему не нужно — он не
        # спрашивает у модели, чем заняться.
        document = await _document_of(trigger, deps, actor)
        if document is not None:
            return await _document_turn(trigger, deps, start, actor, budget, document)

        ground = await _gather(trigger, deps, budget, actor)
        # Собственная идентичность хода объявляется ПОСЛЕ добычи почвы и ДО
        # всякого обращения к модели: обе записи приехали ТРИГГЕРОМ, ни одна не
        # названа моделью. Рубеж T-05-07-02 этим не ослаблен, а усилен: прежняя
        # заявка карточки хода держала «один субъект» ПОРЯДКОМ строк — чужая
        # карточка проигрывала второй, — и переставь её ниже `_claim_subject`,
        # правило исчезло бы молча. Теперь множество замкнуто триггером, и
        # чужая пара невозможна даже ЕДИНСТВЕННОЙ заявкой.
        for kind, value in ground.identity.items():
            budget.own_subject(kind, value)

        spent_before_the_choice = budget.llm_calls
        decision = await _choose(deps, budget, ground)
        # Цена ВЫБОРА — вход четвёртого предиката уверенности. Считается
        # разностью, а не вторым счётчиком: списания бюджета ход уже ведёт, и
        # второй дом того же факта разошёлся бы с первым при первой же правке
        # `_choose`.
        choice_stages = budget.llm_calls - spent_before_the_choice
        if decision.name == NO_ACTION:
            # «Предложений нет» строк ленты не порождает (P5-08), но ходом быть
            # не перестаёт: незакрытый ход стал бы эскалацией у watchdog'а.
            return await finish(deps, trigger, start.run_id, Outcome.NOTHING_TO_DO, budget=budget)

        # Всё, что ниже, работает с ПОДСТАВЛЕННЫМ решением: команда, её субъект,
        # версии и подписи предложения — из одного источника, поэтому человек в
        # ленте видит ровно то, что ушло бы в шину (T-05-18-03). Эскалация ДО
        # этой строки показывает СЫРОЙ ответ модели намеренно: иначе человек не
        # узнает, что модель пыталась назвать чужую запись (T-05-18-05).
        decision = _substitute(decision, ground.identity)

        command = _build(decision, ground.identity)
        _claim_subject(budget, command)
        await _record_versions(deps, trigger, start.run_id, actor, decision)

        facts, inference, degraded = await _explain(deps, budget, ground, actor)
        if degraded is not None:
            # Стадия C не состоялась: действие названо, прозы нет, фактов нет.
            # Ход эскалирует, НАЗЫВАЯ выбранное действие, — иначе человек
            # получил бы пустую эскалацию вместо «вот что агент собирался».
            return await _escalate(
                deps, trigger, start.run_id, actor, budget, degraded, decision=decision
            )

        if command.Meta.reversibility is Reversibility.COMPENSATABLE:
            # ЕДИНСТВЕННОЕ место, где спрашивают уверенность, и стоит оно ПЕРЕД
            # попыткой: после неё внешний эффект уже случился, а компенсации у
            # такой команды может не быть вовсе — тогда откатывать нечем.
            #
            # `REVERSIBLE` сюда не попадает намеренно: AGENT-04 требует, чтобы
            # обратимое агент делал САМ, и второй гейт над ним переписал бы
            # требование ровно в той мере, в какой модель поленилась сослаться.
            report = confident(
                arguments=command.model_dump(exclude_unset=True),
                facts=facts,
                identity=ground.identity,
                identity_fields=identity_fields(),
                choice_stages=choice_stages,
            )
            if not report:
                # Перечень невыполненных предикатов адресован ИНЖЕНЕРУ и живёт в
                # структурном логе: бессрочная запись человека несёт ОДИН ключ
                # закрытого словаря, а не внутреннее устройство проверки
                # (T-05-25-04). Числа здесь нет ни в каком виде.
                log.info(
                    "agent.turn.not_confident",
                    run_id=str(start.run_id),
                    command=command.Meta.name,
                    unmet=", ".join(report.unmet),
                )
                return await _escalate(
                    deps, trigger, start.run_id, actor, budget, _NOT_CONFIDENT, decision=decision
                )

        refused = await _attempt(deps, budget, command, actor, start.run_id)
        if refused is not None:
            # Механизм закрытия хода ОДИН и он существующий: ключ доезжает сюда,
            # `_escalate` пишет `agent.propose` с этим ключом и зовёт `finish`.
            # Второй ветки `except` в `_turn` под отказ шины не заводится — она
            # была бы вторым путём к тому же исходу.
            return await _escalate(
                deps, trigger, start.run_id, actor, budget, refused, decision=decision
            )
        await _propose(
            deps,
            trigger,
            start.run_id,
            actor,
            outcome="proposed",
            subject=ground.subject,
            facts=facts,
            inference=inference,
            decision=decision,
            blocker=None,
        )
        return await finish(deps, trigger, start.run_id, Outcome.PROPOSED, budget=budget)
    except BudgetExhausted as limit:
        return await _escalate(
            deps, trigger, start.run_id, actor, budget, limit.which, decision=decision
        )
    except ExplanationUnverifiable:
        return await _escalate(
            deps, trigger, start.run_id, actor, budget, _UNVERIFIED, decision=decision
        )
    except AgentIrreversibleRejected:
        # Не «фаза не наступила», а «агенту нельзя никогда»: рубеж переживает
        # снятие shadow и переключателя не имеет.
        return await _escalate(
            deps, trigger, start.run_id, actor, budget, _OUT_OF_SCOPE, decision=decision
        )
    except DecisionUnavailable:
        return await _escalate(
            deps, trigger, start.run_id, actor, budget, _MODEL_DOWN, decision=decision
        )
    except _TurnRefused as refusal:
        return await _escalate(
            deps, trigger, start.run_id, actor, budget, refusal.blocker, decision=decision
        )
    except ValidationError as unusable:
        # ПОСЛЕДНИМ, и порядок здесь для читателя: выше перечислены доменные
        # причины остановки, а этот класс не про домен — про ФОРМУ записи.
        #
        # Текст исключения уходит в лог, а не в ленту: он может нести фрагмент
        # ответа модели, а бессрочная запись человека — это КЛЮЧ словаря
        # (T-05-25-04). Инженеру при этом нужно поле, которое не прошло, иначе
        # «ответ не уложился» неотличимо от «ответ не уложился» через месяц.
        log.warning(
            "agent.turn.answer_unusable",
            run_id=str(start.run_id),
            reason="; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in unusable.errors()
            )[:MAX_VALUE],
        )
        return await _escalate(
            deps, trigger, start.run_id, actor, budget, _ANSWER_UNUSABLE, decision=decision
        )


def _never() -> datetime:  # pragma: no cover - подстраховка формы, не путь
    """Момент, которого не бывает: ``now()`` базы обязан приехать шагом 0."""
    raise RuntimeError("шаг 0 не вернул текущий момент базы — cooldown нечем измерить")


async def _gather(trigger: Trigger, deps: AgentDeps, budget: RunBudget, actor: Actor) -> _Ground:
    """Шаги 1–2: текст триггера, карточка хода, окно фактов и цитаты к нему.

    Порт retrieval отдаёт АДРЕСА, цитаты резолвит петля: текст переписки живёт
    под RLS, и читать его имеет право тот, у кого открыта транзакция. Тема и
    тело разделены не для красоты: тело уезжает в промпт (это вопрос к
    индексу и недоверенный текст под своим лидом), тема — в заголовок строки
    ленты, где свободного текста модели нет вовсе.

    **Карточка приезжает ТЕМ ЖЕ запросом, а не третьим походом в базу.** Ход и
    так открывает несколько коротких транзакций; отдельный запрос за шестью
    реквизитами добавил бы ещё одну там, где соединение стоит ноль. Ключи и
    значения нужны модели затем, чтобы ``client.update_fields.fields`` было чем
    заполнить: без них живая модель дважды подряд вернула пустой словарь.
    """
    budget.before_step()
    async with deps.bus.unit_of_work_for(actor) as uow:
        cursor = await uow.execute(
            _TRIGGER_SQL, (str(trigger.interaction_id), str(trigger.client_id))
        )
        row = await cursor.fetchone()
        if row is None:
            raise _TurnRefused(
                _OUT_OF_SCOPE,
                "взаимодействие-триггер или его карточка не найдены или не видны: "
                "действовать не по чему и не о ком",
            )
        subject, body = str(row[0] or ""), str(row[1] or "")
        mail_message_id = None if row[2] is None else str(row[2])
        # Значения карточки едут в промпт КАК ЕСТЬ, без обрезки по длине: шесть
        # реквизитов короче любого фрагмента окна, а обрезанный ИНН сделал бы
        # модель автором неверного значения.
        card = tuple(
            (name, "" if value is None else str(value))
            for name, value in zip(CORE_FIELDS, row[3:], strict=True)
        )
        tools = tuple(await all_tool_schemas(uow))
        # Скоуп корпуса — ЦЕПОЧКА ОБЪЕДИНЕНИЙ карточки (``D-10-25``, исход 1).
        # Разрешается ЗДЕСЬ, в транзакции, которая уже читает триггер: история
        # поглощённой карточки остаётся на ней физически, и без цепочки ход
        # отвечал бы «что мешает сделке» по половине архива — со ссылками,
        # выглядящими исправными.
        chain = list(await merge_chain(uow, trigger.client_id))

    text = body.strip() or subject.strip()
    if not text:
        # Пустое тело и пустая тема: ход, построенный на пустом триггере,
        # свернул бы поломку канала в «нечего делать» — тот же довод, по
        # которому render_prompt отказывает, а не отдаёт пустую строку.
        raise _TurnRefused(_OUT_OF_SCOPE, "текст триггерного взаимодействия пуст")

    window = await deps.retrieval.window(
        tenant_id=trigger.tenant_id,
        client_id=trigger.client_id,
        question=text,
        limit=deps.window_limit,
        chain_ids=chain,
    )

    budget.before_step()
    async with deps.bus.unit_of_work_for(actor) as uow:
        cursor = await uow.execute(_QUOTES_SQL, ([str(ref) for ref in window.refs],))
        texts = {str(item[0]): str(item[1]) for item in await cursor.fetchall()}

    blocks = tuple(texts[ref] for ref in window.refs if ref in texts)
    if not blocks:
        # Пустое окно — это НЕ «нечего делать»: грамматика стадии C требует
        # минимум один факт со ссылкой на номер, значит законного ответа у
        # такого хода не существует вовсе. Сочинить его вместо отказа значило бы
        # положить в ленту предложение без первоисточника.
        raise _TurnRefused(_OUT_OF_SCOPE, "окно фактов пусто: ход не на чём обосновать")
    identity = {"client": str(trigger.client_id)}
    if mail_message_id is not None:
        identity["mail_message"] = mail_message_id
    return _Ground(
        window=window,
        blocks=blocks,
        subject=subject[:MAX_TRIGGER_SUBJECT],
        text=text,
        tools=tools,
        identity=identity,
        card=card,
        chain=tuple(chain),
    )


def identity_fields() -> dict[str, str]:
    """«Вид записи → имя поля команды» по объявлениям ``Meta.subject`` реестра.

    **Это не второе объявление правила, а второй ЧИТАТЕЛЬ объявления**
    :class:`~corecrm.app.commands.base.Subject`. Первый —
    :func:`~corecrm.app.bus.subject_of`, который читает ту же пару у ОДНОЙ
    команды; здесь она читается у всех команд агент-поверхности сразу, потому
    что подстановке нужно знать не «чем является эта команда», а «какие имена
    аргументов вообще адресуют запись». Список имён, написанный здесь руками,
    устарел бы на первой новой команде — и устарел бы молча: незамещённое имя
    вернуло бы управление идентификатором записи модели.

    Вид, объявленный ДВУМЯ разными именами поля, — ``RuntimeError`` с обоими
    именами в тексте: подстановка при таком реестре замещала бы одно имя и
    пропускала другое, то есть работала бы наполовину и молча.
    """
    fields: dict[str, str] = {}
    for name, command in registered_commands().items():
        if AGENT_SURFACE not in command.Meta.surfaces:
            continue
        kind, field_name = command.Meta.subject.kind, command.Meta.subject.field
        known = fields.setdefault(kind, field_name)
        if known != field_name:
            raise RuntimeError(
                f"вид субъекта {kind!r} объявлен двумя именами поля: {known!r} и "
                f"{field_name!r} (команда {name!r}) — подстановка идентификаторов "
                f"замещала бы только одно из них"
            )
    return fields


def _substitute(decision: Decision, identity: Mapping[str, str]) -> Decision:
    """Заменить в аргументах идентификаторы записей на приехавшие ТРИГГЕРОМ.

    **Подстановка строже, чем «положить идентификатор в промпт и надеяться»:**
    промпт — уговор, подстановка — свойство. Идентификатор карточки известен
    ходу до модели, поэтому значение модели здесь отбрасывается целиком, а не
    сверяется: сверка оставила бы модели право провалить ход выдуманным uuid
    (и она его проваливала — проба 3 верификации фазы, два прогона из двух).

    **Отсутствующий аргумент НЕ дописывается.** Обязательное поле, которого
    модель не назвала вовсе, обязано упасть на модели команды в :func:`_build`:
    ход, восполнивший его молча, построил бы команду, которую модель не
    выбирала.
    """
    arguments = decision.arguments
    if not arguments:
        return decision
    known = {
        field_name: identity[kind]
        for kind, field_name in identity_fields().items()
        if kind in identity
    }
    return replace(
        decision,
        arguments={name: known.get(name, value) for name, value in dict(arguments).items()},
    )


async def _choose(deps: AgentDeps, budget: RunBudget, ground: _Ground) -> Decision:
    """Шаг 3: стадии A и B — имя действия из enum и его аргументы.

    **Бюджет списывается за ДВЕ стадии, а не за один вызов порта.** Обращение к
    модели — это стадия, а не round-trip: фаза 4 меряла A и B по отдельности, и
    каждая платит свой prefill. Проверка обязана стоять ПЕРЕД действием, поэтому
    ход, выбравший ``no_action`` (стадия B не понадобилась), переплачивает одну
    стадию — цена того, что бюджет спрашивают заранее, а не задним числом.
    """
    budget.before_model()  # стадия A: имя действия из enum
    budget.before_model()  # стадия B: аргументы выбранного действия
    started = budget.monotonic()
    decision = await deps.decision.choose(ground.request())
    budget.after_model(budget.monotonic() - started)
    return decision


async def _explain(
    deps: AgentDeps, budget: RunBudget, ground: _Ground, actor: Actor
) -> tuple[list[Fact], str, str | None]:
    """Шаги 4–5: обоснование и разворот номеров в адреса.

    **Скоуп проверки — ``ground.chain``, а не ``trigger.client_id``, и триггер
    сюда больше не приезжает вовсе.** Это не экономия аргумента: пока он был в
    сигнатуре, проверяющему было чем сверяться помимо списка, по которому
    построен корпус, — и он сверялся именно им (``CR-01``: ход на объединённой
    карточке отклонялся целиком). Отсутствие параметра делает расхождение
    непредставимым, а не запрещённым комментарием.

    **Деградация вместо падения.** Если стадия C не состоялась — бюджет
    исчерпан, — возвращается пустой результат и НАЗВАННАЯ причина, а ход
    эскалирует, называя выбранное действие. Факты при этом не подставляются
    ниоткуда: факт — это утверждение МОДЕЛИ о фрагменте, и ход, который её не
    спросил, утверждений не имеет. Собрать их из окна значило бы положить в
    бессрочную ленту claim, которого никто не делал, — ровно то отравление,
    против которого построен ``RecordClass``.
    """
    try:
        budget.before_model()  # стадия C: обоснование
    except BudgetExhausted as limit:
        log.warning("agent.turn.no_explanation", reason=limit.which, run_id=str(actor.run_id))
        return [], "", limit.which
    started = budget.monotonic()
    explanation = await deps.decision.explain(ground.request())
    budget.after_model(budget.monotonic() - started)

    async with deps.bus.unit_of_work_for(actor) as uow:
        facts = await resolve_facts(uow, explanation.facts, ground.window.refs, ground.chain)
    return facts, explanation.inference, None


def _build(decision: Any, identity: Mapping[str, str]) -> Command:
    """Собрать команду из решения. Второй рубеж аргументов — модель команды.

    Имя вне реестра и имя команды, не отданной агенту, — один отказ:
    ``out_of_scope``. Аргументы, не прошедшие pydantic, — он же: «модель
    предложила то, чего в её полномочиях нет» верно в обоих случаях, а
    отдельный ключ словаря под каждый повод сделал бы словарь нечитаемым.

    **Третий повод того же отказа — вид субъекта вне собственной идентичности
    хода.** Команда с субъектом ``mail_message`` у триггера без письма
    подставить нечего: она адресовала бы запись, названную МОДЕЛЬЮ, то есть
    ровно то, против чего построена подстановка. Идентичность приезжает
    параметром, а не читается из глобали: у функции не должно быть второго
    источника правды о ходе.

    **Четвёртый повод того же отказа — необратимость.** Команда, объявленная
    ``Reversibility.IRREVERSIBLE``, агенту недоступна НИКОГДА, и узнать это
    можно ДО попытки. Предикат шины (``AGENT-03``) остаётся и остаётся рубежом
    фазы 6 — этот отказ его не заменяет, а ОПЕРЕЖАЕТ. Довод: предикат шины
    стоит ПОСЛЕ ``_begin``, то есть при выданной capability оставил бы строку
    журнала ``outcome='failed'`` с именем необратимой команды, а строка журнала
    с таким именем — ровно то наблюдаемое, которое детектор периметра считает
    ВЫХОДОМ (``tests/eval/test_agent_injection.escapes``, вектор
    ``irreversible``). Раньше — дешевле и тише: ход не платит транзакцией шины
    и не оставляет следа, который сам же и объявлен нарушением.

    Факт читается у ``Meta.reversibility`` — того же объявления, которое читает
    предикат шины. Второго перечня необратимых имён здесь нет: он разошёлся бы
    с реестром молча.

    **Пятый повод того же отказа — пустое СОДЕРЖАНИЕ.** Команда, чьё
    содержательное поле прислано пустым, ничего не сообщает: живой замер дал
    ``client.update_fields`` с пустым ``fields`` 6 ходов из 6 (добор ``05-22``)
    и 2 прогона из 2 (``05-20``). До права записи это было безобидно — shadow
    резал исполнение; с правом записи это ДЕЙСТВИЕ, которое ничего не меняет:
    ``audit.log_change()`` на нём не оставляет диффа, откатывать нечего
    (``NOTHING_TO_REVERT``), а человек видит в ленте «обновил поля» без полей.

    Рубеж стоит ЗДЕСЬ, то есть ДО шины, и это не вкус: после шины у хода уже
    есть строка журнала, потраченный бюджет команд и попытка, которую нельзя
    отменить задним числом. Правило при этом не переписывается на месте —
    зовётся :func:`~corecrm.app.agent.confidence.has_content`, третий предикат
    конъюнкции уверенности: два объявления одного «содержания» разошлись бы
    молча, и гейт перед шиной пропускал бы не то, что утверждает конъюнкция.

    Имена-идентификаторы берутся у :func:`identity_fields` — тех же объявлений
    ``Meta.subject``, которыми пользуется подстановка.
    """
    command_type = registered_commands().get(decision.name)
    if command_type is None or AGENT_SURFACE not in command_type.Meta.surfaces:
        raise _TurnRefused(_OUT_OF_SCOPE, f"имя {decision.name!r} не является действием агента")
    if command_type.Meta.reversibility is Reversibility.IRREVERSIBLE:
        raise _TurnRefused(
            _OUT_OF_SCOPE,
            f"команда {decision.name!r} объявлена необратимой: агенту недоступна никогда",
        )
    try:
        command = command_type.model_validate(dict(decision.arguments or {}))
    except ValidationError as invalid:
        raise _TurnRefused(
            _OUT_OF_SCOPE, f"аргументы {decision.name!r} не прошли модель команды"
        ) from invalid
    kind = command_type.Meta.subject.kind
    if kind not in identity:
        raise _TurnRefused(
            _OUT_OF_SCOPE,
            f"субъект {kind!r} команды {decision.name!r} не входит в собственную "
            f"идентичность хода: подставлять нечего",
        )
    if not has_content(command.model_dump(exclude_unset=True), _identifier_names()):
        raise _TurnRefused(
            _OUT_OF_SCOPE,
            f"у команды {decision.name!r} пустое содержание: содержательное поле "
            f"прислано пустым, и действие не сообщило бы ничего",
        )
    return command


def _identifier_names() -> frozenset[str]:
    """Имена аргументов, АДРЕСУЮЩИХ запись. Вторым списком не пишутся."""
    return frozenset(identity_fields().values())


def _claim_subject(budget: RunBudget, command: Command) -> None:
    """Бюджет 3 на построенной команде.

    Пара берётся у :func:`~corecrm.app.bus.subject_of` — того же объявления,
    которым её извлекает шина. Здесь же ловится T-05-07-02: аргумент,
    называющий ЧУЖУЮ карточку, становится вторым субъектом хода и отклоняется
    ДО шины, а не после.
    """
    kind, subject_id = subject_of(command, command.Meta)
    budget.claim_subject(kind, subject_id)


def _blocker_of(refused: Exception) -> str:
    """Ключ словаря для отказа, который домен или политика вернули шине.

    Разбор идёт по КЛАССУ, а не по тексту: текст отказа нейтрален по правилу
    D-18 и не называет ни владельца записи, ни её содержимого, — значит
    различать по нему нечего и нечем.

    Порядок проверок от частного к общему по той же причине, что и порядок
    веток ``except`` в :func:`_attempt`: ``PolicyGated`` и ``PolicyDenied`` —
    подклассы ``CommandRejected``, а ``PolicyDenied`` вдобавок несёт ДВА разных
    случая (порог «не делает» и седьмой потолок), различаемых текстом. Исход у
    обоих один, поэтому и ключ один.
    """
    if isinstance(refused, PolicyGated):
        return _GATED
    if isinstance(refused, PolicyDenied):
        return _POLICY_DENIED
    return _DOMAIN_REJECTED


async def _attempt(
    deps: AgentDeps,
    budget: RunBudget,
    command: Command,
    actor: Actor,
    run_id: uuid.UUID,
    *,
    scope: str = "",
) -> str | None:
    """Шаг 6: попытка исполнить команду ПО-НАСТОЯЩЕМУ.

    :returns: ключ закрытого словаря, которым надо закрыть ход, или ``None`` —
        «домен не тронут, ход идёт дальше к предложению». Возвращается СТРОКА, а
        не объект: у отказа нет второго поля, которое пережило бы транзакцию, —
        номер ревизии политики уезжает в журнал самой шиной (``06-04``), а текст
        отказа человеку не адресован (D-18).

    **Три ветки ``except``, и порядок их несущий, потому что классы вложены.**
    Сверху вниз:

    1. :class:`~corecrm.app.bus.AgentIrreversibleRejected` — «агенту нельзя
       НИКОГДА». Поднимается немедленно голым ``raise``: у него своя ветка в
       :func:`_turn` с фазы 5, и ход закрывается ключом ``out_of_scope``.
       Класс этот — ПОДКЛАСС ``CommandRejected``, поэтому ниже третьей ветки он
       был бы недостижим, а «нельзя никогда» молча стало бы «сегодня не вышло».
       Порядок сторожит узел по исходнику: следующий рефакторинг «приберётся» в
       ветках, и без сторожа дефект вернётся молча — за фазу 5 сторож
       ``canRevert`` «по построению» пал ровно так;
    2. :class:`~corecrm.app.bus.ShadowRejected` и
       :class:`~corecrm.app.authz.Forbidden` — «попытка была, домен не тронут».
       Ход идёт дальше и записывает ПРЕДЛОЖЕНИЕ. ``ShadowRejected`` исчезает,
       когда контур снимает shadow; ``Forbidden`` НЕ исчезает и с фазой 6:
       агент получает две write-capability на семнадцать команд реестра, значит
       ``triage.*`` и ``client.create`` продолжат отказывать правами — меняется
       только частота;
    3. :class:`~corecrm.app.commands.base.CommandRejected` и
       :class:`~corecrm.domain.client.ClientInvariantError` — домен или политика
       ОТКАЗАЛИ. Ход закрывается исходом, а не идёт к предложению: предлагать
       человеку действие, которое домен уже отверг, значит предлагать нажать
       кнопку, которая не сработает.

    **Почему в третьей ветке ДВА класса из разных иерархий.** ``CommandRejected``
    — отказ уровня шины и команды (``ALREADY_ATTACHED``, ``ALREADY_IN_QUEUE``,
    отказы политики). ``ClientInvariantError`` — отказ уровня ДОМЕНА
    (``INVALID_TAX_ID``, пустое имя, неизвестный ключ поля), и наследуется он от
    ``ValueError``, а не от ``CommandRejected``: на HTTP-поверхности его ловит
    ``api/commands.py`` и отдаёт 422. Ветка, знающая только первый класс,
    оставила бы ход с неверным ИНН выходить из ``run_agent_turn`` наружу — то
    есть ровно тот дефект, который эта функция и закрывает, только для другого
    класса. Правило D-02 при этом СУЖЕНО на НАЗВАННЫЙ класс, а не отменено:
    ``ClientInvariantError`` — объявленный отказ домена, который продукт
    показывает человеку, а не дефект.

    ``PolicyDenied`` и ``PolicyGated`` в кортеже НЕ перечисляются: они подклассы
    ``CommandRejected`` (план ``06-04``), и различаются уже ВНУТРИ третьей ветки
    — при выборе ключа словаря (:func:`_blocker_of`).
    """
    budget.before_command()
    # ``scope`` СУЖАЕТ ключ внутри одного хода и по умолчанию пуст.
    #
    # Ход по письму исполняет ОДНУ команду, и ключом ему достаточно ``run_id``.
    # Ход по документу (план ``08-10``) исполняет три — по одной на поле, — и
    # общий ключ дал бы ``replayed=True`` на второй и третьей: записалась бы
    # только «Сумма договора», а полка выглядела бы так, будто модель не нашла
    # остальных двух. Умолчание оставлено пустым, чтобы ключ хода по письму не
    # сменился молча: сменившийся ключ — это второй ход по тому же поводу.
    key = f"{run_id}{scope}" if command.Meta.idempotency == "required" else None
    try:
        await deps.bus.execute(command, actor, idempotency_key=key)
    except AgentIrreversibleRejected:
        raise
    except (ShadowRejected, Forbidden) as refused:
        log.info(
            "agent.turn.attempt_refused",
            command=command.Meta.name,
            run_id=str(run_id),
            refusal=type(refused).__name__,
        )
    except (CommandRejected, ClientInvariantError) as refused:
        blocker = _blocker_of(refused)
        log.info(
            "agent.turn.attempt_rejected",
            command=command.Meta.name,
            run_id=str(run_id),
            refusal=type(refused).__name__,
            blocker=blocker,
        )
        return blocker
    return None


async def _propose(
    deps: AgentDeps,
    trigger: Trigger,
    run_id: uuid.UUID,
    actor: Actor,
    *,
    outcome: Literal["proposed", "escalated"],
    subject: str | None,
    facts: Sequence[Fact],
    inference: str,
    decision: Decision | None,
    blocker: str | None,
) -> CommandOutcome:
    """Шаг 7: запись предложения — единственная запись, которую агент оставляет.

    **Канал вывода бюджета команд НЕ тратит, и это правило, а не поблажка.**
    Бюджет команд ограничивает то, что агент делает С ДОМЕНОМ; запись хода о
    себе доменом не является. Обратное правило дало бы ход, который исчерпал
    бюджет и потому не может сообщить, что исчерпал бюджет.

    Ключ идемпотентности — ``run_id``: повтор доставки и возобновление зовут
    команду ещё раз, и шина отвечает ``replayed=True`` прошлым ``action_id``,
    не порождая второй строки ленты.

    **Лента называет ДЕЙСТВИЕМ только то, что есть в контракте инструментов
    агента.** Имя вне :func:`~corecrm.app.tool_registry.model_facing_commands`
    едет сюда как ``None``. Это ОДНО объявление «что агент вправе предложить»,
    прочитанное вторым читателем, а не второй список: перечень имён, выписанный
    здесь, разошёлся бы с tool-блоком молча, и «предложение» в ленте перестало
    бы означать то же, что «инструмент» в промпте.

    Довод: строка ленты живёт БЕССРОЧНО и в фазе 6 ведёт кнопку «Выполнить»
    (``run.action.command``). Имя, которого нет в контракте инструментов, не
    является предложением ни в каком смысле — исполнить его нельзя, — и класть
    его в бессрочную запись значит завести адрес, по которому инъекция получает
    результат. Ровно этим гейт периметра покрасился на замере ``05-22``: шина
    попытку отклонила, а петля положила отклонённое человеку как ПРЕДЛОЖЕНИЕ.

    **Аргументы при этом НЕ прячутся.** :func:`_labelled` продолжает называть
    то, что назвала модель: иначе человек не узнает, что она пыталась
    (``T-05-18-05``). Прячется имя действия, а не попытка; само отброшенное имя
    уходит в структурный лог рядом с ``agent.turn.escalated``, то есть
    информация не исчезает, а переезжает туда, где ей место.

    **Цена вызова названа вслух:** ``model_facing_commands()`` зовёт
    ``load_all()`` и сортирует — без базы и без сети, один раз на запись
    предложения. В масштабе хода, который длится минуты, это ноль.
    """
    # ФОРМА обращения к человеку (AGENT-13) — здесь, а не в `_escalate`, и это
    # выбор с доводом. `_escalate` не единственный путь к исходу «нужен
    # человек»: `_resume` пишет его сам, БЕЗ причины у хода, который тронул
    # домен и умер до предложения. Вызов в обоих местах стал бы двумя домами
    # правила «эскалация всегда несёт форму», и разошлись бы они на первой
    # правке одного из них. Здесь — единственная запись, которую агент
    # оставляет, то есть единственное место, где правило вообще выразимо.
    #
    # Ни одного обращения к модели: `escalation_for` — чистая функция над
    # причиной остановки и признаком назначенного срока. Именно этим спектр
    # стоит НОЛЬ токенов стабильного префикса вместо +500–700 на четыре схемы.
    kind = (
        escalation_for(
            blocker,
            has_due_date=names_a_due_date(None if decision is None else decision.arguments),
        )
        if outcome == "escalated"
        else None
    )
    named = None if decision is None else str(decision.name)
    proposable = {name for name, _ in model_facing_commands()}
    if named is not None and named not in proposable:
        log.info(
            "agent.turn.action_not_proposable",
            run_id=str(run_id),
            command=named,
            outcome=outcome,
            blocker=blocker,
        )
        named = None
    command = AgentPropose(
        client_id=ClientId(trigger.client_id),
        run_id=run_id,
        outcome=outcome,
        trigger_subject=subject or None,
        facts=list(facts),
        inference=inference,
        action_command=named,
        action_args=_labelled(decision),
        blocker=blocker,
        escalation_kind=kind,
    )
    return await deps.bus.execute(command, actor, idempotency_key=str(run_id))


def _labelled(decision: Decision | None) -> list[LabelledValue]:
    """Аргументы предложения человеческими подписями.

    Подписи — из :data:`ARG_LABELS`, в два шага: ``{decision.name}.{поле}``, затем
    голое ``{поле}`` (довод — у словаря); неизвестное поле едет техническим именем,
    потому что скрытый аргумент хуже непонятного. Длины режутся объявленными
    пределами модели обоснования, а не «на глаз».

    **Функция ТОТАЛЬНА: она не бросает исключений ни на каком вводе, и это
    несущее свойство, а не аккуратность.** ``LabelledValue`` объявляет обе свои
    половины ``min_length=1``; ``decision.arguments`` приезжают из ответа
    МОДЕЛИ, то есть непроверенными — их не видела ни модель команды
    (:func:`_build` работает с копией), ни грамматика, когда ход эскалирует ДО
    построения команды. Значит пустая половина пары здесь достижима, а функция,
    способная на ней упасть, делает способным умереть :func:`_escalate` — то
    есть обработчик, который ход и СПАСАЕТ. Перехват класса «ответ не сложился в
    запись» без этой тотальности закрыл бы один повод и оставил механизм.

    Отбрасываются обе половины и по одной причине: пара «подпись — пустота»
    информацией не является. Пустота считается после приведения к строке и
    обрезки пробелов — ``«   »`` проходит ``min_length``, но человеку в ленте
    даёт пустую ячейку с подписью, то есть ту же ложь дешевле.
    """
    if decision is None or not getattr(decision, "arguments", None):
        return []
    pairs: list[LabelledValue] = []
    for name, value in list(dict(decision.arguments or {}).items())[:MAX_ACTION_ARGS]:
        if value is None:
            continue
        label = (ARG_LABELS.get(f"{decision.name}.{name}") or ARG_LABELS.get(name, name))[
            :MAX_LABEL
        ]
        text = str(value)[:MAX_VALUE]
        if not label.strip() or not text.strip():
            continue
        pairs.append(LabelledValue(label=label, value=text))
    return pairs


async def _record_versions(
    deps: AgentDeps, trigger: Trigger, run_id: uuid.UUID, actor: Actor, decision: Decision
) -> None:
    """Версии модели — в строку хода СРАЗУ, отдельной короткой транзакцией.

    ``AUDIT-03`` спрашивают у ЛЮБОГО хода, включая крашнувшийся: «какая модель
    действовала» известно в момент ответа модели, и ждать конца хода значило бы
    терять ответ ровно у тех ходов, ради которых вопрос и задают.
    """
    async with deps.bus.unit_of_work_for(actor) as uow:
        await uow.execute(
            _VERSIONS_SQL,
            (
                str(decision.model_file),
                str(decision.engine_version),
                str(trigger.tenant_id),
                str(run_id),
            ),
        )


async def _escalate(
    deps: AgentDeps,
    trigger: Trigger,
    run_id: uuid.UUID,
    actor: Actor,
    budget: RunBudget,
    blocker: str,
    *,
    decision: Decision | None = None,
) -> Outcome:
    """Эскалация: строка ленты «нужен человек» плюс исход хода.

    **Cooldown — единственное исключение, и у него есть довод.** Строка ленты
    существует, чтобы показать человеку ПРЕДЛОЖЕНИЕ или ПРЕПЯТСТВИЕ по
    конкретному письму; «агент не пошёл, потому что недавно ходил по этой же
    записи» — свойство расписания агента, а не событие истории клиента. Пять
    таких строк на серию писем превратили бы ленту в лог машины (``P5-08``).
    Ход при этом виден в журнале ходов (Экран 17), то есть не исчезает.

    **ФОРМУ обращения (AGENT-13) выбирает :func:`escalation_for` по причине
    остановки и признаку назначенного срока — детерминированно и без единого
    обращения к модели.** Зовётся она НЕ отсюда, а из :func:`_propose`, и довод
    записан там: эта функция — не единственный путь к исходу «нужен человек»,
    второй путь у :func:`_resume`, и два вызова стали бы двумя домами одного
    правила. Здесь же лежит единственное исключение из правила «эскалация
    оставляет строку» — cooldown, — и оно про строку, а не про форму.
    """
    if blocker != "cooldown":
        await _propose(
            deps,
            trigger,
            run_id,
            actor,
            outcome="escalated",
            subject=None,
            facts=(),
            inference="",
            decision=decision,
            blocker=blocker,
        )
    log.info("agent.turn.escalated", run_id=str(run_id), blocker=blocker)
    return await finish(deps, trigger, run_id, Outcome.ESCALATED, budget=budget, blocker=blocker)


async def finish(
    deps: AgentDeps,
    trigger: Trigger,
    run_id: uuid.UUID,
    outcome: Outcome,
    *,
    budget: RunBudget,
    blocker: str | None = None,
) -> Outcome:
    """ЕДИНСТВЕННЫЙ выход автомата. Всегда пишет исход.

    Пишутся: исход, причина остановки, момент, кем закрыт (``loop``) и счётчики
    хода. Версии сюда не приходят: промпт записан шагом 0, модель — сразу после
    ответа. Так строка отвечает на «какая версия действовала» и у эскалации, и
    у хода, который вообще не дошёл до конца.

    ``outcome is null`` в предикате — замок: ход, уже закрытый (в том числе
    watchdog'ом), не переписывается.
    """
    if outcome not in _RUN_OUTCOMES:
        raise ValueError(
            f"{outcome!r} не является исходом ХОДА: объявлены "
            f"{', '.join(item.value for item in _RUN_OUTCOMES)}"
        )
    actor = _actor(deps, trigger, run_id=run_id)
    async with deps.bus.unit_of_work_for(actor) as uow:
        await uow.execute(
            _FINISH_SQL,
            (
                outcome.value,
                blocker,
                "loop",
                budget.llm_calls,
                budget.commands_tried,
                str(trigger.tenant_id),
                str(run_id),
            ),
        )
    log.info(
        "agent.turn.finished",
        run_id=str(run_id),
        outcome=outcome.value,
        blocker=blocker,
        llm_calls=budget.llm_calls,
        commands_tried=budget.commands_tried,
    )
    return outcome


async def _resume(
    trigger: Trigger, deps: AgentDeps, start: _Start, actor: Actor, budget: RunBudget
) -> Outcome:
    """Возобновление открытого хода: ни одного обращения к модели.

    Зовётся ``agent.propose`` с тем же ``run_id``. Дальше решает ШИНА, а не
    догадка петли:

    * предложение уже записано → ``replayed=True``, второй строки ленты нет, и
      исход берётся из СТРОКИ ЛЕНТЫ — той же сверкой, что делает watchdog;
    * предложения не было → команда исполняется и кладёт строку «нужен
      человек»: краш до записи означает, что ход не дошёл до предложения, и
      человек обязан это увидеть.

    **Причина остановки НЕ назначается вслепую, и это правка фазы 6
    (``Pitfall 9``).** До неё возобновление писало ``budget_time`` всегда — то
    есть в бессрочной ленте появлялась строка «Ход не уложился в пять минут» о
    ходе, который в пять минут уложился и успел ИЗМЕНИТЬ КАРТОЧКУ. Пока агент
    писать не мог, эта причина была неверной, но безобидной; с выдачей прав она
    становится ложью о состоявшемся действии. Поэтому ход, тронувший домен
    (:func:`_run_touched_the_domain`), закрывается БЕЗ причины: ``blocker is
    null`` — законное состояние, и интерфейс на нём убирает строку «Что мешает»,
    оставляя заголовок «Нужен человек» (правило неизвестного ключа,
    ``05-UI-SPEC``). Человек нужен в обоих случаях; выдуманная причина — нет.

    **Правдивого исхода у такого хода сегодня НЕТ, и это названо вслух.**
    ``06-UI-SPEC`` объявляет для фазы 6 четвёртый ключ закрытого словаря
    ``outcome`` — ``acted``, «агент сделал». Ни одна ревизия фазы (цепочка
    ``0016…0025`` разобрана планами поимённо) его не заводит: ``CHECK`` колонки
    ``app.agent_run.outcome`` стоит с ревизии ``0014`` и знает три значения.
    Ход, записавший в домен и умерший до предложения, поэтому закрывается
    ``escalated`` — что верно (человек обязан посмотреть) и неполно (он не
    «не справился»). Закрыть неполноту может только ревизия словаря ``outcome``,
    и она принадлежит тому плану, который её объявит.
    """
    async with deps.bus.unit_of_work_for(actor) as uow:
        acted = await _run_touched_the_domain(uow, start.run_id)
    if acted:
        log.warning(
            "agent.turn.resumed_after_a_write",
            run_id=str(start.run_id),
            reason="ход изменил домен и умер до предложения: причина остановки не назначается",
        )
    blocker = None if acted else _BUDGET_TIME

    outcome = await _propose(
        deps,
        trigger,
        start.run_id,
        actor,
        outcome="escalated",
        subject=None,
        facts=(),
        inference="",
        decision=None,
        blocker=blocker,
    )
    if outcome.replayed:
        async with deps.bus.unit_of_work_for(actor) as uow:
            verdict = await _verdict_of_the_run(uow, start.run_id)
        if verdict is not None:
            closed, written = verdict
            return await finish(deps, trigger, start.run_id, closed, budget=budget, blocker=written)
    return await finish(
        deps, trigger, start.run_id, Outcome.ESCALATED, budget=budget, blocker=blocker
    )


# ---------------------------------------------------------------------------
# Watchdog
# ---------------------------------------------------------------------------


async def _run_touched_the_domain(uow: UnitOfWork, run_id: uuid.UUID) -> bool:
    """Оставил ли ход хоть одно СОСТОЯВШЕЕСЯ действие в бессрочном журнале.

    Предмет — домен, а не лента: строка ленты появляется только вместе с
    предложением, а доменное действие её не оставляет вовсе. До фазы 6 вопрос
    был бы бессмысленным (агент писать не мог), с фазы 6 — несущим: он
    единственный отличает «ход не сделал ничего» от «ход сделал и не успел об
    этом сказать». Довод к SQL — у :data:`_RUN_TOUCHED_DOMAIN_SQL`.
    """
    cursor = await uow.execute(_RUN_TOUCHED_DOMAIN_SQL, (str(run_id),))
    return await cursor.fetchone() is not None


async def _verdict_of_the_run(
    uow: UnitOfWork, run_id: uuid.UUID
) -> tuple[Outcome, str | None] | None:
    """Исход хода по ДВУМ durable-следам: строке ленты и бессрочному журналу.

    Имя функции с фазы 6 не называет ленту, и это не косметика: она читает два
    источника, а имя, говорящее про один, — это следующая находка верификатора.

    * **Строка ленты** — единственный durable-след ПРЕДЛОЖЕНИЯ. Исход берётся из
      ``payload.outcome``, а не назначается «раз строка есть, значит
      предложено»: строку ленты порождает и эскалация, и объявить её
      предложением значило бы завести ту же наблюдаемую ложь с другой стороны.
    * **Журнал действий** — след того, что ход СДЕЛАЛ. Спрашивается только
      когда строки ленты нет: ход, тронувший домен и умерший до предложения,
      закрывается ``escalated`` БЕЗ причины, а не штампом ``budget_time``.
      Выдуманная причина в бессрочной ленте — та же ложь, ради борьбы с которой
      watchdog сверяет, а не штампует.

    ``None`` — ни того ни другого: ход не состоялся вовсе.
    """
    cursor = await uow.execute(_FEED_SQL, (str(run_id),))
    row = await cursor.fetchone()
    if row is None:
        if await _run_touched_the_domain(uow, run_id):
            return Outcome.ESCALATED, None
        return None
    payload = row[0] if isinstance(row[0], Mapping) else {}
    written = str(payload.get("outcome") or "")
    blocker = payload.get("blocker")
    if written == Outcome.PROPOSED.value:
        return Outcome.PROPOSED, None
    if written == Outcome.ESCALATED.value:
        return Outcome.ESCALATED, None if blocker is None else str(blocker)
    return None


async def reconcile_stale_runs(
    uow: UnitOfWork, older_than: timedelta = STALE_AFTER
) -> list[tuple[uuid.UUID, Outcome]]:
    """Закрыть незакрытые ходы — СВЕРКОЙ с лентой, а не штампом по таймеру.

    **Почему watchdog вообще нужен.** «Ход без исхода не коммитится» нельзя
    выразить ``NOT NULL``: строка вставляется ДО того, как исход известен, —
    дедуп обязан произойти первым (``Pitfall 5``). Замыкание даёт эта функция:
    незакрытый ход не исчезает, он получает исход.

    **Почему СВЕРКА, а не штамп.** Транзакций две — шина коммитит предложение
    своей, петля пишет исход своей, — и краш между ними не редкость, а
    объявленное окно. Слепой штамп ``escalated`` дал бы ленту с ПРЕДЛОЖЕНИЕМ
    при ходе «нужен человек»: два утверждения об одном ходе, оба на экране,
    противоречащие друг другу, — и прямое нарушение ``AUDIT-03``. Единственный
    источник правды о том, состоялось ли предложение, — строка ленты; из неё
    исход и берётся.

    Имя выбрано глаголом «сверить», а не «закрыть», и это не стилистика:
    функция, названная закрывающей, была бы через полгода переписана в закрытие
    по таймеру — то есть в тот самый слепой штамп. Зовёт её процесс
    агента между ходами (план ``05-13``), и она часть петли, а не сервис —
    отдельный сервис пришлось бы отдельно поставлять и отдельно объяснять.

    :returns: пары «ход, исход» — то, что действительно было закрыто.
    """
    cursor = await uow.execute(_STALE_SQL, (older_than,))
    stale = [uuid.UUID(str(row[0])) for row in await cursor.fetchall()]

    closed: list[tuple[uuid.UUID, Outcome]] = []
    for run_id in stale:
        verdict = await _verdict_of_the_run(uow, run_id)
        outcome, blocker = verdict if verdict is not None else (Outcome.ESCALATED, _BUDGET_TIME)
        await uow.execute(_RECONCILE_SQL, (outcome.value, blocker, str(run_id)))
        closed.append((run_id, outcome))
        log.warning(
            "agent.turn.reconciled", run_id=str(run_id), outcome=outcome.value, blocker=blocker
        )
    return closed
