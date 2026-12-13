"""``action.revert`` — одна команда, откатывающая любое обратимое действие (D-12).

**Единица отката — действие, а не поле.** Команда, тронувшая три реквизита,
откатывается целиком: одна запись в аудите = одна команда = один откат. Отдельное
поле как единица отвергнуто на этапе решений — оно даёт половинчатое состояние
карточки, которого не было никогда.

**Откат — обычная команда, а не служебная операция.** Он идёт через ту же шину,
получает **свой** ``action_id``, оставляет свои строки ``audit.change_log`` и свою
строку ленты. Поэтому «откатить откат» работает тем же механизмом и не требует ни
строчки отдельного кода, а журнал остаётся append-only: откат ничего в нём не
переписывает, он **дописывает**.

**Что именно разрешено дописать в уже записанное.** Ровно две отметки, и обе
разрешены триггерами явно: ``app.action_log.undone_by`` (BEFORE-триггер ревизии
``0004`` пропускает только ``outcome``, ``finished_at``, ``undone_by``) и
``public.history_event.undone_by_action_id`` (BEFORE-триггер ревизии ``0003``
пропускает только её). Владелец второй колонки — этот план: она объявлена в
``0003``, читается лентой с плана ``01-11``, и до сих пор её не писал никто.

## Два пути применения, и они не взаимозаменяемы

``reversible`` откатывается **generic-механизмом**: обратный дифф из
``audit.change_log`` в порядке ``id DESC``. Ничего специфичного для команды здесь
нет и быть не должно — иначе каждая новая команда требовала бы своего откатчика,
а команда, про которую забыли, тихо перестала бы откатываться.

``compensatable`` откатывается **объявленной компенсацией** и только ею. Обратный
дифф для такого действия — ложь: у ``access.grant`` он свёлся бы к ``DELETE`` на
``app.record_grant``, где ``delete`` прикладной роли не выдан вовсе, то есть
кнопка «Откатить» падала бы в рантайме. Компенсация объявляется **тем модулем,
который владеет командой** (декоратор :func:`compensates`), а не перечисляется
здесь: список имён команд внутри откатчика и есть тот самый «специальный случай на
команду», от которого generic-механизм защищает.

``irreversible`` не откатывается никогда: автономия агента режется классом
обратимости, и режет её шина, а не промпт.

## Почему предикат строится из ``pk``, а не из ``row_id``

``row_id`` заполняется триггером аудита только при одноколоночном первичном ключе
(план ``01-08``). У ``app.role_capability`` ключ составной, ``row_id`` пуст, а
полный ключ лежит в ``pk jsonb``. Предикат по ``row_id`` сделал бы строки аудита
таких таблиц неоткатываемыми — поэтому строится он всегда из ``pk``, а ``row_id``
остаётся тем, чем и был: ключом индекса.

## Почему значения приезжают через ``jsonb_populate_record``

Образ в журнале — ``jsonb``, а колонки типизированы. ``jsonb_populate_record(null::t,
before)`` отдаёт **запись нужного типа**, и приведение делает PostgreSQL по
объявлению таблицы, а не приложение по догадке. Ручное приведение сломалось бы на
первой же дате или числовом типе, и сломалось бы тихо.

## Почему здесь есть построение SQL из идентификаторов

Порт :class:`~corecrm.app.ports.UnitOfWork` принимает ``LiteralString`` (PEP 675) —
строку, собранную только из литералов исходного кода. Generic-откату этого мало: имя
таблицы и список колонок известны лишь во время выполнения. Ослабление типа
компенсируется тремя рубежами:

1. **источник значений.** ``table_name``, ``pk`` и ``changed_cols`` пишет
   ``SECURITY DEFINER``-триггер ``audit.log_change`` из ``tg_table_schema`` и
   ``tg_table_name``; INSERT на ``audit.change_log`` прикладной роли не выдан, то
   есть подложить туда строку приложение не может **по правам**;
2. **форма идентификатора.** Каждое имя проверяется :data:`_IDENTIFIER` — иначе
   отказ, а не экранирование;
3. **существование колонки.** Список колонок таблицы читается из
   ``information_schema`` в той же транзакции; имя, которого там нет, — отказ.
   Это же ловит расхождение журнала со схемой после будущей миграции.

Шаблоны при этом остаются литералами: подставляются **только** проверенные
идентификаторы, значения ходят параметрами всегда.

**Проверенное имя ЗАКЛЮЧАЕТСЯ В КАВЫЧКИ, и это не четвёртый рубеж, а исправление
дефекта.** Рубеж 2 говорит, что делать с именем НЕВЕРНОЙ формы («отказ, а не
экранирование»), и он не изменился ни на символ: имя, не прошедшее
:data:`_IDENTIFIER`, по-прежнему отвергается. Кавычки нужны имени ПРАВИЛЬНОЙ
формы, которое при этом является ключевым словом SQL. Дефект был латентным ровно
до плана ``06-12``: он завёл ``app.agent_eval_case."group"`` — первую в продукте
колонку с зарезервированным именем, — и обратный дифф операции ``D``
(:data:`_INSERT_TEMPLATE` перечисляет ВСЕ пишущие колонки) отвечал
``psycopg.errors.SyntaxError: syntax error at or near "group"``, то есть 500 на
кнопке «Откатить». Замерено 2026-09-07 узлом
``test_agent_feedback.py::test_reverting_the_revert_brings_the_case_back`` до
правки; тот же узел — проба срывом после неё.

Кавычки ставит :func:`_quoted`, а не :func:`_checked`, и разделение измерено:
одно и то же имя едет ДВУМЯ путями — куском SQL и ЗНАЧЕНИЕМ параметра (сверка с
``information_schema`` и ``pg_policy``, где ``nspname``/``relname`` без кавычек).
Общая функция ломает второй путь: ``_drift("table_gone")`` на живой таблице.

## Имя объекта БД наружу не выходит ни разу

Политика была объявлена в этом файле для :data:`NOT_REVERSIBLE_HERE` — «текст не
называет ни таблицу, ни право» — и **не исполнялась**: шесть отказов
интерполировали в текст имя таблицы, имя колонки или код операции журнала, а
``api/commands.py`` отдаёт ``str(rejected)`` телом ``400`` дословно
(``01-REVIEW § WR-03``). Человек, попавший на путь расхождения журнала со схемой,
узнавал имена схемных объектов. Теперь наружу уходит одна константа
(:data:`JOURNAL_OUT_OF_SYNC`), а разбор — целиком в ``structlog``, где ему и
место: лог читает тот, кто чинит контур, а тело отказа — кто угодно, кто
дотянулся до порта.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, LiteralString, cast

from corecrm.app.authz import require_capability
from corecrm.app.bus import (
    AuthorizationRequest,
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    apply_declared_authorization,
    constraint_name_of,
    handles,
    registered_commands,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.revert_conflict import (
    RevertConflict,
    RevertTarget,
    revert_conflicts,
    revert_target,
)
from corecrm.domain.access import capability
from corecrm.domain.client import INVALID_TAX_ID, is_tax_id_conflict
from corecrm.domain.ids import ActionId, ClientId
from corecrm.logging import get_logger

__all__ = [
    "ALREADY_UNDONE",
    "FEED_TITLE",
    "JOURNAL_OUT_OF_SYNC",
    "NOTHING_TO_REVERT",
    "NOT_REVERSIBLE",
    "NOT_REVERSIBLE_HERE",
    "REVERT_CHANGED_NOTHING",
    "REVERT_VALUE_REJECTED",
    "SUBJECT_NOT_FOUND",
    "UNKNOWN_COMMAND",
    "Compensation",
    "RevertAction",
    "RevertConflictDetected",
    "apply_reverse_diff",
    "compensates",
    "compensations",
    "revert_action",
]

log = get_logger("corecrm.revert")

#: Один текст на «действия нет» и «действие над невидимой записью». Константа, а
#: не f-строка: номер действия внутри сообщения различал бы два случая в логе, а
#: наружу граница API подставляет «Такой записи нет» (D-18, правило 4).
SUBJECT_NOT_FOUND: Final = "такого действия нет"

ALREADY_UNDONE: Final = "Это действие уже откатано"

NOT_REVERSIBLE: Final = "Это действие откатить нельзя"

#: Действие не изменило ни одной строки по существу — откатывать нечего. Такое
#: бывает: правка, вернувшая полю прежнее значение, строки журнала изменений не
#: создаёт вовсе (триггер ревизии `0004` отбрасывает пустой UPDATE).
NOTHING_TO_REVERT: Final = "В этом действии нечего откатывать"

#: Команда из журнала не существует в этой сборке. Бывает после отката версии:
#: журнал бессрочен (D-15), а реестр команд — нет. Молча применить обратный дифф
#: было бы хуже отказа: право на команду проверить не по чему.
UNKNOWN_COMMAND: Final = "Такую команду эта версия не знает"

#: Таблицу роль приложения читает, но не пишет — и это решение модели прав, а не
#: дефект. Текст не называет ни таблицу, ни право: то и другое описывает
#: внутреннее устройство контура.
NOT_REVERSIBLE_HERE: Final = "Это изменение откатить нельзя"

#: Обратный дифф не изменил НИ ОДНОЙ строки. Текст дословно совпадает с
#: :data:`NOT_REVERSIBLE_HERE`, и это решение, а не копипаста: снаружи оба случая
#: обязаны быть неразличимы (D-18), а имя константы отвечает на другой вопрос —
#: «почему отказали» — и адресовано читателю кода и лога, а не пользователю.
#:
#: Почему это отказ, а не тихий успех: RLS распадается на две половины и кричит
#: только одна. Строка, не прошедшая ``using`` RESTRICTIVE-политики, **молча не
#: обновляется** (``rowcount = 0``, ошибки нет), тогда как ``with check``
#: поднимает ``42501``. Без этой проверки откат отвечал бы «выполнено», ставил
#: ``undone_by`` в БЕССРОЧНОМ журнале и не менял ничего — то есть портил ровно
#: тот след, ради которого продукт строится (``01-REVIEW § WR-02``).
REVERT_CHANGED_NOTHING: Final = "Это изменение откатить нельзя"

#: Журнал разошёлся со схемой: имя объекта не является идентификатором, таблицы
#: больше нет, ключ не совпал, колонка исчезла, операция неизвестна. Наружу —
#: одна строка на все пять причин, разбор — в ``structlog`` (``01-REVIEW § WR-03``).
JOURNAL_OUT_OF_SYNC: Final = "Это изменение откатить нельзя"

#: Нейтральный отказ, когда прежнее значение больше не проходит по уникальности и
#: это не ИНН — или упирается в рубеж доски задач (:data:`_TASK_STAGE_CONSTRAINTS`).
#: Владелец занятого значения не называется — см. :func:`_neutral_conflict`.
REVERT_VALUE_REJECTED: Final = "Прежнее значение сейчас не подходит"

#: Заголовок записи ленты. Родовой: вокабуляра заказчика в скелете нет (PLAT-05).
FEED_TITLE: Final = "Действие откатано"

#: SQLSTATE нарушения уникальности. Часть стандарта SQL, а не деталь драйвера:
#: слой ``app`` ``psycopg`` не импортирует (контракт ``import-linter``).
_UNIQUE_VIOLATION: Final = "23505"

#: SQLSTATE нарушения ``check``. Тоже часть стандарта SQL, а не деталь драйвера. Сам по
#: себе он НИЧЕГО не классифицирует: ``check`` на форме строки, сработавший при откате,
#: значит, что образ журнала разошёлся со схемой, — это дефект, и он обязан остаться
#: громким. Нейтральным отказом становятся только имена из :data:`_TASK_STAGE_CONSTRAINTS`.
_CHECK_VIOLATION: Final = "23514"

#: Имена двух отказов рубежа доски задач — триггера ``task_stage_fits`` ревизии ``0055``:
#: «этап задачи живой» и «закрыта ⇔ этап финальный». Рубеж — триггер, а не констрейнт,
#: но отказывает ``check_violation`` с ИМЕНЕМ констрейнта, и драйвер отдаёт его в
#: ``diag.constraint_name`` так же, как у настоящего ``check``.
#:
#: Литералом, а не импортом ревизии: слой ``app`` миграций не знает. Второй дом имени —
#: шапка ``0055_task_board.py``; равенство держит узел
#: ``tests/integration/test_task_stage_invariant.py``, читающий имена из файла ревизии.
#:
#: Почему откат вообще упирается в рубеж: generic-механизм применяет ``changed_cols``
#: откатываемого действия, не зная правил задачи. Откат ``task.close``, сделанного ДО
#: ``0055`` (его образ знает только ``closed_at``), вернул бы ``closed_at = null`` задаче на
#: финальном этапе; принудительный откат переноса поверх позднего закрытия — открыл бы её
#: на финальном; откат переноса, чей исходный этап убран, — посадил бы её на архивный. Во
#: всех трёх случаях правильный ответ — «прежнее значение сейчас не подходит» (решение
#: CONTEXT фазы 12.2 «Решено после исследования»), а не 500.
_TASK_STAGE_CONSTRAINTS: Final = frozenset({"task_stage_live", "task_closed_iff_final"})

#: SQLSTATE отказа по правам. Его поднимает и нарушение ``with check``
#: RESTRICTIVE-политики, и настоящий пробел в грантах — поэтому сам по себе он
#: ничего не классифицирует, см. :func:`_row_level_guarded`.
_INSUFFICIENT_PRIVILEGE: Final = "42501"

#: Форма, которой PostgreSQL называет отказ RESTRICTIVE-политики. Замерена на
#: ``postgres:18.4-alpine``, а не взята из документации: ``new row violates
#: row-level security policy "vis" for table "t"``, ``context`` пуст,
#: ``column_name`` пуст. Это единственный исход ``42501``, который вообще имеет
#: право стать пользовательским текстом, — см. :data:`_DEPLOYMENT_DEFECT`.
_POLICY_DENIAL: Final = "row-level security policy"

#: Признаки, по которым ``42501`` опознаётся как **дефект развёртывания**, а не
#: как отказ политики видимости. Ключ — имя признака, значение — письменная
#: причина, по которой отказ с этим признаком обязан остаться громким.
#:
#: Словарь-с-причиной, а не набор ``if`` (образец — ``NOT_AUDITED`` в
#: ``tests/boundary/test_db_guards.py``): перечень исключений без записанной
#: причины через год неотличим от случайного, и снять из него строку становится
#: дешевле, чем понять, зачем она.
#:
#: **Порядок разбора несущий и он «сначала исключения».** Тихо переклассифицировать
#: дефект контура в «Прежнее значение сейчас не подходит» хуже, чем отдать 500:
#: 500 чинят, а «значение не подходит» пользователь принимает за правду про свои
#: данные (``01-REVIEW § WR-01``).
_DEPLOYMENT_DEFECT: Final[dict[str, str]] = {
    "column_named": (
        "PostgreSQL назвал колонку. Политика видимости колонок не различает — "
        "она фильтрует СТРОКУ; имя колонки в диагностике означает пробел в "
        "гранте на колонку, то есть дефект развёртывания"
    ),
    "raised_inside_routine": (
        "отказ поднят из тела функции или триггера: у такой ошибки непуст "
        "`context` (замер: `PL/pgSQL function guard() line 4 at RAISE`). "
        "`with check` политики срабатывает на самом операторе и контекста не "
        "имеет вовсе"
    ),
    "not_a_policy_denial": (
        "текст отказа не имеет формы отказа политики. Всё остальное под тем же "
        "SQLSTATE — настоящий пробел в правах, и пользовательского текста ему "
        "не положено. Ветка по умолчанию: неизвестный исход остаётся громким"
    ),
}

#: Операции журнала, обратное применение которых проходит через ``with check``.
#:
#: ``U`` откатывается ``UPDATE``-ом, ``D`` — ``INSERT``-ом, и к обеим политика
#: применяет ``with check``. ``I`` откатывается ``DELETE``-ом, где проверяется
#: только ``using``: строка уже видима, иначе её бы не нашли.
_WITH_CHECK_OPS: Final = frozenset({"U", "D"})

#: Какое право нужно, чтобы отменить операцию из журнала.
_PRIVILEGE_OF: Final[dict[str, str]] = {"U": "UPDATE", "I": "DELETE", "D": "INSERT"}

#: Допустимая форма идентификатора PostgreSQL в нижнем регистре. Всё, что триггер
#: аудита пишет в `table_name` и `pk`, этой форме удовлетворяет; всё остальное —
#: отказ, а не экранирование.
_IDENTIFIER: Final = re.compile(r"[a-z_][a-z0-9_]*")

#: Колонка, которую generic-откат обновляет ДОПОЛНИТЕЛЬНО к обратному диффу.
#: `updated_at` исключена из `changed_cols` триггером (план `01-08`), поэтому
#: механический откат оставил бы её со старым значением — то есть строка врала бы
#: о том, когда она менялась в последний раз. Восстанавливать её из образа тоже
#: нельзя: время «последнего изменения» ушло бы назад.
_MTIME_COLUMN: Final = "updated_at"


class RevertConflictDetected(CommandRejected):
    """Поверх откатываемого действия правили те же поля (D-13).

    Несёт с собой перечень конфликтов: граница API превращает его в **409** с
    телом-перечнем, из которого рисуется Экран 5. Тихий откат затирает чужую
    работу и убивает доверие; полный запрет сделал бы откат часто недоступным.
    Поэтому — диалог.
    """

    def __init__(self, conflicts: list[RevertConflict]) -> None:
        super().__init__("поверх этого изменения уже правили")
        self.conflicts = conflicts


@register
class RevertAction(Command):
    """Откатить действие."""

    #: Номер действия из ``app.action_log``. Отдаётся наружу шиной в ответе на
    #: каждую команду — именно затем, чтобы интерфейс мог предложить «Откатить».
    action_id: ActionId

    #: Запись, к которой относится откатываемое действие. Приезжает **полем
    #: команды**, потому что субъект в контракте команды статичен: шина берёт его
    #: из объявленного поля ДО открытия транзакции, а «субъект того действия,
    #: которое откатывают» вычислим только внутри неё. Значение сверяется с
    #: журналом в обработчике, поэтому подставить чужую карточку нельзя.
    subject_id: ClientId

    #: Применить откат, несмотря на чужие правки поверх. Ставится **вторым**
    #: вызовом, после того как человек увидел перечень конфликтов.
    force: bool = False

    class Meta(CommandMeta):
        name = "action.revert"
        # Только человек. Отдавать агенту право отменять чужие действия в фазе 1
        # незачем: его собственные ходы откатывает человек, а не он сам.
        surfaces = frozenset({"api"})
        capability = "action:revert"
        # Право сводится к capability целиком — но не потому, что откат
        # проверяет мало: он дополнительно прогоняет ОБЪЯВЛЕННУЮ авторизацию
        # откатываемой команды (`_declared_for`), то есть чужую половину, а
        # не свою. Своего предиката у `action.revert` нет.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "subject_id")
        # Двойной клик по «Откатить» обязан дать один откат, а не откат и откат
        # отката. Условие `undone_by is null` под строчной блокировкой — второй
        # рубеж того же свойства (`T-01-14-06`).
        idempotency = "required"


# ---------------------------------------------------------------------------
# Реестр компенсаций
# ---------------------------------------------------------------------------

#: Компенсация: что делать вместо обратного диффа. Получает контекст текущей
#: команды (то есть открытую транзакцию с уже поставленным ``app.action_id``) и
#: описание откатываемого действия.
type Compensation = Callable[[CommandContext, RevertTarget], Awaitable[None]]

_COMPENSATIONS: Final[dict[str, Compensation]] = {}


def compensates[CommandT: Command](
    command: type[CommandT],
) -> Callable[[Compensation], Compensation]:
    """Объявить компенсацию команды — слой 3 аудита из ``STACK.md §3``.

    Объявляется **рядом с командой**, а не в откатчике: компенсация — это знание
    команды о себе («что значит отменить меня»), и место ему там же, где живёт
    сама команда. Список имён внутри generic-механизма был бы вторым источником
    правды о том, какие команды вообще существуют.

    Две регистрации одного имени — падающий импорт, как и у обработчиков: иначе
    журнал говорил бы об одной компенсации, а исполнялась бы другая.
    """

    def register_compensation(function: Compensation) -> Compensation:
        name = command.Meta.name
        existing = _COMPENSATIONS.get(name)
        if existing is not None and existing is not function:
            raise TypeError(
                f"у команды {name!r} уже объявлена компенсация "
                f"{existing.__module__}.{existing.__qualname__}"
            )
        _COMPENSATIONS[name] = function
        return function

    return register_compensation


def compensations() -> dict[str, Compensation]:
    """Снимок реестра компенсаций. Для тестов и для разбора, не для правки."""
    return dict(_COMPENSATIONS)


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

#: Строки журнала изменений откатываемого действия, в порядке применения.
#:
#: ``id desc`` — несущий порядок, а не украшение: внутри одного действия правки
#: могли идти каскадом (триггер, второй UPDATE той же строки), и применять их
#: обратные диффы надо в обратном же порядке. Property-тест на выборочность
#: отката ловит именно эту ошибку.
_CHANGES_SQL: Final[LiteralString] = """
select c.id, c.table_name, c.pk, c.op, c.before, c.changed_cols
  from audit.change_log c
 where c.action_id = %(action_id)s
 order by c.id desc
