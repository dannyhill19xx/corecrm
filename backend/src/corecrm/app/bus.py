"""Шина команд — единственный путь записи в CRM.

Восемь шагов, строго по диаграмме ``01-RESEARCH § System Architecture``, без
перестановок:

1. **права** — ``require_capability`` до открытия транзакции. Отказ не оставляет
   ни строки в домене, ни строки в журнале: проверка, стоящая после начала
   действия, порождала бы журнал попыток;
1½. **форма вызова на поверхности агента** (:class:`AgentSurfaceFieldMissing`) —
   поля, объявленные :attr:`~corecrm.app.commands.base.CommandMeta.agent_required`,
   обязательны актору-агенту и необязательны человеку. Шаг стоит ВПЛОТНУЮ за
   первым и по той же причине: команда без поля, которое стоит в ``required``
   показанной агенту tool-схемы, — это не попытка действия, а неверный вызов, и
   следа попытки после него быть не должно. Отличие от трёх рубежей шага 4¼
   названо в объявлении ``agent_required`` дословно. Там же и зеркало
   (:class:`AgentSurfaceFieldForbidden`, план ``12.2-07``): поля
   :attr:`~corecrm.app.commands.base.CommandMeta.agent_omitted` в схеме агента
   НЕТ, и непустое значение от актора-агента — тот же промах мимо схемы;
2. **идемпотентность** — команда с ``idempotency = "required"`` без ключа
   отвергается здесь же;
3. **транзакция** — ``unit_of_work(actor)``, единственный способ получить
   соединение;
3½. **вердикт политики тенанта** (:func:`~corecrm.app.policy.policy_verdict`)
   — ДО ``begin_action``, потому что его номер обязан попасть в строку журнала
   при INSERT: append-only-триггер разрешает менять только ``outcome``,
   ``finished_at`` и ``undone_by``. Шаг вставлен планом ``06-05`` и стоит там,
   где раньше ничего не было;
4. **``app.begin_action``** — строка журнала ``outcome='started'`` и установка
   ``app.action_id``. Номер действия назначает база, а не приложение: INSERT на
   ``app.action_log`` прикладной роли не выдан;
4¼. **три рубежа актора-агента** (:class:`AgentIrreversibleRejected`,
   :class:`ShadowRejected`, :class:`~corecrm.app.policy.PolicyDenied` /
   :class:`~corecrm.app.policy.PolicyGated`) — внутри транзакции и до
   обработчика, поэтому отказ попадает в журнал строкой ``outcome='failed'``.
   Шаг вставлен планом ``05-04`` и расширен планом ``06-05``; перестановкой он
   не является — он стоит там, где раньше ничего не было. Рубежа три, потому
   что они снимаются по-разному: необратимость — никогда, shadow —
   конфигурацией ПРОЦЕССА, политика — данными ТЕНАНТА. Композиция второго с
   третьим объявлена логическим И, а не выведена читателем;
4½. **объявленная авторизация** (:func:`apply_declared_authorization`) — та
   половина права, которую ``capability`` не выражает. Шаг вставлен планом
   ``01-23`` и НЕ является перестановкой: он стоит там, где раньше ничего не
   было, между открытой транзакцией (хук читает состояние записи под политиками
   актора) и обработчиком (обработчик уже пишет). Шаг 1 остаётся первым и
   по-прежнему до транзакции;
5. **обработчик** — домен: инварианты, запись;
6. **outbox и лента** — событие и ровно одна строка ``public.history_event``,
   в **той же** транзакции, что доменное изменение;
7. **исход** — ``outcome='ok'``, ``finished_at``;
8. **COMMIT**.

**Шина — единственный писатель ленты.** Обработчик возвращает
:class:`~corecrm.app.commands.base.FeedFacts` и не знает ни про ``action_id``, ни
про актора, ни про имя команды — то есть физически не может написать вторую
строку об одном действии. Правило задано контрактом команды (план 01-03) и
проверяется AST-сканом ``test_no_handler_writes_the_feed_directly``.

**Почему здесь нет ``import psycopg``.** Контракт ``import-linter`` «Домен и
приложение не импортируют инфраструктуру» запрещает слою ``app`` даже упоминать
драйвер. Поэтому нарушение уникальности опознаётся по ``SQLSTATE`` через
``getattr``, а не ``except psycopg.errors.UniqueViolation``. Это не обход
контракта, а его смысл: шина работает с любой реализацией порта
:class:`Transactor`, и SQLSTATE — часть стандарта SQL, а не драйвера.

**Почему модуля ``adapters/db/repositories/actions.py`` не существует.** Два
одновременно действующих контракта ``import-linter`` не оставляют ему места, и
это проверено экспериментом, а не выведено: слою ``app`` запрещено импортировать
``adapters`` (импорт снизу вверх), а ``corecrm.api`` запрещено доходить до
``corecrm.adapters.db.repositories`` **транзитивно** — подсаженная цепочка
``api → app → adapters.db.repositories`` роняет оба контракта с печатью всего
пути. Тот же вывод сделал план ``01-07`` для чтения. SQL журнала живёт здесь, и
это к тому же делает утверждение «шина — единственный писатель» видимым: все
пишущие запросы лежат в одном файле.

**Текст причины отказа в журнал не пишется.** Изменяемых колонок у
``app.action_log`` ровно три (``outcome``, ``finished_at``, ``undone_by``), и это
проверяется BEFORE-триггером. Четвёртую заводить нельзя не только поэтому: текст
исключения — это ровно тот носитель, в котором в бессрочный журнал приезжает
пользовательский ввод и содержимое строк (``T-01-08-07``). Причина уходит в
``structlog`` вместе с ``action_id``, по которому её и находят.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Final, Literal, LiteralString, Protocol

from pydantic import BaseModel, ConfigDict

from corecrm.app.authz import require_capability
from corecrm.app.commands import (
    COMMAND_REGISTRY,
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    load_all,
)
from corecrm.app.commands.base import (
    AGENT_OUTPUT_COMMANDS,
    FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS,
    FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS,
    CommandContractError,
    CommandRejected,
)
from corecrm.app.documents.storage import DocumentStore
from corecrm.app.failures import (
    CONTOUR_DELETED_LINE,
    Failure,
    contour_deleted,
    record_failure,
    refused_dependency,
)
from corecrm.app.imports.reader import ImportRowReader
from corecrm.app.outbox import publish
from corecrm.app.policy import (
    RATE_EXHAUSTED,
    PolicyDenied,
    PolicyGated,
    policy_verdict,
    rate_exhausted,
)
from corecrm.app.ports import MailGateway, PasswordHasher, UnitOfWork
from corecrm.app.tool_registry import AGENT_SURFACE
from corecrm.domain.access import VisibilityScope, capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ActionId
from corecrm.logging import get_logger
from corecrm.settings import agent_shadow_enabled

__all__ = [
    "REDACTED",
    "SENSITIVE_KEYS",
    "AgentIrreversibleRejected",
    "AgentSurfaceFieldForbidden",
    "AgentSurfaceFieldMissing",
    "AuthorizationRequest",
    "CommandBus",
    "CommandContext",
    "CommandOutcome",
    "CommandRejected",
    "IdempotencyKeyMissing",
    "IdempotencyKeyNotAccepted",
    "ShadowRejected",
    "SubjectNotFound",
    "Transactor",
    "agent_omitted_present",
    "agent_required_missing",
    "apply_declared_authorization",
    "constraint_name_of",
    "handler_for",
    "handles",
    "redact",
    "registered_commands",
    "subject_of",
]

log = get_logger("corecrm.bus")

#: SQLSTATE нарушения уникальности. Часть стандарта SQL, а не деталь драйвера —
#: см. докстроку модуля о том, почему здесь нет ``import psycopg``.
UNIQUE_VIOLATION: Final = "23505"

#: Компонент реестра здоровья, которым шина подписывает отказ в журнале контура
#: (план ``11-09``), — по ВИДУ актора, то есть по поверхности, с которой пришла
#: команда.
#:
#: **Запись ОДНА, и две другие отсутствуют намеренно.** Актор-агент — это процесс
#: агента (сервис ``agent``, ключ ``agent``): его ходы и его дайджест. Человеку
#: отказ отвечен САМОЙ поверхностью — ответом ``api`` на его запрос, — и в лог он
#: не прячется; ключа ``api`` в реестре нет. Системный актор общий у нескольких
#: проходов (приём почты, онбординг, сид, CLI), и шина не знает, какой из них
#: перед ней: подписать строку наугад значило бы показать отказ не на том
#: компоненте. Их отказы остаются в логе процесса — граница, а не пропуск.
_FAILURE_COMPONENT_OF: Final[Mapping[str, str]] = {"agent": "agent"}

#: Чем заменяется значение чувствительного ключа в ``action_log.params``.
REDACTED: Final = "«скрыто»"

#: Ключи, значения которых в бессрочный журнал не попадают никогда. Список
#: намеренно шире, чем поля команд фазы 1: ``params`` — это то, что прислал
#: вызывающий, включая агента, а не то, что мы объявили.
#:
#: ``logo`` — не секрет, а ОБЪЁМ (план ``12-09``): байты логотипа до 256 КБ легли бы в
#: бессрочный журнал вторым экземпляром при каждой смене темы. Адрес байтов журнал
#: хранит рядом — вычисляемым полем ``logo_sha256`` команды ``tenant.set_theme``.
SENSITIVE_KEYS: Final = frozenset(
    {
        "logo",
        "password",
        "password_hash",
        "token",
        "token_hash",
        "secret",
        "api_key",
        "access_token",
        "refresh_token",
        "authorization",
        "otp",
        "private_key",
    }
)


class IdempotencyKeyMissing(CommandRejected):
    """Команда объявила ``idempotency = "required"``, а ключ не пришёл."""


class IdempotencyKeyNotAccepted(CommandRejected):
    """Команда объявила ``idempotency = "none"``, а ключ пришёл."""


class SubjectNotFound(CommandRejected):
    """Записи, к которой относится действие, нет — или её не видно.

    Разница между «нет» и «не видно» наружу не выходит и не может выйти: RLS
    отфильтровывает чужую строку до того, как её увидит запрос (D-18, правило 4).
    """


class AgentSurfaceFieldMissing(CommandRejected):
    """Агент собрал команду без поля, обязательного на ЕГО поверхности.

    Вторая половина :attr:`~corecrm.app.commands.base.CommandMeta.agent_required`
    — первая дописывает те же имена в ``required`` tool-схемы. Схема и рубеж
    читают ОДНО множество: перечень «что обязательно агенту», написанный в двух
    местах, разошёлся бы молча и выглядел бы как работающий продукт — модель
    предлагает ход, шина принимает, провенанс пуст.

    **Отдельный класс, а не** ``CommandRejected`` **общего вида**, по той же
    причине, по которой отдельны :class:`ShadowRejected` и
    :class:`AgentIrreversibleRejected`: петля хода обязана уметь отличить
    «действие запрещено» от «вызов собран неверно» — второе означает, что
    модель предложила аргументы мимо показанной ей схемы, и это дефект
    грамматики, а не решение политики.

    **Отказ приходит ДО транзакции и не оставляет строки журнала.** Довод
    целиком — в объявлении ``agent_required``; коротко: строка ``action_log`` с
    пустым полем провенанса — это ровно то, чего не должно быть в журнале, и
    гейт ``tests/boundary/test_deal_move_provenance.py`` утверждает её
    отсутствие для переносов ЛЮБОГО исхода.
    """


class AgentSurfaceFieldForbidden(CommandRejected):
    """Агент подал поле, которого на ЕГО поверхности нет (план ``12.2-07``).

    Зеркало :class:`AgentSurfaceFieldMissing`, и вторая половина
    :attr:`~corecrm.app.commands.base.CommandMeta.agent_omitted`: первая убирает те же
    имена из tool-схемы агента. Место, форма и довод — те же: отказ ДО транзакции, без
    строки журнала, отдельным классом — петля хода отличает «вызов собран мимо схемы»
    (дефект грамматики) от «действие запрещено» (решение политики).

    **Текст называет поле СЛОВАМИ, а не машинным именем** — первым предложением его
    описания в модели команды: строка отказа читается в журнале шины и в CLI, а
    машинное имя наружу не выходит (формулировка — ``12.2-07-SUMMARY.md``).
    """


class ShadowRejected(CommandRejected):
    """Гейт фазы: агент предлагает, но не исполняет.

    В shadow агенту не исполняется ни одна команда, которую он способен
    ВЫБРАТЬ, — то есть ни одна agent-поверхностная, кроме его собственного
    канала вывода (:data:`~corecrm.app.commands.base.AGENT_OUTPUT_COMMANDS`).
    Предикат ключуется на ``surfaces``, а не на списке имён: множество
    agent-поверхностных команд — это ровно то, что видит модель в
    ``all_tool_schemas``, поэтому утверждение проверяемо и не может разъехаться
    с реальностью. Список имён устарел бы на первой новой команде.

    **Снимается фазой 6 конфигурацией, а не правкой петли** — и именно поэтому
    это отдельный класс, а не ``CommandRejected`` общего вида: петля агента
    ловит его и записывает предложение, а
    :class:`AgentIrreversibleRejected` означает совсем другое и остаётся.
    """


class AgentIrreversibleRejected(CommandRejected):
    """Постоянная граница: необратимое агенту нельзя никогда.

    Основание отказа — объявленная
    :class:`~corecrm.app.commands.base.Reversibility` команды, а не список
    имён и не набор прав: и то и другое правится данными, а обратимость
    объявляет автор команды в её декларации, и гейт
    ``register()`` («объявил agent-поверхность ⇒ объявил обратимость») делает
    это объявление обязательным.

    **Фазу 6 переживает.** Снятие shadow не снимает этого отказа, и
    переключателя у него нет: «этого агенту нельзя никогда» не бывает
    временным. Один класс исключения на два рубежа сделал бы их
    неразличимыми — в тестах, в логе и в фазе 6, где один снимается, а второй
    остаётся.
    """


class Transactor(Protocol):
    """То, что умеет открыть транзакцию с уже поставленным тенант-контекстом.

    Порт объявлен здесь, а не в :mod:`corecrm.app.ports`, потому что потребитель
    у него ровно один — эта шина. Реализация в фазе 1 тоже одна:
    ``corecrm.adapters.db.uow.Database``; соответствие проверяет ``mypy`` в месте
    сборки (``corecrm.api.commands``), а не комментарий здесь.
    """

    def unit_of_work(
        self, actor: Actor, /, *, visibility_scope: VisibilityScope = "user"
    ) -> AbstractAsyncContextManager[UnitOfWork]:
        """Открыть транзакцию от имени актора.

        ``visibility_scope`` — только именованный и только с умолчанием
        ``"user"``, ровно как в реализации: расширение видимости до тенанта
        обязано быть видно в месте вызова СЛОВОМ, а не позицией аргумента.
        Порт принимает его планом ``05-04`` (D-19, второй носитель): выбор
        делает шина по виду актора, и делает его в одном месте — см.
        :meth:`CommandBus._uow`.
        """
        ...


@dataclass(frozen=True, slots=True)
class CommandContext:
    """Всё, что обработчик получает от шины и ничего сверх того.

    ``action_id`` даётся для сведения (его же поставила база в
    ``app.action_id``), но написать строку ленты обработчику всё равно нечем:
    ни актора-писателя, ни имени команды в его распоряжении нет.

    ``documents`` — порт хранилища байтов документа (план 08-03), тем же
    механизмом и по тому же доводу, что ``mail``. ``imports`` — порт чтения
    файла импорта (план 10-16), третий по тому же механизму. ``passwords`` —
    порт хеша пароля (план 11-07), четвёртый по тому же механизму.

    ``mail`` — порт исходящей почты (план 03-10, механизм «порт в ctx»):
    слою ``app`` адаптеры недоступны по контракту слоёв, поэтому внешний
    эффект команды ``email.send`` приезжает объявленным портом от поверхности,
    которая адаптеры видит законно. ``None`` — поверхность почту не возит
    (откат, тесты шины): команда, которой порт нужен, обязана отказать громко,
    а не слать письмо в ``localhost`` по умолчанию.
    """

    actor: Actor
    action_id: ActionId
    uow: UnitOfWork
    mail: MailGateway | None = None

    #: Порт хранилища байтов документа (план 08-03, тот же механизм «порт в
    #: ctx»). Команде ``document.attach`` он нужен на ОДИН вопрос: лежат ли в
    #: контуре байты с таким хэшем. ``None`` — поверхность хранилище не возит
    #: (откат, тесты шины): команда, которой порт нужен, обязана отказать
    #: громко, а не завести запись истории у документа, которого нет.
    documents: DocumentStore | None = None

    #: Порт чтения файла импорта (план 10-16, тот же механизм «порт в ctx»).
    #: Команде ``import.apply`` он нужен на ОДИН вопрос: что именно говорит
    #: файл, который человек загрузил и предпросмотр которого он применяет.
    #: Строка ``app.import_batch`` значений файла не хранит и хранить не будет
    #: — это таблица заказчика целиком (довод в ``app/imports/reader.py``).
    #: ``None`` — поверхность читатель не возит (откат, тесты шины): команда,
    #: которой порт нужен, обязана отказать ГРОМКО, а не завести пустой импорт.
    imports: ImportRowReader | None = None

    #: Порт хеша пароля (план 11-07, тот же механизм «порт в ctx»). Команде
    #: ``user.create`` он нужен на ОДИН вопрос: какой строкой хеша лечь паролю в
    #: ``app.app_user``. ``None`` — поверхность хешер не возит (откат, агент,
    #: тесты шины): команда, которой порт нужен, обязана отказать ГРОМКО, а не
    #: завести человека без пароля или с открытым паролем в колонке хеша.
    passwords: PasswordHasher | None = None


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """Всё, что объявленная авторизация знает о вызове, — и ничего сверх того.

    **Асимметрия между** :attr:`command` **и** :attr:`writes` **несущая, и она
    записывается словом, а не прячется.** Намерение на прямом пути — это сама
    команда; на обратном её не существует, есть образ из журнала. Сделать вид,
    что это один объект, можно двумя способами, и оба хуже: пересобирать команду
    из журнала (второй источник правды о том, что было) либо заставить шину
    знать таблицы и колонки каждой команды (то самое знание команды внутри
    шины, от которого контракт и защищает).
    """

    #: Запись, над которой действуют. На обратном пути — субъект откатываемого
    #: действия, а не субъект самого отката: они совпадают по построению
    #: (``action_revert`` сверяет их до вызова).
    subject_id: uuid.UUID

    #: Откуда пришёл вызов. Хук вправе отвечать разным ТЕКСТОМ отказа: на прямом
    #: пути значение выбрал человек, на обратном — журнал.
    direction: Literal["forward", "revert"]

    #: Прямой путь отдаёт саму команду, откат — ``None``.
    command: Command | None

    #: Что обратный дифф собирается записать, по таблицам:
    #: ``{"public.client": {"responsible_user_id": ...}}``. На прямом пути пусто.
    writes: Mapping[str, Mapping[str, Any]]

    #: Номер откатываемого действия. ``None`` на прямом пути.
    reverting_action_id: int | None


async def apply_declared_authorization(
    ctx: CommandContext, meta: type[CommandMeta], request: AuthorizationRequest
) -> None:
    """Прогнать объявленную авторизацию команды — единственная точка вызова.

    Обе поверхности (шина и ``action.revert``) зовут ЭТУ функцию, а не хук
    напрямую: две точки вызова — это два места, где вызов можно удалить, и
    удаление одного из них выглядело бы как упрощение.

    ``meta.authorize is None`` означает «право сводится к capability целиком» —
    утверждение автора команды, а не умолчание (см. контракт декларации).
    """
    hook = meta.authorize
    if hook is None:
        return
    await hook(ctx, request)


#: Обработчик команды: домен внутри, :class:`FeedFacts` наружу.
#:
#: ``None`` означает «это действие не оставляет строки в ленте» и допустимо
#: ровно в одном случае — субъект перестаёт быть видимым (``client.delete``).
type Handler = Callable[[Any, CommandContext], Awaitable[FeedFacts | None]]

_HANDLERS: Final[dict[str, Handler]] = {}


def handles[CommandT: Command](command: type[CommandT]) -> Callable[[Handler], Handler]:
    """Объявить функцию обработчиком команды.

    Регистрация по ``Meta.name``, то есть по тому же имени, под которым команда
    видна агенту и записана в журнале. Две реализации одного имени — падающий
    импорт, а не «побеждает последняя»: иначе журнал говорил бы об одном
    обработчике, а исполнялся бы другой.
    """

    def register_handler(function: Handler) -> Handler:
        name = command.Meta.name
        existing = _HANDLERS.get(name)
        if existing is not None and existing is not function:
            raise TypeError(
                f"у команды {name!r} уже есть обработчик "
                f"{existing.__module__}.{existing.__qualname__}"
            )
        _HANDLERS[name] = function
        return function

    return register_handler


def handler_for(name: str) -> Handler:
    """Обработчик команды. Импортирует модули команд, если их ещё не загружали."""
    if name not in _HANDLERS:
        load_all()
    try:
        return _HANDLERS[name]
    except KeyError as missing:
        raise LookupError(
            f"у команды {name!r} нет обработчика. Команда, зарегистрированная без "
            "обработчика, — это объявленный путь записи, который никуда не ведёт."
        ) from missing


def redact(value: object) -> Any:
    """Заменить значения чувствительных ключей на :data:`REDACTED`, рекурсивно.

    Обход рекурсивный по той же причине, по которой рекурсивен поиск
    ``tenant_id`` в декларации команды: вложенный словарь протекает точно так
    же, а заметить его труднее.
    """
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if str(key).lower() in SENSITIVE_KEYS else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    return value


class CommandOutcome(BaseModel):
    """Что шина сообщает вызывающему. Тело ответа ``POST /api/commands/{name}``.

    ``action_id`` отдаётся наружу намеренно: это единственный способ для UI
    предложить «Откатить» (план 01-14) и для агента — сослаться на собственный
    ход. Номер действия не является секретом: он ничего не говорит о записях,
    которых спрашивающий не видит.
    """

    model_config = ConfigDict(frozen=True)

    action_id: int

    #: ``started`` возможен только у повтора: первый вызов ещё выполняется.
    outcome: Literal["ok", "failed", "started"]

    #: ``True`` — вернулся исход прошлой доставки, новое действие не создавалось.
    replayed: bool


# ---------------------------------------------------------------------------
# SQL. Весь пишущий SQL журнала, ленты и исхода — в одном месте.
# ---------------------------------------------------------------------------

_BEGIN_ACTION_SQL: Final[LiteralString] = (
    "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)"
)

#: Седьмой слот контекста — версия политики, по которой действие проходит.
#:
#: **Ставится ЗДЕСЬ, а не в ``_SET_CONTEXT_SQL`` адаптера, и это следствие, а не
#: вкус.** Остальные шесть слотов известны в момент открытия транзакции; этот —
#: нет: чтобы его узнать, надо СПРОСИТЬ политику тенанта, а спросить её можно
#: только внутри уже открытой транзакции, где стоит ``app.tenant_id`` и
#: действует RLS. Второе место постановки контекста поэтому неизбежно, и
#: докстрока ``adapters/db/uow.py`` переписана вместе с этой строкой.
#:
#: **И ставится ДО ``app.begin_action``.** BEFORE-триггер ``app.action_log``
#: разрешает менять ровно три колонки (``outcome``, ``finished_at``,
#: ``undone_by``), и ``policy_revision`` среди них нет — дописать её после
#: вставки физически нельзя. Значит решение обязано быть принято раньше строки.
_POLICY_REVISION_SQL: Final[LiteralString] = "select set_config('app.policy_revision', %s, true)"

_FINISH_ACTION_SQL: Final[LiteralString] = (
    "update app.action_log set outcome = %s, finished_at = now() where id = %s"
)

_REPLAY_SQL: Final[LiteralString] = (
    "select id, outcome from app.action_log"
    " where command = %s and idempotency_key = %s order by id limit 1"
)

#: Единственное место в проекте, где пишется строка ленты истории.
#:
#: **``source_id`` появился здесь планом ``08-07`` и закрыл ``D-08-08``.** До
#: него колонок было тринадцать, и адреса среди них не было вовсе: строку ленты
#: для команд пишет шина, а три канальных писателя (две вставки почты и одна
#: мессенджера) свой ``source_id`` заполняли. Следствие — обе выборки провенанса
#: (``history_feed._SPAN_SQL`` и ``_FACT_SPANS_SQL``) разрешают фрагмент через
#: запись ленты (``e.source_id = s.source_id``), и у документа, приехавшего
#: ``document.attach``, соединение не срабатывало никогда.
#:
#: Дописать адрес позже ``UPDATE``'ом нельзя: ``source_id`` лежит внутри
#: защищённого образа строки append-only-триггера ревизии ``0003``. Только на
#: INSERT — то есть только отсюда.
_FEED_SQL: Final[LiteralString] = (
    "insert into public.history_event"
    " (id, tenant_id, client_id, occurred_at, source_kind, source_id, action_id,"
    "  actor_kind, actor_id, record_class, title, body, tool, payload)"
    " values (%s, %s, %s, now(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)"
)


def _is_unique_violation(error: BaseException) -> bool:
    """Нарушение уникального индекса — по SQLSTATE, а не по классу исключения."""
    return getattr(error, "sqlstate", None) == UNIQUE_VIOLATION


def _agent_domain_action(actor: Actor, meta: type[CommandMeta]) -> bool:
    """Действие агента ПО ДОМЕНУ — то, к чему применимы shadow и политика.

    Условие объявлено ОДИН раз, потому что читателей у него два (предикат
    shadow и предикат политики), а правило одно. Две копии разошлись бы на
    первой же команде, которую добавят в белый список канала вывода, — и
    разошлись бы молча: обе ветки остались бы синтаксически верными.

    Три сомножителя и все три нужны:

    * ``actor.kind == "agent"`` — человек ни shadow, ни политике не подчинён;
    * ``AGENT_SURFACE in meta.surfaces`` — команда, которой агент не видит в
      tool-блоке, выбрана им быть не может (``agent.policy_set``: агент не
      выписывает себе прав);
    * ``meta.name not in AGENT_OUTPUT_COMMANDS`` — канал вывода хода (K-6) не
      действие по домену, а способ ЗАПИСАТЬ предложение. Гейт на нём отнял бы у
      человека саму возможность узнать, что агент предлагал.
    """
    return (
        actor.kind == "agent"
        and AGENT_SURFACE in meta.surfaces
        and meta.name not in AGENT_OUTPUT_COMMANDS
    )


def agent_required_missing(command: Command, meta: type[CommandMeta]) -> tuple[str, ...]:
    """Объявленные агенту обязательными поля, которых команда НЕ НЕСЁТ.

    Чистая функция и публичное имя — потому что читателей у неё двое и оба
    обязаны видеть одно: шаг 1½ :meth:`CommandBus.execute` и узел границы
    ``tests/boundary/test_deal_move_surfaces.py``, который сверяет рубеж с
    ``required`` tool-схемы в ОДНОМ месте. Узел, повторивший условие своими
    словами, доказывал бы собственную копию.

    ``is None`` — единственный признак «не подано»: поля этого множества
    объявлены необязательными в модели, а необязательность у нас выражается
    ``| None`` с умолчанием ``None`` (уплощение союзов, ``tool_registry``).
    Порядок — по полям модели, тот же, что в ``required`` схемы: отказ,
    перечисляющий поля не в том порядке, читается как отказ про другое.
    """
    declared = meta.agent_required
    if not declared:
        return ()
    return tuple(
        name
        for name in type(command).model_fields
        if name in declared and getattr(command, name, None) is None
    )


def agent_omitted_present(command: Command, meta: type[CommandMeta]) -> tuple[str, ...]:
    """Запрещённые агенту поля, которые команда НЕСЁТ непустыми (план ``12.2-07``).

    Зеркало :func:`agent_required_missing`, и по тем же причинам чистая функция и
    публичное имя: читателей двое — шаг 1½ :meth:`CommandBus.execute` и узел границы
    ``tests/boundary/test_agent_omitted_fields.py``. ``is None`` — единственный признак
    «не подано»: такие поля необязательны в модели (иначе ``register`` их не принял бы).
    Порядок — по полям модели.
    """
    declared = meta.agent_omitted
    if not declared:
        return ()
    return tuple(
        name
        for name in type(command).model_fields
        if name in declared and getattr(command, name, None) is not None
    )


def _in_words(command: Command, names: tuple[str, ...]) -> str:
    """Поля словами — первым предложением их описания в модели команды, иначе «поле»."""
    fields = type(command).model_fields
    words = []
    for name in names:
        description = (fields[name].description or "").strip()
        sentence = description.split(". ", 1)[0].rstrip(".")
        words.append(f"«{sentence}»" if sentence else "поле")
    return ", ".join(words)


class _Replayed(Exception):
    """Внутренний сигнал: ключ идемпотентности уже использован.

    Исключение — единственный способ выйти из ``async with`` так, чтобы
    транзакция откатилась: нарушение уникальности уже сделало её непригодной, и
    читать прошлый исход придётся новой транзакцией.
    """


class CommandBus:
    """Один экземпляр на процесс. Состояния не имеет, кроме источника транзакций."""

    def __init__(
        self,
        transactor: Transactor,
        *,
        mail: MailGateway | None = None,
        documents: DocumentStore | None = None,
        imports: ImportRowReader | None = None,
        passwords: PasswordHasher | None = None,
    ) -> None:
        self._transactor = transactor
        # Порты — от поверхности к обработчику, транзитом: шина их не вызывает и
        # не знает, какой команде какой из них нужен.
        self._mail = mail
        self._documents = documents
        self._imports = imports
        self._passwords = passwords

    def _uow(self, actor: Actor) -> AbstractAsyncContextManager[UnitOfWork]:
        """Транзакция шины: агенту — весь тенант, всем остальным — своё поддерево.

        **Единственное место шины, расширяющее видимость до тенанта, и это
        переобъявленная граница D-19.** Прецедент — план ``03-06``:
        ``cli._ingest_uow`` пересёк ту же границу ПИСЬМЕННО, переписав оба
        механических гейта носителей в той же правке, а не унаследовав их
        молчание. Второй носитель обязан пройти тем же путём — не молчанием и
        не третьим способом.

        **Почему агенту нужен весь тенант.** Учётка агента (ревизия ``0014``)
        не стоит в дереве подчинения: ``manager_id = None``, поддерева нет.
        В scope ``user`` предикат ``app.can_see`` отдаёт для неё ноль строк —
        агент не увидел бы ни одного факта, по которому мог бы рассуждать, а
        запись собственного предложения в ленту упёрлась бы в
        RESTRICTIVE-политику видимости. D-19 (ревизия ``0005``) называет агента
        прямым текстом: «агент и сборка индекса видят весь тенант».

        **Почему хелпер, а не три места вызова.** Транзакцию шина открывает
        трижды (прогон, чтение прошлого исхода, запись неудачи), и три вхождения
        были бы формально разрешены механическим гейтом, который считает
        носителей и вхождения. По существу это были бы три места, где правило
        можно изменить, — то есть ровно то, от чего гейт защищает.

        Оба гейта переписаны в правке, которой появился этот хелпер:
        ``tests/boundary/test_layering.py::_TENANT_SCOPE_CALL_SITES`` и
        ``tests/integration/test_rls.py::test_tenant_visibility_is_widened_only_by_declared_carriers``.
        """
        if actor.kind == "agent":
            return self._transactor.unit_of_work(actor, visibility_scope="tenant")
        return self._transactor.unit_of_work(actor)

    def unit_of_work_for(self, actor: Actor) -> AbstractAsyncContextManager[UnitOfWork]:
        """Транзакция для актора ПО ПРАВИЛУ ШИНЫ — то же, что она открывает себе.

        Существует ради петли хода (план ``05-07``). Петле нужна СВОЯ
        транзакция: шина открывает свою внутри :meth:`_run` и внешней не
        принимает — и принимать не должна, иначе «шина владеет своей
        транзакцией» перестаёт быть правилом. Но правило ВИДИМОСТИ у петли
        обязано быть тем же самым, иначе агент, читающий факты, и агент,
        пишущий предложение, видели бы разные множества строк.

        **Метод делегирует, а не повторяет.** Второе объявление правила стало бы
        третьим носителем D-19 — с переписыванием обоих механических гейтов и с
        местом, где правило можно изменить наполовину. Расширение видимости
        по-прежнему написано ровно в двух местах на весь ``src`` — ``cli.py`` и
        :meth:`_uow`, — и гейт носителей считает их по исходнику, поэтому даже
        упоминание аргумента литералом в этой докстроке было бы нарушением.
        """
        return self._uow(actor)

    async def execute(
        self, command: Command, actor: Actor, *, idempotency_key: str | None = None
    ) -> CommandOutcome:
        """Выполнить команду. Восемь шагов, порядок — см. докстроку модуля."""
        meta = command.Meta
        require_capability(actor, capability(meta.capability), command=meta.name)

        # **Шаг 1½ — форма вызова на поверхности агента.** Стоит здесь, а не в
        # `_run`, и это решение: ниже начинается транзакция, а за ней — строка
        # журнала. Поле, стоящее в `required` показанной агенту tool-схемы, не
        # может отсутствовать в честно собранном вызове; вызов без него — не
        # попытка действия, а промах мимо схемы, и след такой попытки в
        # бессрочном журнале был бы строкой с ПУСТЫМ полем провенанса.
        #
        # У человека этого рубежа нет по построению: множество пусто у всех
        # команд, кроме объявивших расхождение, и предикат ключуется на
        # `actor.kind`, а не на имени команды.
        if actor.kind == "agent":
            missing = agent_required_missing(command, meta)
            if missing:
                raise AgentSurfaceFieldMissing(
                    f"{meta.name}: агент обязан подать {list(missing)} — эти поля стоят "
                    f"в required его tool-схемы, и действие без них не собирается"
                )
            # Зеркало (план `12.2-07`): поле, которого в схеме агента НЕТ, подано непустым —
            # тот же промах мимо схемы, то же место, без строки журнала.
            present = agent_omitted_present(command, meta)
            if present:
                raise AgentSurfaceFieldForbidden(
                    f"агенту не дано {_in_words(command, present)}: это выбирает человек, "
                    f"и в схеме инструмента агента такого поля нет"
                )

        key = _checked_key(meta, idempotency_key)
        params = redact(command.model_dump(mode="json"))
        subject_kind, subject_id = subject_of(command, meta)

        try:
            return await self._run(command, actor, meta, params, subject_kind, subject_id, key)
        except _Replayed:
            return await self._previous_outcome(actor, meta, key)
        except Exception as failure:
            if contour_deleted(failure):
                # Транзакция удалённого контура отказала на входе (ревизия ``0054``,
                # ``D-12.1-21``): объявленным отказом, а не текстом драйвера. Строку
                # ``failed`` писать некуда — вторая транзакция контура откажет тем же.
                log.warning(
                    "command.contour_deleted", command=meta.name, tenant_id=str(actor.tenant)
                )
                raise CommandRejected(CONTOUR_DELETED_LINE) from failure
            await self._record_failure(actor, meta, params, subject_kind, subject_id, failure)
            raise

    async def _run(
        self,
        command: Command,
        actor: Actor,
        meta: type[CommandMeta],
        params: Any,
        subject_kind: str,
        subject_id: str,
        key: str | None,
    ) -> CommandOutcome:
        async with self._uow(actor) as uow:
            # **Шаг 3½ — вердикт политики читается ДО `_begin`, а применяется
            # ПОСЛЕ.** Форма продиктована append-only-триггером журнала, а не
            # удобством: менять строку после вставки разрешено ровно в трёх
            # колонках (`outcome`, `finished_at`, `undone_by`), и
            # `policy_revision` среди них нет. Дописать версию потом нельзя ⇒
            # решение обязано быть принято раньше, чем строка появится. Это
            # единственная форма, при которой действие честно несёт версию, по
            # которой прошло.
            #
            # Спрашивается вердикт ТОЛЬКО у агентских доменных действий: у
            # человека версии политики не бывает (приписать её значило бы
            # соврать в бессрочном журнале), а у канала вывода её не бывает
            # потому, что он политикой не проходил. Заодно человек не платит за
            # предикат лишним запросом на каждой команде.
            verdict = (
                await policy_verdict(uow, actor, meta)
                if _agent_domain_action(actor, meta)
                else None
            )
            if verdict is not None and verdict.revision is not None:
                await uow.execute(_POLICY_REVISION_SQL, (str(verdict.revision),))

            try:
                action_id = await _begin(uow, meta, params, subject_kind, subject_id, key)
            except Exception as conflict:
                if _is_unique_violation(conflict):
                    raise _Replayed from conflict
                raise

            # **Шаги 4.4, 4.45 и 4.47 — ТРИ рубежа актора-агента, и все три
            # разной природы.** Стоят после `_begin` и до объявленной
            # авторизации: внутри транзакции, значит отказ уходит в
            # `_record_failure` и оставляет строку журнала `outcome='failed'` —
            # след попытки, а не тишина.
            #
            # Порядок — `IRREVERSIBLE → SHADOW → POLICY`, и он не случаен:
            #
            # 1. **необратимое** отклоняется ПЕРВЫМ, чтобы в логе и в тесте было
            #    видно, что оно было бы отклонено и при снятом shadow, и при
            #    политике «делает сам». Если действие необратимо, политика к
            #    нему отношения не имеет ни при какой настройке;
            # 2. **shadow** — переменная ПРОЦЕССА (`CORECRM_AGENT_SHADOW`), то
            #    есть рубеж контура. Он единственный из трёх НЕ зависит от
            #    данных БД — единственный, который переживёт ошибочную миграцию
            #    политики, поэтому он не удалён, а обобщён;
            # 3. **политика** — данные ТЕНАНТА. Композиция со вторым объявлена
            #    логическим И: shadow ON ведёт себя как deny-all независимо от
            #    политики (`06-CONTEXT`, Pitfall 10). Два скоупа путать нельзя —
            #    процесс и тенант правятся разными людьми в разное время.
            #
            # **Порядок срабатывания В БОЮ обратный тому, что читается здесь, и
            # это не дефект.** `require_capability` стоит в `execute` ДО `try` и
            # до этой транзакции, а у роли `agent` (ревизия 0014) нет ни одной
            # write-capability — значит настоящая попытка агента отклоняется
            # ПРАВАМИ и до этих строк не доходит вовсе (строки журнала от неё
            # тоже не остаётся: проверка стоит раньше `begin_action`, и след
            # хода живёт в `app.agent_run`). Эти предикаты существуют затем,
            # что (а) отказ не должен зависеть от набора прав, который правится
            # данными, и (б) волна 4, выдав права, обязана получить рубежи, уже
            # доказанные срывом, а не написанные в тот же день, когда агент
            # впервые получает право записи. Порядок снятия в фазе 6 — сначала
            # права (волна 4), а shadow и политика остаются: право записи без
            # них не выдаётся вовсе.
            #
            # **Окно между волнами 3 и 4 названо вслух.** `PolicyDenied` и
            # `PolicyGated` поднимаются отсюда с волны 3, а перехват в петле хода
            # приезжает волной 4 (план `06-06`). При `CORECRM_AGENT_SHADOW=0` в
            # этом промежутке ход вышел бы из `run_agent_turn` наружу с
            # `outcome is null`. Путь узкий — умолчание shadow «включён», и
            # предикат shadow стоит РАНЬШЕ политики, — а узлы, снимающие shadow,
            # ходят на шину НАПРЯМУЮ, а не через петлю, то есть окно ими не
            # воспроизводится. Записаны обе половины намеренно: без первой
            # следующий читатель решит, что окна нет, без второй — что перехват
            # забыт.
            #
            # Мёртвым этот код не является: узлы `test_agent_shadow.py` ходят
            # сюда актором-агентом, У КОТОРОГО capability ЕСТЬ, — то есть ровно
            # тем актором, каким станет продуктовый агент волны 4.
            if actor.kind == "agent" and meta.reversibility is Reversibility.IRREVERSIBLE:
                raise AgentIrreversibleRejected(
                    f"{meta.name}: необратимое действие агенту недоступно"
                )
            if agent_shadow_enabled() and _agent_domain_action(actor, meta):
                raise ShadowRejected(
                    f"{meta.name}: shadow-режим — агент предлагает, но не исполняет"
                )
            # Тексты отказов нейтральны и не называют ни владельца записи, ни её
            # содержимого (правило D-18): причина уходит в `structlog` вместе с
            # `action_id`, по которому её и находят.
            if verdict is not None:
                if verdict.mode == "deny":
                    raise PolicyDenied(
                        f"{meta.name}: тенант не разрешил агенту это действие",
                        revision=verdict.revision,
                    )
                if verdict.mode == "gate":
                    raise PolicyGated(
                        f"{meta.name}: действие требует решения человека",
                        revision=verdict.revision,
                    )
                # **Шаг 4.48 — седьмой потолок (AGENT-16), и он стоит ПОСЛЕ
                # порога намеренно.** Если тенант действие запретил, «слишком
                # часто» — не та причина, которую надо назвать человеку; плюс
                # запрещённое действие не платит за лишний запрос счёта.
                #
                # Считается потолок ПОСЛЕ `_begin`, а не вместе с вердиктом, и
                # это отличие от ревизии, а не забывчивость: число в строку
                # журнала не уезжает, значит у него нет причины предшествовать
                # INSERT. Собственная строка `outcome='started'` в счёт не
                # попадает — считаются только `ok`.
                if await rate_exhausted(uow, actor):
                    raise PolicyDenied(f"{meta.name}: {RATE_EXHAUSTED}", revision=verdict.revision)

            ctx = CommandContext(
                actor,
                action_id,
                uow,
                mail=self._mail,
                documents=self._documents,
                imports=self._imports,
                passwords=self._passwords,
            )

            # **Шаг 4.5 — объявленная авторизация, ДО обработчика и внутри
            # транзакции.** Хук читает состояние записи под политиками актора,
            # значит транзакция ему нужна открытая; а стоять он обязан раньше
            # обработчика, потому что обработчик уже пишет. Прямой и обратный
            # путь зовут одну функцию — иначе откат снова разойдётся с командой
            # (`01-REVIEW § CR-01`).
            await apply_declared_authorization(
                ctx,
                meta,
                AuthorizationRequest(
                    subject_id=uuid.UUID(subject_id),
                    direction="forward",
                    command=command,
                    writes={},
                    reverting_action_id=None,
                ),
            )

            facts = await handler_for(meta.name)(command, ctx)

            await publish(
                uow,
                tenant=actor.tenant,
                subject=meta.name,
                payload={
                    "action_id": int(action_id),
                    "command": meta.name,
                    "subject_kind": subject_kind,
                    "subject_id": subject_id,
                    "actor_kind": actor.kind,
                    "actor_id": str(actor.id),
                },
            )
            if facts is not None and meta.subject.kind == "client":
                await _write_feed(uow, actor, meta, action_id, subject_id, facts)

            await uow.execute(_FINISH_ACTION_SQL, ("ok", int(action_id)))
            return CommandOutcome(action_id=int(action_id), outcome="ok", replayed=False)

    async def _previous_outcome(
        self, actor: Actor, meta: type[CommandMeta], key: str | None
    ) -> CommandOutcome:
        """Исход первой доставки. Второго действия не создаётся."""
        async with self._uow(actor) as uow:
            cursor = await uow.execute(_REPLAY_SQL, (meta.name, key))
            row = await cursor.fetchone()

        if row is None:
            # Уникальность нарушена, а строки нет: значит конфликт был не по
            # ключу идемпотентности. Молчать нельзя — это дефект, а не повтор.
            raise LookupError(
                f"повтор команды {meta.name!r} не нашёл прошлого действия по ключу "
                "идемпотентности: конфликт уникальности пришёл из другого индекса"
            )

        log.info("command.replayed", command=meta.name, action_id=int(row[0]))
        # `model_validate`, а не конструктор: исход приезжает из базы строкой, и
        # сузить её до Literal обязана проверка, а не приведение типа. Значение
        # `started` здесь законно — первая доставка ещё выполняется.
        return CommandOutcome.model_validate(
            {"action_id": int(row[0]), "outcome": str(row[1]), "replayed": True}
        )

    async def _record_failure(
        self,
        actor: Actor,
        meta: type[CommandMeta],
        params: Any,
        subject_kind: str,
        subject_id: str,
        failure: BaseException,
    ) -> None:
        """Записать неудачное действие ОТДЕЛЬНОЙ короткой транзакцией.

        Строка, заведённая внутри упавшей транзакции, откатывается вместе с ней,
        поэтому «дописать outcome» нечему — журналу нужна новая строка.

        **Ключ идемпотентности за неудачей не закрепляется** (передаётся
        ``NULL``): иначе повторная доставка того же сообщения вернула бы
        «уже было, и было неудачно» и починить ничего было бы нельзя. Неудачная
        попытка — это факт для журнала, а не результат для вызывающего.

        **Отказ политики приносит СВОЮ ревизию с собой, и перечитать её здесь
        нельзя.** Строка отказа обязана отвечать на вопрос «какое правило не
        дало», и для отказа этот вопрос интереснее, чем для успеха: «почему
        агенту не разрешили» — первое, что спросит человек, глядя на ленту.
        Первая транзакция, где стоял ``SET LOCAL app.policy_revision``,
        откатилась вместе с исключением, а второй запрос к политике мог бы
        застать её уже другой — и строка назвала бы ревизию, которая ничего не
        запрещала. Поэтому номер едет НА ИСКЛЮЧЕНИИ (:class:`PolicyRefusal`), а
        не вычисляется заново: носитель, пересекающий границу транзакций, —
        только оно.

        Классы перечислены ЯВНЫМ кортежем, а не ловится общая база: база
        существует ради номера, и один ``except`` на оба отказа стёр бы разницу
        между «нельзя» и «спроси человека» ровно там, где она наблюдаема.

        **Отказ ЗАВИСИМОСТИ ложится ещё и строкой журнала контура** (план
        ``11-09``, OPS-06) — в ТУ ЖЕ транзакцию, что строка ``outcome='failed'``,
        поэтому число строк журнала контура по этому отказу равно числу строк
        журнала действий по построению: замеренный случай фазы 6 — ``digest.send``
        против недоступного SMTP, 21 строка, — даёт 21 строку журнала контура и
        ОДНУ группу на экране (``11-10``). Пишется не каждый ``failed``, и это
        решение: отказ ПО ПРАВИЛУ (shadow, политика тенанта, домен, права) — это
        контур, который РАБОТАЕТ, его исход читается в ходе и в ленте, и в
        режиме shadow по умолчанию он давал бы строку «ошибки» на каждую попытку
        агента. Неожиданный отказ (не по правилу и не зависимости) поднимается
        из :meth:`execute` дальше как есть, и строку журнала кладёт его
        вызывающий-потребитель (``agent_consumer``): записать её и здесь значило
        бы дать одному отказу две строки. Пишет шина ровно то, что развернуть
        может только она, — :func:`~corecrm.app.failures.refused_dependency`.
        Ничего, кроме записи, ветка не меняет: ключ идемпотентности по-прежнему
        не закрепляется, повторы не ограничиваются.
        """
        refused_by = failure.revision if isinstance(failure, (PolicyDenied, PolicyGated)) else None
        contour = _contour_failure_of(actor, failure)
        try:
            async with self._uow(actor) as uow:
                if refused_by is not None:
                    await uow.execute(_POLICY_REVISION_SQL, (str(refused_by),))
                action_id = await _begin(uow, meta, params, subject_kind, subject_id, None)
                await uow.execute(_FINISH_ACTION_SQL, ("failed", int(action_id)))
                if contour is not None:
                    component, found = contour
                    await record_failure(
                        uow, component=component, code=found.code, reason=found.reason
                    )
        except Exception:  # pragma: no cover - журнал не должен маскировать причину
            log.exception("command.failure_not_recorded", command=meta.name)
            return

        # Причина — в логе, а не в журнале: см. докстроку модуля.
        log.warning(
            "command.failed",
            command=meta.name,
            action_id=int(action_id),
            actor_kind=actor.kind,
            error_type=type(failure).__name__,
        )


def _contour_failure_of(actor: Actor, failure: BaseException) -> tuple[str, Failure] | None:
    """Компонент и код строки журнала контура для отказа команды — либо ``None``.

    ``None`` в двух случаях: у вида актора нет компонента
    (:data:`_FAILURE_COMPONENT_OF`) или отказ — не отказ зависимости
    (:func:`~corecrm.app.failures.refused_dependency`). Код — из ТИПА причины,
    а не из текста исключения.
    """
    component = _FAILURE_COMPONENT_OF.get(actor.kind)
    if component is None:
        return None
    found = refused_dependency(failure)
    return None if found is None else (component, found)


def _checked_key(meta: type[CommandMeta], key: str | None) -> str | None:
    """Ключ идемпотентности в соответствии с декларацией команды."""
    declared = meta.idempotency
    if declared == "required" and not key:
        raise IdempotencyKeyMissing(
            f"команда {meta.name!r} объявлена идемпотентной: без ключа повторная "
            "доставка создала бы вторую запись"
        )
    if declared == "none" and key:
        raise IdempotencyKeyNotAccepted(f"команда {meta.name!r} ключа идемпотентности не принимает")
    return key or None


def subject_of(command: Command, meta: type[CommandMeta]) -> tuple[str, str]:
    """Вид и идентификатор записи, к которой относится действие.

    Имя публично с плана ``05-07``: пару читают ДВОЕ — шина (журнал, лента,
    объявленная авторизация) и бюджет субъекта петли хода (``AGENT-09``:
    «ровно один субъект»). Второе объявление того же правила разошлось бы с
    первым на первой же команде, у которой субъект объявлен нестандартно, —
    ровно тем способом, которым в этой фазе уже разошёлся генератор фикстуры
    инструментов.
    """
    return meta.subject.kind, str(getattr(command, meta.subject.field))


async def _begin(
    uow: UnitOfWork,
    meta: type[CommandMeta],
    params: Any,
    subject_kind: str,
    subject_id: str,
    key: str | None,
) -> ActionId:
    """Шаг 4: строка журнала ``outcome='started'`` и установка ``app.action_id``."""
    cursor = await uow.execute(
        _BEGIN_ACTION_SQL,
        (
            meta.name,
            json.dumps(params, ensure_ascii=False),
            subject_kind,
            subject_id,
            str(meta.reversibility),
            key,
        ),
    )
    row = await cursor.fetchone()
    if row is None:  # pragma: no cover - функция всегда возвращает строку
        raise RuntimeError("app.begin_action не вернул номер действия")
    return ActionId(int(row[0]))


def _check_source_address(meta: type[CommandMeta], facts: FeedFacts) -> None:
    """Пара «объявленный вид источника / поданный адрес» обязана сойтись.

    Расхождение — ДЕФЕКТ, а не ``NULL`` в базе, и оба направления одинаково
    дефектны:

    * вид, у которого адрес обязателен, БЕЗ адреса — это ``D-08-08`` дословно:
      фрагменты записи перестают разрешаться, и молча. Ни один узел выдачи от
      этого не краснеет, потому что выдача исправна — нечего соединять;
    * вид из :data:`FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS` С адресом — обратная
      беда: обе выборки провенанса вида источника не спрашивают, и фрагменты
      действия стали бы разрешимыми по ``?span=``;
    * вид из :data:`FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS` с адресом означает,
      что заглушка перестала быть заглушкой, — и тогда правится ОБЪЯВЛЕНИЕ, а
      не молчаливо включается новое поведение.

    Решает КЛАССИФИКАЦИЯ, а не имя команды: шина команд по именам не знает — это
    правило старше плана (``_agent_domain_action``), и ветка
    ``if meta.name == …`` вернула бы знание команды в шину.
    """
    kind = meta.feed.source_kind
    if kind in FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS:
        if facts.source_id is not None:
            raise CommandContractError(
                f"{meta.name}: вид источника {kind!r} адреса не имеет, а команда его подала. "
                "Фрагменты такой записи стали бы разрешаться по ?span= побочным эффектом"
            )
        return
    if kind in FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS:
        if facts.source_id is not None:
            raise CommandContractError(
                f"{meta.name}: вид источника {kind!r} объявлен ОЖИДАЮЩИМ адреса, а адрес подан. "
                "Это починка: снимите вид из FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS "
                "и напишите узел на разрешение его фрагментов"
            )
        return
    if facts.source_id is None:
        raise CommandContractError(
            f"{meta.name}: вид источника {kind!r} требует адреса записи-источника, "
            "а команда вернула FeedFacts без него. Ссылка на фрагмент такой записи "
            "не разрешится никогда, и ни один узел выдачи от этого не покраснеет (D-08-08)"
        )


async def _write_feed(
    uow: UnitOfWork,
    actor: Actor,
    meta: type[CommandMeta],
    action_id: ActionId,
    client_id: str,
    facts: FeedFacts,
) -> None:
    """Шаг 6: ровно одна строка ленты, написанная шиной и никем больше."""
    _check_source_address(meta, facts)
    await uow.execute(
        _FEED_SQL,
        (
            str(uuid.uuid4()),
            str(actor.tenant),
            client_id,
            meta.feed.source_kind,
            None if facts.source_id is None else str(facts.source_id),
            int(action_id),
            actor.kind,
            str(actor.id),
            str(meta.feed.record_class),
            facts.title,
            facts.body,
            meta.name,
            json.dumps(redact(dict(facts.payload)), ensure_ascii=False),
        ),
    )


def constraint_name_of(error: BaseException) -> str | None:
    """Имя нарушенного ограничения, если драйвер его сообщает.

    Через ``getattr``, а не через ``psycopg.errors``: слой приложения драйвер не
    импортирует. Обработчику это нужно, чтобы отличить занятый ИНН от любого
    другого конфликта и ответить нейтральным текстом (``Pitfall 6``).
    """
    diagnostics = getattr(error, "diag", None)
    name = getattr(diagnostics, "constraint_name", None)
    return None if name is None else str(name)


def registered_commands() -> Mapping[str, type[Command]]:
    """Реестр команд с гарантированно импортированными модулями.

    Роутер строится из него, а не пишется руками: команда, добавленная
    следующим планом, обязана появиться на поверхности сама.
    """
    load_all()
    return COMMAND_REGISTRY
