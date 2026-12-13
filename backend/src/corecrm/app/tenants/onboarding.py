"""Проход ``create_tenant``: изолированный работающий контур ОДНОЙ операцией (план ``11-08``).

**Критерий 1 фазы дословно:** администратор получает изолированный работающий
контур одной операцией, без DDL и без ветки кода. Проход собирает шесть команд
пяти планов (``tenant.create`` — ``11-06``, ``user.create`` и ``pipeline.create`` —
``11-07``, ``agent.policy_set`` — фаза 6, ``agent.account_create`` — ``11-22``,
``task_stage.init`` — ``12.2-03``) в одну операцию с тремя исходами и объявленным
составом. Собственных вставок у прохода НОЛЬ: каждая часть ложится командой через
шину — со строкой ``app.action_log``, образом ``audit.change_log`` и правом, — то есть
тем же путём, каким её положил бы человек из интерфейса.

## Состав объявлен списком, а не подразумевается

«Работающий контур» — не пустая строка в таблице (``11-CONTEXT § Specific Ideas``).
Что именно входит, названо константой :data:`CONTOUR_PARTS`, у каждой части —
довод, и узел сверяет её с тем, чем тенант владеет после прохода, ЗАПРОСАМИ по
таблицам. Что НЕ входит, названо тоже — :data:`OUTSIDE_THE_CONTOUR`: каналы
подключаются конфигурацией контура отдельно, и тенант без каналов работоспособен.

**Служебная учётка агента — последняя часть состава (шестая до плана ``12.2-05``), по
решению владельца** (``D-11-14``,
2026-11-04). Процесс агента ищет её по роли (``cli._AGENT_ACTOR_SQL``) и без неё ход в
контуре не начинает (``AgentAccountMissing``, журнал контура —
``agent.account_missing`` на каждую выдачу). Кладёт её команда
``agent.account_create`` (план ``11-22``): без пароля и неактивную, правом
``user:create`` администратора, только с поверхности ``api``. ``user.create``
агентских ролей по-прежнему не принимает (``T-11-07-03``). Учётка ложится
ПОСЛЕДНЕЙ, после воронки, актором-человеком первого администратора.

**Контур, заведённый до плана ``11-22`` (пять частей), достраивается тем же
глаголом.** Повторный ``tenant create`` у такого контура — третий исход: факты
говорят, что учётки агента нет, поколение то же (строка реестра есть), команды
уходят с теми же ключами, положенные части отвечают исходом первой доставки, и
``completed == ("agent_account",)``. Пароль администратора не печатается и не
меняется — администратор уже был. Это и есть путь для контуров, уже заведённых в
поставке: ни миграции данных, ни шага оператора вставкой владельца.

**Учётку агента и этапы задач проход НЕ шлёт, если их факт уже есть, — две такие
части.** Ключи остальных частей принадлежат только проходу, и повтор отвечает исходом
первой доставки. Учётку агента законно кладут и другие пути — сид, прежняя
поставка, команда администратора своим ключом, — и команда ответила бы им
``AGENT_ACCOUNT_EXISTS``: отказ прохода на контуре, где часть ЕСТЬ.

**Этапы доски задач — седьмая часть, после воронки и до учётки агента (план
``12.2-05``, критерий 1 § Phase 12.2).** Кладёт их ``task_stage.init`` — четыре имени
``DEFAULT_TASK_STAGE_NAMES`` одной транзакцией, последний финальный. Их законно кладут и
другие пути: ревизия ``0055`` — каждому контуру, жившему до неё, сид и раздел ``[tasks]``
файла контура. Поэтому команда части уходит только при нуле живых этапов, а её отказ
``STAGES_EXIST`` (этапы легли другим путём между чтением фактов и командой) читается как
«уже было». Контур, положенный проходом шести частей после ``0055``, достраивается тем же
глаголом ровно этой частью: ключ ``onboarding_key(slug, поколение, "task_stages")`` прежним
проходом не израсходован. Порта, как у воронки, у части нет: команда одна, и общая точка
входа — сама команда (``cli.init_task_stages`` для сида зовёт ту же).

## Три исхода, и все три законны

Форма ``cli.init_pipeline`` — скопирована по свойствам, а не по духу:

1. **контура нет** — заводится целиком;
2. **контур есть со всеми частями** — не делается НИЧЕГО (``already``): ни одной
   команды, ни одной строки журнала;
3. **контур есть наполовину** (прерванный прогон или контур пяти частей до
   ``11-22``) — отправляются ВСЕ команды с теми же ключами (учётка агента — только
   если её нет, абзац выше): уже положенные части отвечают исходом первой
   доставки, а не отказом, недостающие ложатся, и их имена возвращаются в
   ``completed``.

**Третий исход дороже, чем у воронки.** Половина онбординга — это контур с ролями
и без людей: строка реестра занимает слаг навсегда, войти в контур некому, и
повторный прогон, отвечающий «контур уже заведён», оставил бы его таким. Поэтому
прерванный прогон ДОСТРАИВАЕТСЯ, а не отказывает.

## Ключи — от ИМЕНИ и поколения, а не ``uuid4``

``tenant-create:{slug}:{поколение}`` и ``tenant-create:{slug}:{поколение}:{часть}``
(:func:`onboarding_key`). От имени — затем же, зачем у ``_default_stage_key``:
прогон, прерванный после первой команды, получает на неё ИСХОД первой доставки, а
не отказ ``CONTOUR_TAKEN``. Отказ и «уже сделано» — разные ответы.

**Поколение — замер ``11-07``, перенесённый сюда до того, как он случился.** Журнал
бессрочен (D-15) и переживает стирание контура (``loader.wipe_tenant``), а
идентификатор контура выводится из слага (:func:`contour_id_for`). Ключ «слаг»
был бы израсходован первым воплощением контура навсегда: снятый и заведённый
заново контур получал бы исход доставки, чьих строк больше нет. Поколение — число
успешных ``tenant.create`` этого контура в журнале плюс одно, если строки реестра
сейчас нет: у прерванного прогона и у его продолжения оно одно и то же.

**Снятый контур тем же слагом заново НЕ заводится (CR-02 ревью фазы 11).** Тенант
определяется только колонкой ``tenant_id``, и для идентификатора, выведенного из
слага, «воплощения одного слага» — ОДИН тенант: второе воплощение читало бы под
своей RLS бессрочные ``app.action_log`` и ``audit.change_log`` первого — команды,
параметры и полные образы строк прежнего заказчика, — а лента агента и расписание
дайджеста считались бы от его строк. Поэтому проход отказывает
(:data:`CONTOUR_LIVED_HERE`) до первой команды, когда строки реестра нет, а
успешный ``tenant.create`` этого идентификатора в журнале есть. Поколение в ключах
остаётся рубежом против исхода чужой доставки, но второго воплощения проход
больше не рождает. **Решение владельца 2026-11-08 (``D-11-43``): отказ — ограничение
поставки.** Слаг, однажды заведённый проходом, после уборки занят навсегда; оператор,
заводящий того же заказчика снова, выбирает новое машинное имя. Идентификатора со
случайной частью и продолжения по ``--tenant-id`` нет и не будет без нового решения.

## Идентификаторы субъектов — случайные при рождении, ПРОЧИТАННЫЕ при продолжении

Повтор доставки обязан нести ТОТ ЖЕ субъект, иначе исход первой доставки ссылался
бы на человека, которого продолжение не знает. Но выводить его из слага нельзя
(CR-01 ревью фазы 11): первичные ключи ``app.app_user`` и ``app.agent_policy``
ГЛОБАЛЬНЫ, идентификатор строки ``user.create``/``agent.account_create``/
``agent.policy_set`` приходит от вызывающего, и администратор ЛЮБОГО контура,
посчитав открытым алгоритмом идентификаторы будущего контура, занимал их у себя
заранее — заведение чужого контура вставало навсегда, а ответ «занято» говорил,
что контур с таким слагом уже живёт.

Поэтому администратор нового воплощения получает ``uuid4`` — до появления контура
его не знает никто, — а продолжение прерванного прогона читает его из строки
журнала ``tenant.create`` этого воплощения: она ложится ПЕРВОЙ,
системным актором с этим идентификатором (абзац об акторе ниже), и находится по
ключу ``onboarding_key(slug, поколение, "contour")`` (:func:`_founder_of`).
**Решает журнал, а не прогон** (WR-204 ревью фазы 11): после ``tenant.create``
основатель перечитывается ВСЕГДА. Два прогона одного слага, оба прочитавшие
«контура нет», несут разные ``uuid4``; повтор ``tenant.create`` отдаёт исход
первой доставки, и проигравший без перечитывания клал бы дальше части от
человека, которого нет.
Ревизия политики и учётка агента выводятся из идентификатора администратора
(:func:`_subject_id`) — так же непредсказуемы до контура и так же стабильны между
прогоном и продолжением.

## Актор — решение, и оно принято здесь

До ``user.create`` команды идут актором ``kind="system"`` с идентификатором
БУДУЩЕГО первого администратора, объявленным проходом до первой команды, и с
правами ``capabilities_of(Role.ADMIN)``. После ``user.create`` проход переключается
на ``kind="human"`` с тем же идентификатором — ровно как ходит ``init_pipeline``.

Довод. «Человеком» того, кого ещё нет, звать нельзя: в бессрочном журнале строка
``actor_kind = 'human'`` с идентификатором, которому не соответствует ни одна
учётка, — запись о поступке несуществующего человека. Системный актор с ПУСТЫМИ
правами шина отвергает fail-closed, а набор прав, выписанный здесь вручную, был бы
вторым местом, где права выдаются, — поэтому права берутся из той же декларации,
что получит администратор (``DEFAULT_ROLES``). Идентификатор — администратора, а не
служебный: журнал заведения контура читается его первым человеком как ЕГО
история, и связь «кто завёл» не теряется после переключения.

**Цена названа:** ревизия 1 политики агента получает ``created_by`` первого
администратора, тогда как сид кладёт её без автора («онбординг не является
действием администратора», ``seed/generator.py``). Разница не случайна: сид кладёт
строку мимо действия, и автора у неё нет вовсе; здесь действие ЕСТЬ, и его актор
назван — команда берёт автора из актора по построению (``agent_policy_set.py``).

## Роль прогона — прикладная, и это проверяется, а не только советуется

Проход идёт ПРИКЛАДНОЙ ролью, как ``pipeline init``, а не ролью-владельцем, как сид.
``corecrm_owner`` — суперпользователь с ``rolbypassrls = t`` (``D-10-36``), и
онбординг, построенный на ``with check`` политики ``app.tenant``, на двери,
проверяющей GUC, и на RLS-сужении запросов этого модуля, под владельцем не
проверял бы ничего из этого — а запросы без предиката по тенанту (§ 3.1
``11-PATTERNS``: изоляцию делает RLS, второй предикат был бы вторым её домом)
считали бы роли и людей ВСЕГО кластера. Поэтому первым чтением проход спрашивает
``pg_roles`` и роль, обходящую RLS, отвергает объявленным текстом
(:data:`RUN_AS_BYPASS`) до первой команды.

## Почему порты в сигнатуре, а не импорты

Хешер пароля (``PASSWORDS``) живёт в ``adapters``, проход воронки
(``init_pipeline``) — в ``cli``. Замер плана: прямой импорт обоих из этого модуля
дал ``Contracts: 3 kept, 2 broken`` — «``corecrm.app.tenants.onboarding ->
corecrm.adapters.security.passwords``» и цепочки ``app -> cli -> psycopg`` и т. д.
Поэтому хешер приезжает портом ``PasswordHasher`` (форма ``11-07``), а воронка —
аргументом ``lay_pipeline``: единственный вызывающий в продукте (подкоманда
``tenant create``) подаёт ``init_pipeline`` — ТУ ЖЕ точку входа, а не вторую, и узел
стоит на том, что подаётся именно она.

## Транзакции разные, и это объявлено

Чтение состава — транзакция шины (:meth:`CommandBus.unit_of_work_for`) актором
онбординга; каждая команда — своя транзакция шины; воронка — транзакции
``init_pipeline``; итоговые числа — ещё одно чтение. Одной транзакции на весь проход
нет и быть не может: шина владеет своей транзакцией и внешней не принимает. Именно
поэтому прерванный прогон существует как состояние, и третий исход — не
теоретический.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Final, LiteralString, Protocol

from pydantic import ValidationError

from corecrm.app.bus import CommandBus, CommandOutcome, CommandRejected, Transactor
from corecrm.app.commands.agent_account_create import CreateAgentAccount
from corecrm.app.commands.agent_policy_set import SetAgentPolicy
from corecrm.app.commands.task_stage_init import STAGES_EXIST, InitTaskStages
from corecrm.app.commands.tenant_create import (
    CreateTenant,
    validate_contour_name,
    validate_slug,
)
from corecrm.app.commands.user_create import CreateUser
from corecrm.app.defaults import capabilities_of
from corecrm.app.failures import contour_deleted
from corecrm.app.policy import (
    DEFAULT_POLICY_DEFAULT_MODE,
    DEFAULT_POLICY_PAUSED,
    DEFAULT_POLICY_RULES,
)
from corecrm.app.ports import PasswordHasher, UnitOfWork
from corecrm.app.queries.pipeline import pipeline_stages
from corecrm.app.tasks.stages import DEFAULT_TASK_STAGE_NAMES
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

__all__ = [
    "CONTOUR_LIVED_HERE",
    "CONTOUR_PARTS",
    "OUTSIDE_THE_CONTOUR",
    "RUN_AS_BYPASS",
    "ContourPart",
    "LaidPipeline",
    "OnboardingRefused",
    "Progress",
    "TenantCreateReport",
    "contour_id_for",
    "create_tenant",
    "onboarding_key",
]


# ---------------------------------------------------------------------------
# Состав контура
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ContourPart:
    """Часть работающего контура: имя, что читает человек, где она лежит и зачем она."""

    #: Машинное имя — им часть называется в ``completed`` и в ключе идемпотентности.
    name: str
    #: Что печатается человеку.
    title: str
    #: Таблицы, в которых часть лежит. Узел состава считает строки ИМЕННО здесь.
    tables: tuple[str, ...]
    #: Довод: без чего контур не работает, если этой части нет.
    why: str


#: Состав изолированного работающего контура — СПИСКОМ, в порядке, в котором части
#: ложатся. Узел ``test_tenant_create.py`` читает этот список и сверяет его с тем,
#: чем тенант владеет после прохода; второй копии в узле нет (довод ``10-11``:
#: второй список и есть второй дом).
CONTOUR_PARTS: Final[tuple[ContourPart, ...]] = (
    ContourPart(
        name="contour",
        title="строка контура",
        tables=("app.tenant",),
        why=(
            "Без строки реестра у контура нет ни имени для верхней панели, ни часового "
            "пояса, по которому считаются дайджест и сроки задач, а внешние ключи "
            "каждой таблицы контура некуда направить"
        ),
    ),
    ContourPart(
        name="roles",
        title="роли с правами",
        tables=("app.role", "app.role_capability"),
        why=(
            "Права — данные, а не код: без ролей ни один человек контура не получает "
            "ни одного права, и шина отвергает каждое действие fail-closed. Кладёт их "
            "дверь провижининга внутри tenant.create, одной транзакцией со строкой "
            "реестра"
        ),
    ),
    ContourPart(
        name="admin",
        title="первый администратор",
        tables=("app.app_user", "app.user_subtree"),
        why=(
            "Без человека с ролью admin в контур некому войти и некому завести "
            "следующих людей; замыкание дерева подчинения кладёт триггер, и без него "
            "администратор не видит ни одной записи своего контура"
        ),
    ),
    ContourPart(
        name="agent_policy",
        title="политика агента, ревизия 1",
        tables=("app.agent_policy",),
        why=(
            "Контур без строки политики получает deny на всё и молча, а дефолтная "
            "ревизия называет пороги поимённо — в том числе deny для отправки письма, "
            "второй рубеж рядом с валидатором команды политики"
        ),
    ),
    ContourPart(
        name="pipeline",
        title="воронка с generic-стадиями",
        tables=("app.pipeline", "app.stage"),
        why=(
            "Доска сделок читает живую воронку контура и без неё отвечает «воронки "
            "нет»; generic-стадии — предпосылка приёмки плотности, а имена стадий "
            "живут на сервере, а не во фронтенде"
        ),
    ),
    ContourPart(
        name="task_stages",
        title="этапы доски задач",
        tables=("app.task_stage",),
        why=(
            "Новая задача встаёт в начало первого рабочего этапа, закрытая — на финальный: "
            "без этапов task.create и task.close отвечают «негде встать», а доска задач "
            "пуста. Четыре родовых имени живут на сервере и ложатся командой task_stage.init "
            "одной транзакцией — полукомплекта не бывает"
        ),
    ),
    ContourPart(
        name="agent_account",
        title="служебная учётка агента",
        tables=("app.app_user",),
        why=(
            "Процесс агента ищет актора хода по роли agent и без учётки хода в контуре "
            "не начинает: ни предложений, ни дайджеста, а журнал контура пишет "
            "agent.account_missing на каждую выдачу события. Учётка без пароля и "
            "неактивна — войти ею нельзя"
        ),
    ),
)

#: Таблицы, которые загрузчик сида кладёт тенанту (``loader._INSERTS``), а проход —
#: НЕТ, и почему. Список держит узел: новая конфигурационная таблица контура,
#: появившаяся у сида, обязана попасть либо в состав, либо сюда, — иначе состав
#: разойдётся с тем, что на самом деле нужно, молча.
OUTSIDE_THE_CONTOUR: Final[Mapping[str, str]] = {
    "app.mailbox": (
        "ящик — конфигурация канала email: контур без ящика работает, а экран "
        "настроек почты говорит, что ящик не подключён"
    ),
    "app.noise_rule": ("правила шума принадлежат ящику: без ящика им нечего классифицировать"),
    "app.messenger_channel": (
        "мессенджер подключается отдельным глаголом `corecrm channel set` (включение и "
        "путь к секрету), а класс организации по 41-ФЗ объявляет `corecrm tenant "
        "configure` командой `tenant.set_legal_class` — не умолчание прохода"
    ),
    "app.telephony_config": (
        "отсутствие строки — объявленное состояние «канал не настроен» (Экран 33), "
        "а текст уведомления, срок хранения записи и АТС решает заказчик, а не поставка: "
        "их объявляет `corecrm tenant configure` частью «Телефония» (`tenant.set_telephony`)"
    ),
}


# ---------------------------------------------------------------------------
# Отказы и отчёт
# ---------------------------------------------------------------------------


class OnboardingRefused(RuntimeError):
    """Онбординг не начат или остановлен с человеческой причиной.

    ``RuntimeError`` — та же форма, что у ``init_pipeline``: подкоманда превращает
    его в строку и код ``EX_CONFIG``, а не в трассу.
    """


#: Прогон ролью, обходящей RLS. Текст называет причину, а не правило: человек,
#: прочитавший «нельзя», ищет обход; прочитавший «ничего не проверено», берёт
#: нужную роль.
RUN_AS_BYPASS: Final = (
    "проход запущен ролью, которая обходит RLS (суперпользователь или BYPASSRLS): "
    "под ней изоляция нового контура не проверена бы ничем. Запускайте прикладной "
    "ролью — `bin/corecrm tenant create` делает это контейнером api"
)

#: Умолчание часового пояса у колонки — не строковый литерал.
TIMEZONE_DEFAULT_UNREADABLE: Final = (
    "умолчание часового пояса у колонки app.tenant.timezone — не строка; назовите часовой пояс явно"
)

#: Под этим машинным именем уже жил контур: строки реестра нет, а журнал его
#: воплощения остался (CR-02). Текст называет причину и лекарство — другое имя.
CONTOUR_LIVED_HERE: Final = (
    "под этим машинным именем уже жил контур, и его бессрочный журнал остался: "
    "новый контур увидел бы чужую историю. Выберите другое машинное имя"
)

#: Контур под этим машинным именем удалён: строка реестра — надгробие (ревизия ``0047``,
#: критерий 10 § Phase 12.1). Без отказа проход засчитал бы надгробие частью «контур» и стал
#: бы достраивать роли удалённого (Pitfall 9 исследования ``12.1``).
CONTOUR_DELETED: Final = "контур «{slug}» удалён — машинное имя занято навсегда"

#: Повтор, чья первая доставка ещё выполняется.
STILL_RUNNING: Final = (
    "соседний прогон того же контура ещё выполняет это действие — повторите позже"
)


class Progress(Protocol):
    """Кому сообщать о части сразу, как только её судьба решена.

    ``laid=True`` — часть положил ЭТОТ прогон; ``False`` — она уже была. Сообщение
    приходит сразу после команды части, а не в конце прохода: человек, у которого
    прогон прервался на следующей части, обязан увидеть, что уже достроено.
    """

    def __call__(self, part: ContourPart, *, laid: bool) -> None: ...


class LaidPipeline(Protocol):
    """Что проход воронки сообщает о себе — ровно то, что нужно онбордингу."""

    @property
    def already(self) -> bool: ...

    @property
    def created(self) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class TenantCreateReport:
    """Что сделал прогон. Числа сняты с БАЗЫ итоговым чтением, а не посчитаны проходом."""

    tenant_id: uuid.UUID
    slug: str
    display_name: str
    timezone: str
    admin_id: uuid.UUID
    admin_email: str
    #: Служебная учётка агента — та, которую найдёт процесс агента (по роли).
    agent_id: uuid.UUID
    roles: int
    policy_revisions: int
    stages: int
    #: Живые этапы доски задач (план ``12.2-05``) — числом с базы, как и прочие величины.
    task_stages: int
    #: ``True`` — контур был заведён целиком, прогон не отправил ни одной команды.
    already: bool
    #: Имена частей, которые положил ЭТОТ прогон, в порядке :data:`CONTOUR_PARTS`.
    completed: tuple[str, ...]


# ---------------------------------------------------------------------------
# Ключи и идентификаторы
# ---------------------------------------------------------------------------

#: Пространство имён идентификаторов онбординга. Своё, а не ``NAMESPACE_OID`` сида:
#: идентификатор контура, выведенный из слага, не должен совпасть с идентификатором,
#: который сид выводит из того же слага своим генератором.
_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://tenant-create")

#: Идентификатор пустоправного актора, которым проход ЧИТАЕТ состав. Ни одной
#: строки он не пишет и в журнал не попадает: журнал пишет только шина, а читающая
#: транзакция действия не начинает.
_READER_ID: Final = uuid.uuid5(_NAMESPACE, "reader")


def contour_id_for(slug: str) -> uuid.UUID:
    """Идентификатор контура — из его машинного имени.

    Выводится, а не выбирается случайно: прикладная роль под RLS не видит чужих
    строк реестра и найти «свой» контур по слагу не может, а продолжение
    прерванного прогона обязано попасть в ТОТ ЖЕ контур.
    """
    return uuid.uuid5(_NAMESPACE, f"tenant:{slug}")


def onboarding_key(slug: str, incarnation: int, part: str) -> str:
    """Ключ идемпотентности части — от слага, поколения контура и имени части."""
    return f"tenant-create:{slug}:{incarnation}:{part}"


def _subject_id(admin_id: uuid.UUID, part: str) -> uuid.UUID:
    """Идентификатор субъекта части — из идентификатора администратора воплощения.

    Тот же у прогона и у его продолжения (администратор у них один), и
    непредсказуем до появления контура: администратор нового воплощения —
    ``uuid4`` (абзац докстроки модуля).
    """
    return uuid.uuid5(_NAMESPACE, f"{admin_id}:{part}")


# ---------------------------------------------------------------------------
# Чтение состава
# ---------------------------------------------------------------------------
#
# Предиката по тенанту в запросах НЕТ — его делает RLS (``11-PATTERNS § 3.1``).
# Прогон ролью, обходящей RLS, отвергается первым чтением, а не тихо считает
# весь кластер.

_BYPASS_SQL: Final[LiteralString] = (
    "select rolsuper or rolbypassrls from pg_catalog.pg_roles where rolname = current_user"
)
#: ``deleted_at`` читается, чтобы ОТКАЗАТЬ надгробию (перепись читателей реестра —
#: ``tests/boundary/test_tenant_enumerators.py``, исключение с доводом).
_CONTOUR_SQL: Final[LiteralString] = (
    "select slug, display_name, timezone, deleted_at is not null from app.tenant where id = %s"
)
_INCARNATIONS_SQL: Final[LiteralString] = (
    "select count(*) from app.action_log where command = %s and outcome = 'ok'"
)
_ROLES_SQL: Final[LiteralString] = "select count(*) from app.role"
_ADMIN_SQL: Final[LiteralString] = (
    "select u.id, u.email from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where r.code = %s order by u.created_at, u.id limit 1"
)
_POLICIES_SQL: Final[LiteralString] = "select count(*) from app.agent_policy"
#: Факт части «этапы доски задач» — число ЖИВЫХ этапов. Убранный этап частью не считается, но
#: контура «только убранные» не бывает: финальный не убирается, последний рабочий — тоже.
_TASK_STAGES_SQL: Final[LiteralString] = (
    "select count(*) from app.task_stage where archived_at is null"
)

#: Актор строки ``tenant.create`` этого воплощения — идентификатор его первого
#: администратора (решение по актору, докстрока модуля). Ключ несёт поколение,
#: поэтому строка прежнего воплощения сюда не попадает.
_FOUNDER_SQL: Final[LiteralString] = (
    "select actor_id from app.action_log"
    " where command = %s and idempotency_key = %s and outcome = 'ok'"
    " order by id limit 1"
)

#: Умолчание колонки — ОДИН дом величины. Читается из каталога, а не повторяется
#: литералом: команда ``tenant.create`` умолчания не держит ровно по этой причине.
_TIMEZONE_DEFAULT_SQL: Final[LiteralString] = (
    "select column_default from information_schema.columns"
    " where table_schema = 'app' and table_name = 'tenant' and column_name = 'timezone'"
)
_STRING_DEFAULT: Final = re.compile(r"'((?:[^']|'')*)'(?:::text)?")


@dataclass(frozen=True)
class _Facts:
    contour: tuple[str, str, str] | None
    #: Строка реестра — надгробие (``deleted_at`` не пуст). Частью «контур» не считается.
    deleted: bool
    incarnations: int
    roles: int
    admin: tuple[uuid.UUID, str] | None
    agent: tuple[uuid.UUID, str] | None
    policies: int
    stages: int
    task_stages: int

    def present(self) -> frozenset[str]:
        """Какие части контура в базе уже есть — по фактам, а не по журналу."""
        found = {
            "contour": self.contour is not None and not self.deleted,
            "roles": self.roles > 0,
            "admin": self.admin is not None,
            "agent_policy": self.policies > 0,
            "pipeline": self.stages > 0,
            "task_stages": self.task_stages > 0,
            "agent_account": self.agent is not None,
        }
        return frozenset(name for name, here in found.items() if here)


async def _count(uow: UnitOfWork, sql: LiteralString, *args: object) -> int:
    cursor = await uow.execute(sql, args)
    row = await cursor.fetchone()
    return 0 if row is None else int(row[0])


async def _read_facts(uow: UnitOfWork, tenant_id: uuid.UUID) -> _Facts:
    cursor = await uow.execute(_CONTOUR_SQL, (str(tenant_id),))
    contour = await cursor.fetchone()
    cursor = await uow.execute(_ADMIN_SQL, (Role.ADMIN.value,))
    admin = await cursor.fetchone()
    # Учётка агента — тем же запросом с кодом своей роли: по роли, как её ищет
    # процесс агента, а не по почте, которую положила команда.
    cursor = await uow.execute(_ADMIN_SQL, (Role.AGENT.value,))
    agent = await cursor.fetchone()
    view = await pipeline_stages(uow)
    return _Facts(
        contour=None if contour is None else (str(contour[0]), str(contour[1]), str(contour[2])),
        deleted=contour is not None and bool(contour[3]),
        incarnations=await _count(uow, _INCARNATIONS_SQL, CreateTenant.Meta.name),
        roles=await _count(uow, _ROLES_SQL),
        admin=None if admin is None else (uuid.UUID(str(admin[0])), str(admin[1])),
        agent=None if agent is None else (uuid.UUID(str(agent[0])), str(agent[1])),
        policies=await _count(uow, _POLICIES_SQL),
        stages=0 if view is None else len(view.stages),
        task_stages=await _count(uow, _TASK_STAGES_SQL),
    )


async def _founder_of(uow: UnitOfWork, slug: str, incarnation: int) -> uuid.UUID | None:
    """Первый администратор воплощения — актор его ``tenant.create``, ПРОЧИТАННЫЙ из журнала.

    ``None`` — строки нет: воплощение ещё не рождено либо контур положен не проходом
    (например, сидом). Единственный дом ответа «кто основатель»: проход спрашивает
    его до команд (продолжению — тот же субъект) и после ``tenant.create`` (соседний
    прогон, положивший контур первым, — WR-204 ревью фазы 11).
    """
    cursor = await uow.execute(
        _FOUNDER_SQL, (CreateTenant.Meta.name, onboarding_key(slug, incarnation, "contour"))
    )
    row = await cursor.fetchone()
    return None if row is None or row[0] is None else uuid.UUID(str(row[0]))


def _proposed_founder(facts: _Facts, journal: uuid.UUID | None) -> uuid.UUID:
    """Кем прогон ПРЕДЛАГАЕТ основать воплощение — до ``tenant.create``.

    Контура нет — воплощение рождается сейчас, и идентификатор случайный. Контур
    есть — основатель из журнала. Контур без такой строки (положен не проходом)
    достраивать нечем: команда ``tenant.create`` ему ответит ``CONTOUR_TAKEN``, и
    поданный ей идентификатор значения не имеет. Решает не предложение, а журнал
    ПОСЛЕ ``tenant.create`` (:func:`create_tenant`, WR-204).
    """
    if facts.contour is None:
        return uuid.uuid4()
    if journal is not None:
        return journal
    return uuid.uuid4() if facts.admin is None else facts.admin[0]


async def _refuse_bypass(uow: UnitOfWork) -> None:
    cursor = await uow.execute(_BYPASS_SQL)
    row = await cursor.fetchone()
    if row is None or bool(row[0]):
        raise OnboardingRefused(RUN_AS_BYPASS)


async def _column_timezone(uow: UnitOfWork) -> str:
    cursor = await uow.execute(_TIMEZONE_DEFAULT_SQL)
    row = await cursor.fetchone()
    matched = None if row is None or row[0] is None else _STRING_DEFAULT.fullmatch(str(row[0]))
    if matched is None:
        raise OnboardingRefused(TIMEZONE_DEFAULT_UNREADABLE)
    return matched.group(1).replace("''", "'")


def _human(refusal: ValidationError) -> str:
    """Отказ валидатора — строкой для человека: поле и причина, без поданного значения."""
    return "; ".join(
        f"{'.'.join(str(item) for item in error['loc'])}: "
        f"{str(error['msg']).removeprefix('Value error, ')}"
        for error in refusal.errors(include_input=False, include_url=False)
    )


def _laid(outcome: CommandOutcome) -> bool:
    """Положила ли часть ЭТА доставка. Повтор, чья первая доставка ещё идёт, — отказ."""
    if outcome.outcome != "ok":
        raise OnboardingRefused(STILL_RUNNING)
    return not outcome.replayed


_PARTS: Final[Mapping[str, ContourPart]] = {part.name: part for part in CONTOUR_PARTS}


def _report(
    tenant_id: uuid.UUID, facts: _Facts, *, already: bool, completed: tuple[str, ...]
) -> TenantCreateReport:
    if facts.contour is None or facts.admin is None or facts.agent is None:
        raise OnboardingRefused(
            f"после прохода в контуре {tenant_id} нет строки реестра, администратора или "
            "служебной учётки агента: состав не сошёлся с объявленным"
        )
    slug, display_name, timezone = facts.contour
    return TenantCreateReport(
        tenant_id=tenant_id,
        slug=slug,
        display_name=display_name,
        timezone=timezone,
        admin_id=facts.admin[0],
        admin_email=facts.admin[1],
        agent_id=facts.agent[0],
        roles=facts.roles,
        policy_revisions=facts.policies,
        stages=facts.stages,
        task_stages=facts.task_stages,
        already=already,
        completed=completed,
    )


# ---------------------------------------------------------------------------
# Проход
# ---------------------------------------------------------------------------


async def create_tenant[Db: Transactor](
    db: Db,
    *,
    passwords: PasswordHasher,
    lay_pipeline: Callable[[Db, uuid.UUID], Awaitable[LaidPipeline]],
    slug: str,
    display_name: str,
    admin_email: str,
    admin_display_name: str,
    admin_password: str,
    timezone: str | None = None,
    tenant_id: uuid.UUID | None = None,
    progress: Progress | None = None,
) -> TenantCreateReport:
    """Завести контур со всем объявленным составом — или достроить прерванный.

    ``timezone=None`` — умолчание колонки ``app.tenant.timezone``, прочитанное из
    каталога. ``tenant_id=None`` — идентификатор, выведенный из слага
    (:func:`contour_id_for`); явный нужен узлам, а подкоманда его не подаёт.

    Имя и слаг проверяются ДО первого обращения к базе той же чистой функцией, что
    у валидатора ``tenant.create``; остальные поля — сборкой ВСЕХ команд до
    отправки первой. Отказ приходит человеку строкой, и ни одна часть контура при
    этом не ложится: отказ на третьей команде после двух положенных дал бы ровно
    тот контур с ролями и без людей, ради которого существует третий исход.
    """
    try:
        slug = validate_slug(slug)
        display_name = validate_contour_name(display_name)
    except ValueError as bad:
        raise OnboardingRefused(str(bad)) from None

    contour_id = contour_id_for(slug) if tenant_id is None else tenant_id
    rights = frozenset(str(item) for item in capabilities_of(Role.ADMIN))
    bus = CommandBus(db, passwords=passwords)

    # Актор чтения — пустоправный и только читающий (форма `_ingest_actor`):
    # идентификатор администратора ещё не выведен — он зависит от поколения, —
    # а для ЧТЕНИЯ ни человек, ни права не нужны: таблицы состава видимостью
    # поддерева не сужены, тенант ставит RLS.
    reader = Actor(
        kind="system", id=UserId(_READER_ID), tenant=TenantId(contour_id), capabilities=frozenset()
    )
    try:
        async with bus.unit_of_work_for(reader) as uow:
            await _refuse_bypass(uow)
            facts = await _read_facts(uow, contour_id)
            if facts.deleted:
                # Надгробие — до первой команды: удалённый контур не воскресает (ревизия 0047).
                raise OnboardingRefused(CONTOUR_DELETED.format(slug=slug))
            if facts.contour is None and facts.incarnations > 0:
                # Абзац докстроки модуля о снятом контуре: до первой команды.
                raise OnboardingRefused(CONTOUR_LIVED_HERE)
            column_timezone = await _column_timezone(uow) if timezone is None else timezone
            incarnation = facts.incarnations + (0 if facts.contour is not None else 1)
            admin_id = _proposed_founder(facts, await _founder_of(uow, slug, incarnation))
    except Exception as failure:
        # Транзакция удалённого контура отказывает уже на входе (ревизия ``0054``, D-12.1-21):
        # та же строка, что у надгробия, прочитанного внутри.
        if not contour_deleted(failure):
            raise
        raise OnboardingRefused(CONTOUR_DELETED.format(slug=slug)) from None

    if facts.present() == frozenset(_PARTS):
        for part in CONTOUR_PARTS:
            if progress is not None:
                progress(part, laid=False)
        return _report(contour_id, facts, already=True, completed=())

    def _cast(
        admin: uuid.UUID,
    ) -> tuple[CreateUser, SetAgentPolicy, CreateAgentAccount, Actor, Actor]:
        """Команды и акторы, зависящие от первого администратора. ``ValidationError`` — наружу."""
        admin_command = CreateUser(
            user_id=admin,
            email=admin_email,
            display_name=admin_display_name,
            role=Role.ADMIN.value,
            password=admin_password,
        )
        policy_command = SetAgentPolicy(
            policy_id=_subject_id(admin, "agent_policy"),
            paused=DEFAULT_POLICY_PAUSED,
            rules=dict(DEFAULT_POLICY_RULES),
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
        )
        agent_command = CreateAgentAccount(user_id=_subject_id(admin, "agent_account"))
        # Решение по актору — докстрока модуля: до `user.create` — системный актор с
        # идентификатором будущего администратора, после — человек с тем же.
        founder = Actor(
            kind="system", id=UserId(admin), tenant=TenantId(contour_id), capabilities=rights
        )
        person = Actor(
            kind="human", id=UserId(admin), tenant=TenantId(contour_id), capabilities=rights
        )
        return admin_command, policy_command, agent_command, founder, person

    try:
        contour_command = CreateTenant(
            contour_id=contour_id, slug=slug, display_name=display_name, timezone=column_timezone
        )
        # Этапы доски задач — от администратора не зависят: состав целиком своему контуру.
        stages_command = InitTaskStages(contour_id=contour_id, names=list(DEFAULT_TASK_STAGE_NAMES))
        admin_command, policy_command, agent_command, founder, person = _cast(admin_id)
    except ValidationError as bad:
        raise OnboardingRefused(_human(bad)) from None

    completed: list[str] = []

    def _done(names: tuple[str, ...], *, laid: bool) -> None:
        for name in names:
            if laid:
                completed.append(name)
            if progress is not None:
                progress(_PARTS[name], laid=laid)

    current = _PARTS["contour"]
    try:
        laid = _laid(
            await bus.execute(
                contour_command,
                founder,
                idempotency_key=onboarding_key(slug, incarnation, "contour"),
            )
        )
        _done(("contour", "roles"), laid=laid)

        # Основатель — актор того `tenant.create`, который ЛЁГ (WR-204 ревью фазы 11).
        # Повтор отдаёт исход первой доставки, кто бы ни был её актором, а индекс
        # идемпотентности сериализует доставку частей, а не выбор субъекта: прогон,
        # прочитавший «контура нет» до фиксации соседнего, нёс СВОЙ `uuid4` и клал
        # дальше администратора другим человеком либо политику и учётку агента
        # актором-человеком без учётки. Поэтому субъект берётся из журнала всегда.
        async with bus.unit_of_work_for(reader) as uow:
            journal = await _founder_of(uow, slug, incarnation)
        if journal is None:
            raise LookupError(
                f"tenant.create контура {contour_id} лёг, а строки его основателя в журнале"
                " нет: ключ прохода разошёлся с ключом строки"
            )
        if journal != admin_id:
            admin_id = journal
            admin_command, policy_command, agent_command, founder, person = _cast(admin_id)

        current = _PARTS["admin"]
        laid = _laid(
            await bus.execute(
                admin_command, founder, idempotency_key=onboarding_key(slug, incarnation, "admin")
            )
        )
        _done(("admin",), laid=laid)

        current = _PARTS["agent_policy"]
        laid = _laid(
            await bus.execute(
                policy_command,
                person,
                idempotency_key=onboarding_key(slug, incarnation, "agent_policy"),
            )
        )
        _done(("agent_policy",), laid=laid)
    except CommandRejected as refused:
        raise OnboardingRefused(f"{current.title}: {refused}") from refused

    # Воронка — ТОЙ ЖЕ точкой входа, что `corecrm pipeline init`, а не второй:
    # обещание докстроки `init_pipeline`, исполненное буквально. Подаёт её
    # вызывающий (довод — абзац о портах в докстроке модуля).
    try:
        pipeline = await lay_pipeline(db, contour_id)
    except CommandRejected as refused:
        raise OnboardingRefused(f"{_PARTS['pipeline'].title}: {refused}") from refused
    _done(("pipeline",), laid=not pipeline.already)

    # Этапы доски задач — командой ПРОХОДА, без порта (план 12.2-05, абзац докстроки модуля), и
    # только если их нет: этапы законно кладут и другие пути — ревизия 0055 всем, кто жил до
    # неё, сид, файл контура. Их факт — часть, которая ЕСТЬ; команда ответила бы им
    # `STAGES_EXIST`, и проход отказал бы на контуре, где часть лежит. Тот же отказ, пришедший
    # от пути, положившего этапы МЕЖДУ чтением фактов и командой, — тоже «уже было».
    laid = False
    if facts.task_stages == 0:
        try:
            laid = _laid(
                await bus.execute(
                    stages_command,
                    person,
                    idempotency_key=onboarding_key(slug, incarnation, "task_stages"),
                )
            )
        except CommandRejected as refused:
            if str(refused) != STAGES_EXIST:
                raise OnboardingRefused(f"{_PARTS['task_stages'].title}: {refused}") from refused
    _done(("task_stages",), laid=laid)

    # Учётка агента — последней и только если её нет (абзац докстроки модуля):
    # учётка, положенная сидом или прежней поставкой, — часть, которая ЕСТЬ.
    laid = False
    if facts.agent is None:
        try:
            laid = _laid(
                await bus.execute(
                    agent_command,
                    person,
                    idempotency_key=onboarding_key(slug, incarnation, "agent_account"),
                )
            )
        except CommandRejected as refused:
            raise OnboardingRefused(f"{_PARTS['agent_account'].title}: {refused}") from refused
    _done(("agent_account",), laid=laid)

    async with bus.unit_of_work_for(person) as uow:
        facts = await _read_facts(uow, contour_id)
    return _report(contour_id, facts, already=False, completed=tuple(completed))