"""

#: Отложить проверку ВСЕХ отложимых констрейнтов до конца транзакции отката.
#:
#: Обратный дифф применяется по одной строке за оператор, а действие могло быть
#: одним оператором над несколькими строками — и тогда обратный путь проходит
#: через состояние, которого прямой не видел. Первый такой случай — перестановка
#: стадий (план ``10-04``): ``stage.reorder`` меняет две позиции одним
#: ``UPDATE``, и ``stage_tenant_pipeline_position_uq`` (``deferrable initially
#: immediate``, ревизия ``0035``) проверяется на конце ОПЕРАТОРА. Откат тех же
#: двух строк идёт двумя операторами, и после первого позиции совпадают —
#: замерено: ``UniqueViolation … "stage_tenant_pipeline_position_uq"``, который
#: ``_neutral_conflict`` честно переводил в «Прежнее значение сейчас не
#: подходит», то есть кнопка «Откатить» у обратимой команды падала в рантайме.
#:
#: ``all``, а не имя констрейнта: generic-механизм таблиц не знает, и список
#: имён здесь был бы вторым источником правды о схеме. Затрагиваются ТОЛЬКО
#: констрейнты, объявленные ``deferrable``, — у остальных проверка остаётся
#: немедленной, и классификация ``_neutral_conflict`` для них не меняется.
#: Цена названа: нарушение отложенного констрейнта всплывёт на ``COMMIT``, вне
#: обработчика и вне классификатора, — достижимо только принудительным откатом
#: (``force``) поверх чужой перестановки, и это отказ транзакции, а не тихая
#: полуправда.
_DEFER_ALL_SQL: Final[LiteralString] = "set constraints all deferred"

#: Колонки таблицы — из системного каталога, а не из списка в коде. Список в коде
#: разошёлся бы со схемой на первой же миграции, и разошёлся бы молча.
#:
#: Вместе с именем спрашивается признак **генерируемой** колонки. Генерируемая
#: колонка вычисляется базой из соседних и в неё нельзя записать НИЧЕГО, включая
#: то же самое значение: PostgreSQL отвечает `428C9` («cannot insert a
#: non-DEFAULT value» / «can only be updated to DEFAULT»). Обратный дифф пишет
#: образ строки целиком, поэтому без этого признака откат ломается на первой же
#: таблице, у которой такая колонка появилась (ревизия `0009`, `note.fts`).
_COLUMNS_SQL: Final[LiteralString] = """
select column_name, is_generated
  from information_schema.columns
 where table_schema = %(schema)s and table_name = %(table)s
"""

#: Право роли приложения на таблицу. Спрашивается у самой базы: список в коде
#: разошёлся бы с грантами ровно тогда, когда гранты изменит следующая ревизия.
_PRIVILEGE_SQL: Final[LiteralString] = (
    "select has_table_privilege(current_user, %(table)s, %(privilege)s)"
)

#: Право на КАЖДУЮ колонку, которую обратный ``UPDATE`` запишет.
#:
#: **Табличная проба выше отвечает ``false`` на колоночный грант, и это
#: измерено.** ``has_table_privilege(…, 'update')`` истинно только при праве на
#: таблицу ЦЕЛИКОМ; ревизии ``0030``, ``0031``, ``0035``, ``0036`` выдают
#: ``update`` колонками (``grant update (title, amount, …)``) — намеренно, чтобы
#: ``client_id`` сделки или ``position`` стадии не правились никем. Первый же
#: откат ``op = 'U'`` на такой таблице через ``action.revert`` (план ``10-06``,
#: ``deal.update``) ответил «Это изменение откатить нельзя» на команде,
#: объявленной ``REVERSIBLE``: проба спрашивала не то право. Стадии (``10-04``)
#: этого не увидели — их узлы зовут ``apply_reverse_diff`` соединением
#: ВЛАДЕЛЬЦА, у которого табличное право есть.
#:
#: Спрашивается ровно о тех колонках, что попадут в ``set`` (включая
#: ``updated_at``), а не «хоть о какой-нибудь»: ``has_any_column_privilege``
#: пропустило бы дифф, в котором одна из колонок роли не выдана, и откат упал
#: бы ``42501`` вместо объяснения. ``bool_and`` над пустым множеством —
#: ``NULL``; пустой список сюда не доходит (``nothing_writable_to_restore``).
_COLUMN_PRIVILEGE_SQL: Final[LiteralString] = (
    "select coalesce(bool_and(has_column_privilege(current_user, %(table)s, c, 'update')),"
    " false) from unnest(%(columns)s::text[]) as c"
)

#: Несёт ли таблица хотя бы одну RESTRICTIVE-политику row-level security.
#: Спрашивается у каталога по той же причине, что и грант выше: список имён в
#: коде разошёлся бы со схемой на первой же ревизии, добавившей политику.
_RESTRICTIVE_POLICY_SQL: Final[LiteralString] = (
    "select exists (select 1 from pg_policies"
    "                where schemaname = %(schema)s and tablename = %(table)s"
    "                  and permissive = 'RESTRICTIVE')"
)

_UNDONE_BY_SQL: Final[LiteralString] = "update app.action_log set undone_by = %s where id = %s"

#: Отметка на ленте. Единственная колонка, которую BEFORE-триггер ревизии `0003`
#: разрешает менять в уже записанном факте.
_FEED_UNDONE_SQL: Final[LiteralString] = (
    "update public.history_event set undone_by_action_id = %s where action_id = %s"
)

_UPDATE_TEMPLATE: Final[LiteralString] = (
    "update {table} as t set {assignments}"
    "  from jsonb_populate_record(null::{table}, %(before)s::jsonb) as r,"
    "       jsonb_populate_record(null::{table}, %(pk)s::jsonb) as p"
    " where {predicate}"
)

_DELETE_TEMPLATE: Final[LiteralString] = (
    "delete from {table} as t"
    " using jsonb_populate_record(null::{table}, %(pk)s::jsonb) as p"
    " where {predicate}"
)

#: Возврат удалённой строки. Колонки перечисляются ЯВНО, а не через `select *`:
#: у таблицы может быть генерируемая колонка, и `insert ... select *` подставил
#: бы ей значение (пусть даже NULL) — то есть отказ `428C9` вместо восстановления
#: строки. Список приходит из каталога и потому не может отстать от схемы.
_INSERT_TEMPLATE: Final[LiteralString] = (
    "insert into {table} ({columns})"
    " select {columns} from jsonb_populate_record(null::{table}, %(before)s::jsonb)"
)


def _drift(reason: str, **fields: Any) -> CommandRejected:
    """Расхождение журнала со схемой: разбор в лог, наружу — одна константа.

    Единственная точка, из которой этот класс отказов выходит, — и поэтому
    единственное место, где можно забыть про политику «имя объекта не выходит в
    HTTP». Диагностика при этом не теряется: ``structlog`` получает её целиком,
    включая имена таблиц и колонок, потому что лог читает тот, кто чинит контур.
    """
    log.error("revert.journal_out_of_sync", reason=reason, **fields)
    return CommandRejected(JOURNAL_OUT_OF_SYNC)


def _checked(name: str) -> str:
    """Идентификатор из журнала — или отказ. См. докстроку модуля, рубеж 2.

    Возвращает имя КАК ЕСТЬ. Так его берут запросы, которым имя нужно
    ЗНАЧЕНИЕМ — сверка с ``information_schema`` и с ``pg_policy``: там оно
    сравнивается с ``nspname``/``relname``, где кавычек нет.
    """
    if not _IDENTIFIER.fullmatch(name):
        raise _drift("not_an_identifier", name=name)
    return name


def _quoted(name: str) -> str:
    """То же имя, но пригодное к ПОДСТАНОВКЕ В SQL: в двойных кавычках.

    **Кавычки ставятся ПОСЛЕ проверки формы, а не вместо неё.** Рубеж 2
    докстроки модуля не изменился ни на символ: имя, не прошедшее
    :data:`_IDENTIFIER`, по-прежнему отвергается, а не экранируется. Кавычки
    нужны имени ПРАВИЛЬНОЙ формы, которое при этом является ключевым словом SQL:
    ``group`` матчится ``[a-z_][a-z0-9_]*`` и невыразим без них
    (``insert into t (group)`` — синтаксическая ошибка, проверено на PG 18.4).

    Две функции, а не одна, потому что предметы РАЗНЫЕ: одно и то же имя едет и
    значением параметра (сверка с каталогом), и куском SQL. Слитые в одну, они
    ломают первую половину — замерено при исполнении плана ``06-12``:
    ``_drift("table_gone")`` на живой таблице.

    Экранировать внутри нечего: закрывающая кавычка в имени невозможна по
    рубежу 2, поэтому обрамления достаточно, а ``replace('"', '""')`` был бы
    защитой от состояния, в которое строка попасть не может.
    """
    return f'"{_checked(name)}"'


def _sql(template: LiteralString, /, **identifiers: str) -> LiteralString:
    """Подставить проверенные идентификаторы в литеральный шаблон.

    ``cast`` здесь — единственное место в проекте, где тип ``LiteralString``
    ослабляется, и он обставлен тремя рубежами из докстроки модуля. Значения
    через шаблон не проходят никогда: они ходят параметрами.

    Промежуточная переменная типа ``Any`` нужна ``mypy``: приведение ``str`` →
    ``LiteralString`` он считает избыточным (``warn_redundant_casts``), потому
    что стирает ``LiteralString`` до ``str``. Приведение из ``Any`` — не считает,
    и это единственный способ выразить «здесь ослабление намеренное» без
    подавления диагностики комментарием.
    """
    built: Any = template.format(**identifiers)
    return cast("LiteralString", built)


@dataclass(frozen=True, slots=True)
class TableColumns:
    """Колонки таблицы, разделённые на «есть» и «можно записать».

    Различие несущее и появилось не от вкуса: ревизия ``0009`` добавила
    ``public.note.fts`` — генерируемую колонку, которая приезжает в образе
    строки наравне с остальными, но принимает только ``DEFAULT``. Обратный дифф
    пишет образ, поэтому без разделения откат заметки отвечал бы ``500``
    (``428C9``) вместо восстановления строки.
    """

    all: frozenset[str]
    writable: frozenset[str]


async def _table_columns(uow: UnitOfWork, table_name: str) -> TableColumns:
    """Колонки таблицы по её полному имени ``схема.таблица``.

    Отдаётся пара множеств: **все** колонки (по ним проверяется, что журнал не
    разошёлся со схемой) и **записываемые** (по ним строится обратный дифф).
    Разница между ними — генерируемые колонки: они существуют, они приходят в
    образе строки, и записать в них нельзя ничего.
    """
    schema, _, table = table_name.partition(".")
    if not table:
        raise _drift("table_without_schema", table=table_name)
    cursor = await uow.execute(_COLUMNS_SQL, {"schema": _checked(schema), "table": _checked(table)})
    rows = [(str(row[0]), str(row[1])) for row in await cursor.fetchall()]
    if not rows:
        raise _drift("table_gone", table=table_name)
    return TableColumns(
        all=frozenset(name for name, _ in rows),
        # `is_generated` в information_schema — 'ALWAYS' либо 'NEVER'. Сравнение
        # именно с 'NEVER': третье значение стандарт допускает, и трактовать
        # незнакомое как «записываемая» значило бы вернуть тот же `428C9`.
        writable=frozenset(name for name, generated in rows if generated == "NEVER"),
    )


async def _may_write(uow: UnitOfWork, table_name: str, privilege: str) -> bool:
    """Есть ли у роли приложения право, которого потребует обратный дифф."""
    cursor = await uow.execute(_PRIVILEGE_SQL, {"table": table_name, "privilege": privilege})
    row = await cursor.fetchone()
    return bool(row is not None and row[0])


async def _may_write_columns(uow: UnitOfWork, table_name: str, columns: list[str]) -> bool:
    """Есть ли у роли ``update`` на КАЖДУЮ из колонок обратного диффа.

    Для ``op = 'U'`` вместо :func:`_may_write`: табличная проба слепа к
    колоночному гранту — довод у :data:`_COLUMN_PRIVILEGE_SQL`.
    """
    cursor = await uow.execute(_COLUMN_PRIVILEGE_SQL, {"table": table_name, "columns": columns})
    row = await cursor.fetchone()
    return bool(row is not None and row[0])


async def _row_level_guarded(uow: UnitOfWork, table_name: str, op: str) -> bool:
    """Может ли отказ ``42501`` на этой таблице быть исходом политики видимости.

    Оба условия несущие и оба сужают. Первое — операция: ``with check``
    применяется только к обратному ``UPDATE`` и обратному ``INSERT``
    (:data:`_WITH_CHECK_OPS`). Второе — наличие у таблицы RESTRICTIVE-политики:
    без неё row-level исхода не существует вовсе, и ``42501`` там означает
    настоящий пробел в грантах.

    Ложь — это «отказ по правам обязан остаться громким».

    **Этих двух условий НЕ хватает, и прежняя редакция докстроки утверждала
    обратное** (``01-REVIEW § WR-01``): ``public.client`` несёт
    RESTRICTIVE-политику, а откат реквизитов — это ``op = 'U'``, поэтому
    «возможно» здесь истинно всегда, и ``42501``, поднятый триггером, уходил бы
    пользователю как «Прежнее значение сейчас не подходит». Вопрос «а точно ли
    это отказ политики» задаётся отдельно и по диагностике —
    :func:`_deployment_defect`. Здесь остаётся дешёвая отсечка ДО применения
    диффа: после отказа транзакция aborted, и спросить каталог политик в ней
    уже невозможно.
    """
    if op not in _WITH_CHECK_OPS:
        return False
    schema, _, table = str(table_name).partition(".")
    if not table:
        return False
    cursor = await uow.execute(
        _RESTRICTIVE_POLICY_SQL, {"schema": _checked(schema), "table": _checked(table)}
    )
    row = await cursor.fetchone()
    return bool(row is not None and row[0])


def _one_row(cursor: Any, *, table_name: str, op: str) -> None:
    """Обратный дифф обязан тронуть **ровно одну** строку — иначе это не откат.

    Предикат строится из первичного ключа, поэтому «больше одной» невозможно, а
    «ноль» означает ровно одно из двух: строку отфильтровал ``using``
    RESTRICTIVE-политики (тихая половина RLS — вторая, ``with check``, поднимает
    ``42501``) либо ключ из журнала разошёлся со схемой. Оба случая — отказ.

    Сегодня ноль недостижим: ``revert_target.subject_visible`` и предикат
    ``using`` у ``public.client`` совпадают, а строки всех обратимых команд фазы 1
    висят на видимой карточке. Достижимым это становится в тот момент, когда
    обратимая команда тронет таблицу, чья видимость **не** совпадает с
    видимостью субъекта, — то есть в обычной работе фазы 2 (``01-REVIEW § WR-02``).
    Проверка стоит здесь заранее именно поэтому: цена ошибки — ложь в бессрочном
    журнале, а обнаруживается она не в момент совершения.
    """
    changed = int(getattr(cursor, "rowcount", -1))
    if changed == 1:
        return
    log.error("revert.changed_nothing", table=table_name, op=op, rowcount=changed)
    raise CommandRejected(REVERT_CHANGED_NOTHING)


async def _apply_change(uow: UnitOfWork, row: tuple[Any, ...]) -> None:
    """Применить обратный дифф одной строки журнала изменений."""
    _, table_name, pk, op, before, changed_cols = row
    table = ".".join(_quoted(part) for part in str(table_name).split("."))
    schema = await _table_columns(uow, str(table_name))
    columns = schema.all

    # **Право проверяется ДО попытки, а не по факту отказа.** Часть таблиц роль
    # приложения читает и не пишет намеренно (`app.role_capability` — только
    # SELECT, `app.record_grant` — без DELETE): такое ограничение — решение
    # модели прав, а не дефект. Без этой проверки откат отвечал бы 500 там, где
    # обязан отвечать «этого откатить нельзя», и человек видел бы сбой вместо
    # объяснения.
    needed = _PRIVILEGE_OF.get(str(op))
    if needed is None:
        raise _drift("unknown_operation", table=table_name, op=op)
    # Для `U` право спрашивается НИЖЕ и ПО КОЛОНКАМ, когда список колонок
    # обратного диффа уже собран: табличная проба на колоночном гранте
    # отвечает `false` (довод у `_COLUMN_PRIVILEGE_SQL`). Порядок «право до
    # попытки» при этом сохранён — проверка стоит до `execute`.
    if op != "U" and not await _may_write(uow, str(table_name), needed):
        raise CommandRejected(NOT_REVERSIBLE_HERE)

    key_columns = sorted(str(name) for name in (pk or {}))
    if not key_columns:
        raise _drift("no_primary_key", table=table_name)
    missing_keys = [name for name in key_columns if name not in columns]
    if missing_keys:
        raise _drift("primary_key_mismatch", table=table_name, missing=missing_keys)
    predicate = " and ".join(f"t.{_quoted(name)} = p.{_quoted(name)}" for name in key_columns)

    parameters = {"before": json.dumps(before or {}), "pk": json.dumps(pk or {})}

    if op == "U":
        restored = sorted(str(name) for name in (changed_cols or []))
        unknown = [name for name in restored if name not in columns]
        if unknown:
            raise _drift("columns_gone", table=table_name, missing=unknown)
        # Генерируемая колонка из списка выпадает, а не приводит к отказу:
        # журнал не соврал — она действительно изменилась вместе со своим
        # источником, — но записать в неё нельзя, и не нужно: восстановив
        # источник, база пересчитает её сама. Присвоить ей даже то же самое
        # значение означало бы `428C9` и 500 на «Откатить».
        restored = [name for name in restored if name in schema.writable]
        assignments = [f"{_quoted(name)} = r.{_quoted(name)}" for name in restored]
        if _MTIME_COLUMN in columns and _MTIME_COLUMN not in restored:
            assignments.append(f"{_MTIME_COLUMN} = now()")
        if not assignments:
            # Недостижимо на текущей схеме и потому объявлено, а не обойдено:
            # генерируемая колонка меняется только вместе со своим источником, а
            # источник — обычная колонка и попадает в тот же список. Пустой
            # `set` дал бы синтаксическую ошибку, то есть 500 вместо разбора.
            raise _drift("nothing_writable_to_restore", table=table_name, changed=restored)
        written = [*restored]
        if _MTIME_COLUMN in columns and _MTIME_COLUMN not in restored:
            written.append(_MTIME_COLUMN)
        if not await _may_write_columns(uow, str(table_name), written):
            raise CommandRejected(NOT_REVERSIBLE_HERE)
        cursor = await uow.execute(
            _sql(
                _UPDATE_TEMPLATE,
                table=table,
                assignments=", ".join(assignments),
                predicate=predicate,
            ),
            parameters,
        )
        _one_row(cursor, table_name=str(table_name), op="U")
        return

    if op == "I":
        # Действие ВСТАВИЛО строку — обратное действие её убирает.
        cursor = await uow.execute(
            _sql(_DELETE_TEMPLATE, table=table, predicate=predicate), parameters
        )
        _one_row(cursor, table_name=str(table_name), op="I")
        return

    if op == "D":
        # Действие УДАЛИЛО строку — обратное действие возвращает её целиком из
        # образа. Образ у `op = 'D'` полный: триггер снимает всю строку.
        #
        # Колонки называются явно и без генерируемых: `select *` подставил бы
        # значение и генерируемой тоже, а в неё нельзя записать даже NULL.
        # Пересчитает её база — на то она и генерируемая.
        writable = sorted(schema.writable)
        if not writable:
            raise _drift("no_writable_columns", table=table_name)
        cursor = await uow.execute(
            _sql(
                _INSERT_TEMPLATE,
                table=table,
                columns=", ".join(_quoted(name) for name in writable),
            ),
            parameters,
        )
        _one_row(cursor, table_name=str(table_name), op="D")
        return

    raise _drift("unknown_operation", table=table_name, op=op)


def _diagnostic(diagnostics: Any, field: str) -> str:
    """Поле диагностики драйвера как строка; пусто, если поля нет.

    ``getattr``, а не импорт ``psycopg``: контракт ``import-linter`` «Домен и
    приложение не импортируют инфраструктуру» запрещает слою ``app`` даже
    упоминать драйвер. Разбирается при этом ровно то, что драйвер обязан отдать
    по стандарту libpq (``PG_DIAG_*``), — то есть свойство протокола, а не
    конкретной библиотеки.
    """
    return str(getattr(diagnostics, field, None) or "")


def _deployment_defect(error: BaseException) -> str | None:
    """Имя признака дефекта развёртывания в ``42501`` — или ``None``.

    ``None`` означает «это отказ политики видимости», и только в этом случае
    ``42501`` имеет право стать пользовательским текстом. Перечень признаков с
    причинами — :data:`_DEPLOYMENT_DEFECT`.
    """
    diagnostics = getattr(error, "diag", None)
    if _diagnostic(diagnostics, "column_name"):
        return "column_named"
    if _diagnostic(diagnostics, "context"):
        return "raised_inside_routine"
    if _POLICY_DENIAL not in _diagnostic(diagnostics, "message_primary"):
        return "not_a_policy_denial"
    return None


def _neutral_conflict(
    error: BaseException,
    *,
    guarded: bool = False,
    table_name: str = "",
    op: str = "",
) -> CommandRejected | None:
    """Отказ БД при откате — нейтральным текстом или никак.

    **Откат уважает инварианты БД, но не доменные** (`01-RESEARCH § Pattern 3`):
    возврат ИНН на значение, которое сейчас занято другой карточкой, обязан
    упереться в уникальный индекс — иначе откат ломал бы целостность. Но текст
    отказа обязан быть нейтральным и **дословно совпадать** с текстом неверной
    контрольной суммы: «такой ИНН уже у клиента X» превращает откат в оракул
    существования чужой записи (§ Экран 8, правило 8).

    Владелец занятого значения не называется никогда — в том числе когда он
    виден: различие двух текстов само является каналом.

    **Вторая ветка — ``42501``, и она сужена ДВАЖДЫ.** Обратный дифф может увести
    строку из-под видимости того, кто откат выполняет: новый ответственный,
    откатывающий передачу записи, возвращает прежнего — и упирается в
    ``with check`` RESTRICTIVE-политики. Правильный ответ там — внятный отказ, а
    не 500; текст берётся тот же самый, потому что он называет ровно случившееся
    и не называет ни владельца, ни причину (D-18).

    Первое сужение — ``guarded``: таблица обязана нести RESTRICTIVE-политику, а
    операция — проходить через ``with check`` (:func:`_row_level_guarded`).
    Второе — :func:`_deployment_defect`: у отказа обязана быть **форма отказа
    политики**. Одного ``guarded`` мало, и это ровно тот дефект, который нашло
    ревью (``§ WR-01``): ``public.client`` несёт RESTRICTIVE-политику, а откат
    реквизитов — это ``op = 'U'``, поэтому ``guarded`` там истинно ВСЕГДА. Любой
    ``42501``, поднятый триггером или пробелом в грантах, превращался бы в
    «Прежнее значение сейчас не подходит» — то есть пользователь получал бы
    неправду про свои данные вместо сигнала о сломанном контуре.

    **Дефект развёртывания пробрасывается как есть**, исходным классом и с
    исходным SQLSTATE. Это осознанные 500: «тихий отказ по ним хуже 500» —
    формулировка самого ревью, и она разворачивается в правило, а не в
    пожелание.

    **Это не нарушение доктрины «право проверяется ДО попытки, а не по факту
    отказа»** (см. комментарий в :func:`_apply_change`). Доктрина говорит о
    ПРАВЕ на таблицу, и :func:`_may_write` продолжает проверять его первым и без
    изменений. Здесь классифицируется row-level исход, который по построению
    определяется только значениями строки: сама классификация тоже считается ДО
    применения диффа (:func:`_row_level_guarded`), а после отказа читается лишь
    факт отказа — иначе транзакция уже aborted и второй запрос в ней невозможен.

    **Третья ветка — ``23514``, и она сужена ПО ИМЕНИ** (план ``12.2-02``). Рубеж
    доски задач — неотложенный триггер ``task_stage_fits`` ревизии ``0055`` — отказывает
    внутри оператора обратного диффа, то есть внутри :func:`_apply_change`, где отказ и
    ловится (``set constraints all deferred`` триггер не откладывает: он не констрейнт).
    Нейтральным текстом становятся только его два имени (:data:`_TASK_STAGE_CONSTRAINTS`):
    прежнее значение действительно больше не подходит доске. Текст тот же, что у
    уникальности, — он не называет ни этапа, ни правила (D-18). Любой иной ``check``
    при откате — расхождение образа со схемой, дефект, и ветка отдаёт ``None``: 500, как
    было до неё.
    """
    sqlstate = getattr(error, "sqlstate", None)
    if sqlstate == _CHECK_VIOLATION:
        if constraint_name_of(error) in _TASK_STAGE_CONSTRAINTS:
            return CommandRejected(REVERT_VALUE_REJECTED)
        return None
    if sqlstate == _INSUFFICIENT_PRIVILEGE:
        if not guarded:
            return None
        defect = _deployment_defect(error)
        if defect is None:
            return CommandRejected(REVERT_VALUE_REJECTED)
        log.error(
            "revert.privilege_denial_is_a_deployment_defect",
            marker=defect,
            reason=_DEPLOYMENT_DEFECT[defect],
            table=table_name,
            op=op,
        )
        return None
    if sqlstate != _UNIQUE_VIOLATION:
        return None
    if is_tax_id_conflict(constraint_name_of(error)):
        return CommandRejected(INVALID_TAX_ID)
    return CommandRejected(REVERT_VALUE_REJECTED)


async def apply_reverse_diff(uow: UnitOfWork, action_id: ActionId) -> int:
    """Применить обратный дифф действия целиком. Возвращает число строк журнала.

    **Порядок ``id DESC`` несущий.** Одно действие могло тронуть одну и ту же
    строку дважды (второй UPDATE в том же обработчике, каскад от триггера), и
    тогда в журнале лежат два образа. Применённые в прямом порядке, они оставят
    промежуточное состояние — то, которого не было ни до действия, ни после.
    Ошибка тихая: на действиях с одним изменением обе версии дают одинаковый
    результат, и заметить её можно только на последовательности. Ровно это
    проверяет property-тест ``test_reverting_applies_its_changes_newest_first``.

    Функция публичная **намеренно**: это единственный шов, на котором свойство
    порядка проверяемо без HTTP, сессии и прав — то есть без того, что к самому
    свойству отношения не имеет.

    **Отложимые констрейнты откладываются ДО первого оператора** (довод у
    :data:`_DEFER_ALL_SQL`): обратный дифф идёт построчно, и транспозиция,
    прошедшая прямым путём одним оператором, обратным путём проходит через
    промежуточное состояние. Узел
    ``test_stage_commands.test_the_reverse_diff_of_one_reorder_restores_all_positions``
    красен без этой строки ``UniqueViolation``'ом.
    """
    cursor = await uow.execute(_CHANGES_SQL, {"action_id": int(action_id)})
    changes = [tuple(row) for row in await cursor.fetchall()]
    if not changes:
        raise CommandRejected(NOTHING_TO_REVERT)
    await uow.execute(_DEFER_ALL_SQL)
    for change in changes:
        _, table_name, _pk, op, _before, _cols = change
        # Классификация считается ДО применения, а не в `except`: после отказа
        # транзакция уже aborted, и спросить каталог политик в ней невозможно
        # (`InFailedSqlTransaction`). Читается после попытки только сам факт
        # отказа — разбор в докстроке `_neutral_conflict`.
        guarded = await _row_level_guarded(uow, str(table_name), str(op))
        try:
            await _apply_change(uow, change)
        except Exception as failure:
            # Собственный отказ механизма (`CommandRejected` от нулевого
            # `rowcount` или от расхождения со схемой) проходит здесь без
            # изменений: `sqlstate` у него нет, поэтому классификатор отдаёт
            # `None`, и `raise` пробрасывает исходное исключение.
            neutral = _neutral_conflict(
                failure, guarded=guarded, table_name=str(table_name), op=str(op)
            )
            if neutral is None:
                raise
            raise neutral from failure
    return len(changes)


def _declared_for(target: RevertTarget) -> type[Command]:
    """Команда журнала в том виде, в каком её объявила ЭТА сборка.

    Единственное место, где generic-откат опрашивает реестр: журнал бессрочен
    (D-15), а реестр команд — нет, и «команды больше нет» это отказ, а не
    вырожденный случай, который каждый вызывающий разбирает сам.
    """
    declared = registered_commands().get(target.command)
    if declared is None:
        raise CommandRejected(UNKNOWN_COMMAND)
    return declared


def _requires(target: RevertTarget) -> str:
    """Capability-половина права, которого требует откатываемое действие.

    **Откат — это выполнение обратного действия, и права нужны те же.** Без этой
    проверки менеджер, у которого есть ``action:revert``, откатил бы архивацию
    карточки (``client:delete``, право админа) или смену руководителя
    (``user:update``) — то есть выполнил бы командой отката то, чего не может
    выполнить командой. ``action:revert`` даёт право отменять **чужие** действия,
    а не право выходить за собственную модель прав.

    **Половин у права ДВЕ, и эта функция знает только первую.** Пока авторизация
    каждой команды сводилась к capability, принцип выше был полон. План
    ``01-16`` завёл первую команду, чьё право — предикат владения записью, и в
    откат перенеслась только capability-половина: ``client:update`` есть у
    каждой роли по умолчанию, поэтому обладатель временной выдачи получал чужую
    запись в постоянное владение через «Откатить» (``01-REVIEW § CR-01``).
    Вторая половина приезжает **декларацией** команды
    (``Meta.authorize``) и прогоняется :func:`revert_action` через
    ``bus.apply_declared_authorization`` — той же функцией, что и прямой путь.
    Списка имён команд внутри откатчика для этого не появилось и появиться не
    может: это ровно тот «специальный случай на команду», от которого
    generic-механизм защищает.
    """
    return _declared_for(target).Meta.capability


async def _restored_writes(uow: UnitOfWork, action_id: ActionId) -> dict[str, dict[str, Any]]:
    """Что обратный дифф собирается записать, по таблицам.

    Механизм **не знает ни одной колонки по имени** и знать не должен: он отдаёт
    объявленной авторизации «вот что сейчас будет записано», а смысл колонок —
    это знание команды о себе. Отсюда и форма: ``{полное имя таблицы: {колонка:
    значение}}``.

    Три операции журнала разбираются по-разному, и разница не косметическая:

    * ``U`` — обратный ``UPDATE`` вернёт значения ``before`` тех колонок, что
      перечислены в ``changed_cols``;
    * ``D`` — обратное действие ``INSERT``, и записывается весь образ;
    * ``I`` — обратное действие ``DELETE``: записи не происходит вовсе, и
      строка в результат не попадает.

    Читается тем же :data:`_CHANGES_SQL`, что и применение: второй запрос с тем
    же смыслом был бы вторым местом, где он может разойтись с первым.
    """
    cursor = await uow.execute(_CHANGES_SQL, {"action_id": int(action_id)})
    writes: dict[str, dict[str, Any]] = {}
    for row in await cursor.fetchall():
        _, table_name, _pk, op, before, changed_cols = tuple(row)
        image = dict(before or {})
        if str(op) == "U":
            restored = {str(name): image.get(str(name)) for name in (changed_cols or [])}
        elif str(op) == "D":
            restored = image
        else:
            continue
        writes.setdefault(str(table_name), {}).update(restored)
    return writes


@handles(RevertAction)
async def revert_action(command: RevertAction, ctx: CommandContext) -> FeedFacts:
    """Проверить, что откатывать можно, применить и оставить две отметки."""
    target = await revert_target(ctx.uow, command.action_id, lock=True)
    # Три отказа с ОДНИМ текстом и одним классом исключения:
    #  * действия нет (или оно в чужом тенанте — различить нечем);
    #  * субъект действия не виден спрашивающему. Без этой проверки откат стал бы
    #    оракулом: подставляя номера действий, можно было бы перечислить контур,
    #    не увидев ни одной записи (`T-01-14-01`);
    #  * субъект не клиент. Действия над не-клиентом в фазе 1 не откатываются:
    #    субъект в контракте команды статичен (`Subject("client", "subject_id")`),
    #    и откат обязан встать в ленту ТОЙ ЖЕ карточки.
    if (
        target is None
        or target.subject_kind != "client"
        or not target.subject_visible
        or target.subject_id != command.subject_id
    ):
        raise SubjectNotFound(SUBJECT_NOT_FOUND)

    require_capability(ctx.actor, capability(_requires(target)), command="action.revert")

    # **Вторая половина права — объявленная авторизация откатываемой команды.**
    # Место вызова несущее: он стоит ДО проверок `outcome`, `undone_by` и до
    # поиска компенсации. Актор, не имеющий права выполнить обратное действие,
    # не должен узнавать, откатано ли оно уже, — иначе откат снова становится
    # оракулом, просто о другом. Цена — один запрос к журналу на пути, который
    # всё равно откажет; она уплачена сознательно.
    #
    # Хук вызывается и для `compensatable`-команд: объявленная авторизация —
    # свойство КОМАНДЫ, а не механизма отката. `writes` у них пуст, и хук
    # решает сам.
    await apply_declared_authorization(
        ctx,
        _declared_for(target).Meta,
        AuthorizationRequest(
            subject_id=command.subject_id,
            direction="revert",
            command=None,
            writes=await _restored_writes(ctx.uow, command.action_id),
            reverting_action_id=int(command.action_id),
        ),
    )

    if target.outcome != "ok":
        raise CommandRejected(NOT_REVERSIBLE)
    if target.undone_by is not None:
        raise CommandRejected(ALREADY_UNDONE)

    compensation = _COMPENSATIONS.get(target.command)
    if target.reversibility == str(Reversibility.REVERSIBLE):
        compensation = None
    elif compensation is None:
        raise CommandRejected(NOT_REVERSIBLE)

    conflicts = await revert_conflicts(ctx.uow, command.action_id)
    if conflicts and not command.force:
        raise RevertConflictDetected(conflicts)

    if compensation is None:
        await apply_reverse_diff(ctx.uow, command.action_id)
    else:
        await compensation(ctx, target)

    await ctx.uow.execute(_UNDONE_BY_SQL, (int(ctx.action_id), int(command.action_id)))
    await ctx.uow.execute(_FEED_UNDONE_SQL, (int(ctx.action_id), int(command.action_id)))

    # **Перечень затёртого живёт в ленте, а не в `params`.** `params` пишет
    # `app.begin_action` ДО того, как конфликт вычислен, и дописать туда нечего:
    # BEFORE-триггер ревизии `0004` менять `params` запрещает. Факт выбора
    # человека (`force: true`) в `params` есть — он приехал полем команды; что
    # именно было затёрто, записывается сюда, в append-only строку ленты.
    return FeedFacts(
        title=FEED_TITLE,
        body=None,
        payload={
            "reverted_action_id": int(command.action_id),
            "reverted_command": target.command,
            "forced": command.force,
            "overwrote": [
                {
                    "change_id": conflict.conflicting_change_id,
                    "action_id": conflict.conflicting_action_id,
                    "actor": conflict.display_name,
                    "cols": conflict.overlapping_cols,
                }
                for conflict in conflicts
            ],
        },
    )
