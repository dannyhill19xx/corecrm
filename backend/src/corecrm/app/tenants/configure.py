"""Проход ``configure_tenant``: файл слоя заказчика — в контур ЧЕРЕЗ ШИНУ, по частям (``12-15``).

Решения владельца B1 («декларативный файл применяется командой ``corecrm tenant configure``
ЧЕРЕЗ ШИНУ команд — идемпотентно и в аудит, тем же способом, что ``tenant create``»), B2, B5;
UI-SPEC фазы 12 § «Поверхность без пикселя» (порядок исполнения), § Copywriting «CLI —
``tenant configure``». Файл читает и проверяет :mod:`corecrm.app.tenants.configure_file`;
здесь — то, что требует базы, и применение.

## Форма — ``create_tenant``, по свойствам

* **Состав — списком** (:data:`CONFIGURE_PARTS`): часть, её заголовок, команды шины, таблицы
  и довод. Номера в выводе берутся из этого же списка. Порядок — 41-ФЗ, тема, стадии,
  политика, слой (UI-SPEC, открытый вопрос 5, умолчание), телефония (план ``12.1-12``: часть
  прибавлена в конец, номера прежних пяти не сдвинулись), этапы задач — последней тем же
  приёмом (план ``12.2-05``, решение B3).
* **Контур — из слага той же функцией** (``contour_id_for``), чтение — пустоправным
  актором-читателем, роль, обходящая RLS, отвергается первым запросом. Под RLS прикладной
  роли чужой контур по слагу не найти: контур проверяется чтением СВОЕЙ строки под GUC этого
  идентификатора (T-12-15-04).
* **Всё проверяется ДО первой команды** (P12-20): ошибки файла, «контура нет», живая
  стадия со сделками, которой нет в файле, столкновение ключей идентичности новой
  реализации, файл пароля АТС не по слагу этого контура — одним списком; любая — ни одной
  команды, ни одной строки ни в одной таблице.
  Сами команды тоже собираются до первой отправки (``ValidationError`` — до шины).
* **Части — командами шины от первого АКТИВНОГО администратора** (``human``, права
  ``capabilities_of(Role.ADMIN)`` — приём ``init_pipeline``): строка ``app.action_log``,
  образ ``audit.change_log`` и право у каждой (T-12-15-02). Собственных записей у прохода
  НОЛЬ.

## «Уже было так» — сравнение с состоянием ДО команды, без строки журнала

Каждая часть сравнивает файл с тем, что лежит в контуре, и при совпадении команды не шлёт:
второй прогон того же файла не пишет ни одной строки ``app.action_log``. У части слоя
«совпадение» включает КЛЮЧИ: имя реализации в конфигурации при ключах, засеянных значением
(откат ``0046`` и повторный ``upgrade``), — не «так», и часть пересчитывает (``D-12-19``).

## Ключ идемпотентности — от поколения, а не от содержимого и не ``uuid4`` (``D-12-23``)

``tenant-configure:{слаг}:{поколение контура}:{часть}:{поколение части}[:{n}]``. Поколение
части — число строк ``app.action_log`` с исходом ``ok`` команд этой части у контура на момент
чтения. Журнал бессрочен и монотонен, поэтому:

* **A → B → A** получает три разных ключа: ключ «по содержимому» ответил бы третьему прогону
  исходом ПЕРВОЙ доставки, и контур остался бы на B;
* **повтор тем же файлом после отката ``0046``** — новый ключ: прежний вернул бы исход первой
  доставки, и ``tenant.set_layer`` ключи не пересчитал бы — ровно то, от чего защищает шаг 6
  раздела RUNBOOK «Обновление версии и откат»;
* **два прогона, прочитавшие одно состояние** (прерванный и его повтор, соседние операторы),
  получают ОДИН ключ на каждую команду: второй получает исход первой доставки, а не вторую
  ревизию политики и не отказ «стадия с таким названием уже есть». ``uuid4`` здесь удвоил бы
  журнал.

Строки ``failed`` не считаются: за неудачей шина ключ не закрепляет.

## Стадии — создать, затем убрать в архив, затем упорядочить

Недостающие заводит ``stage.create`` (встают последними); живая стадия, которой нет в файле и
в которой НОЛЬ сделок, уходит в архив ``stage.archive`` без приёмника — приёмник обязателен
только при сделках (``stage_archive.py``); стадия СО сделками — отказ проверки со ссылкой на
вкладку «Воронка»: куда девать сделки, решает человек, а не декларация. Порядок ставят шаги
``stage.reorder`` (команда двигает на одну позицию), посчитанные заранее на модели живого
порядка после заведения и архивации. Создание идёт первым, поэтому последняя живая стадия не
убирается никогда. Сделки считаются по контуру целиком (``app.deal`` — только изоляция
тенанта), числом в Python: счёт ``pipeline_stages`` — видимых спрашивающему, и пустоправный
читатель увидел бы ноль.

## Этапы задач — переименовать финальный, создать, убрать, упорядочить (план ``12.2-05``)

Раздел ``[tasks] stages`` — последний элемент ФИНАЛЬНЫЙ. Другое имя финального —
``task_stage.rename`` того же этапа: финальность неизменяема, закрытые задачи стоят на нём, а
убрать его нельзя. Недостающий рабочий — ``task_stage.create`` (встаёт ПЕРЕД финальным, поэтому
модель порядка — «оставшиеся рабочие, заведённые, финальный»); живой рабочий без задач, которого
нет в файле, — ``task_stage.archive`` без приёмника; С задачами — отказ проверки с их числом и
ссылкой на вкладку «Этапы задач». Имя финального, занятое живым рабочим, и регистр, разошедшийся
с живым именем, — тоже отказы. Контур без единой строки этапов — ``task_stage.init``. Задачи
считаются ВСЕ, числом в Python, как их считает команда уборки.

## Транзакции разные, и это объявлено

Чтение — транзакция шины читателя; каждая команда — своя транзакция шины. Отказ
инфраструктуры посреди применения оставляет части, напечатанные как применённые; повтор их
не удвоит — «уже было так» и ключи поколения (UI-SPEC § «Порядок исполнения», п. 5).
"""

from __future__ import annotations

import base64
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal, LiteralString, Protocol

from pydantic import ValidationError

from corecrm.app.bus import CommandBus, CommandOutcome, CommandRejected
from corecrm.app.commands.agent_policy_set import SetAgentPolicy
from corecrm.app.commands.base import Command
from corecrm.app.commands.stage_archive import ArchiveStage
from corecrm.app.commands.stage_create import CreateStage
from corecrm.app.commands.stage_reorder import ReorderStage
from corecrm.app.commands.task_stage_archive import ArchiveTaskStage
from corecrm.app.commands.task_stage_create import CreateTaskStage
from corecrm.app.commands.task_stage_init import InitTaskStages
from corecrm.app.commands.task_stage_rename import RenameTaskStage
from corecrm.app.commands.task_stage_reorder import ReorderTaskStage
from corecrm.app.commands.tenant_create import SLUG_INVALID, CreateTenant, validate_slug
from corecrm.app.commands.tenant_set_layer import (
    IDENTITIES_SQL,
    SENDERS_SQL,
    SetTenantLayer,
    recompute_keys,
    recompute_sender_keys,
)
from corecrm.app.commands.tenant_set_legal_class import (
    LAW_CHANNELS,
    LEGAL_CLASS_NAMES,
    SetLegalClass,
)
from corecrm.app.commands.tenant_set_telephony import (
    SetTenantTelephony,
    TelephonyPbxSpec,
    pbx_password_path,
)
from corecrm.app.commands.tenant_set_theme import (
    AccentPairSpec,
    SetTenantTheme,
    TenantAccentSpec,
)
from corecrm.app.defaults import capabilities_of
from corecrm.app.failures import contour_deleted
from corecrm.app.identity_keys import exact
from corecrm.app.layer import canonicalize_collisions, layer_registry
from corecrm.app.operator_text import echoed
from corecrm.app.policy import acting_policy
from corecrm.app.ports import IdentityCanonicalizer, UnitOfWork
from corecrm.app.queries.pipeline import pipeline_stages
from corecrm.app.tenants.configure_file import (
    Checked,
    ConfigPlan,
    LayerPlan,
    PolicyPlan,
    TelephonyPlan,
    ThemePlan,
)
from corecrm.app.tenants.onboarding import STILL_RUNNING, contour_id_for
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

__all__ = [
    "ADMIN_MISSING",
    "COMMANDS_DONE",
    "CONFIGURE_PARTS",
    "CONTOUR_MISSING",
    "CONTOUR_NOT_ONBOARDED",
    "DB_DOWN_AFTER",
    "DB_DOWN_BEFORE",
    "DONE",
    "HEADER",
    "LAYER_CAUSE",
    "LOGO_REMINDER",
    "PART_NOT_BUILT",
    "PART_REFUSED",
    "PIPELINE_MISSING",
    "RUN_AS_BYPASS",
    "STAGE_CASE",
    "STAGE_HAS_DEALS",
    "STATE_WORDS",
    "TASK_FINAL_NAME_TAKEN",
    "TASK_STAGE_CASE",
    "TASK_STAGE_HAS_TASKS",
    "TELEPHONY_FILE_NOT_OWN",
    "ConfigurePart",
    "ConfigureRefused",
    "ConfigureReport",
    "PartState",
    "Progress",
    "configure_key",
    "configure_tenant",
    "refusal_without_database",
]

# ---------------------------------------------------------------------------
# Состав
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfigurePart:
    """Часть конфигурации контура: имя, заголовок, команды шины, таблицы, довод."""

    #: Машинное имя — им часть называется в ключе идемпотентности и в отчёте.
    name: str
    #: Что печатается человеку.
    title: str
    #: Команды шины, которыми часть ложится. По ним же считается поколение части.
    commands: tuple[str, ...]
    #: Таблицы, в которых часть лежит.
    tables: tuple[str, ...]
    #: Зачем часть в файле слоя.
    why: str


#: Части в порядке исполнения. Второй копии нет ни в CLI, ни в узлах.
CONFIGURE_PARTS: Final[tuple[ConfigurePart, ...]] = (
    ConfigurePart(
        name="legal_class",
        title="Класс по 41-ФЗ",
        commands=(SetLegalClass.Meta.name,),
        tables=("app.tenant_config", "app.messenger_channel"),
        why=(
            "Класс организации кодом не угадывается (B5): регулируемой организации Telegram и "
            "WhatsApp запрещены правом, и поставка обязана получить ответ, а не умолчание"
        ),
    ),
    ConfigurePart(
        name="theme",
        title="Тема",
        commands=(SetTenantTheme.Meta.name,),
        tables=("app.tenant_config", "app.tenant_logo"),
        why="Акцент и логотип заказчика на верхней панели (B2) — данными контура, а не веткой кода",
    ),
    ConfigurePart(
        name="stages",
        title="Стадии воронки",
        commands=(CreateStage.Meta.name, ArchiveStage.Meta.name, ReorderStage.Meta.name),
        tables=("app.stage",),
        why=(
            "Свою воронку заказчик приносит файлом (PLAT-02): без этой части свежий контур "
            "остался бы с шестью стадиями по умолчанию"
        ),
    ),
    ConfigurePart(
        name="agent_policy",
        title="Политика агента",
        commands=(SetAgentPolicy.Meta.name,),
        tables=("app.agent_policy",),
        why="Пороги автономности агента — ревизией политики, той же командой, что пульт",
    ),
    ConfigurePart(
        name="layer",
        title="Слой заказчика",
        commands=(SetTenantLayer.Meta.name,),
        tables=("app.tenant_config", "public.identity"),
        why=(
            "Что из установленного слоя включено ЭТОМУ контуру (A4): по умолчанию выключено "
            "всё, включение пересчитывает ключи идентичности"
        ),
    ),
    ConfigurePart(
        name="telephony",
        title="Телефония",
        commands=(SetTenantTelephony.Meta.name,),
        tables=("app.telephony_config",),
        why=(
            "Уведомление о записи, срок хранения записей и АТС контура (D-09-28): один процесс "
            "ari обслуживает АТС всех контуров и берёт АТС контура из его строки, а не из "
            "окружения; копия записи на АТС по умолчанию удаляется после проверенного "
            "присоединения"
        ),
    ),
    # План 12.2-05 (решение B3): часть прибавлена в КОНЕЦ — номера прежних шести не сдвинулись
    # (прецедент телефонии, 12.1-12).
    ConfigurePart(
        name="task_stages",
        title="Этапы задач",
        commands=(
            InitTaskStages.Meta.name,
            RenameTaskStage.Meta.name,
            CreateTaskStage.Meta.name,
            ArchiveTaskStage.Meta.name,
            ReorderTaskStage.Meta.name,
        ),
        tables=("app.task_stage",),
        why=(
            "Свои этапы доски задач заказчик приносит файлом, как и воронку: без этой части "
            "контур остался бы с четырьмя этапами по умолчанию; последний этап файла — "
            "финальный, задача на нём закрыта"
        ),
    ),
)

_PARTS: Final[Mapping[str, ConfigurePart]] = {part.name: part for part in CONFIGURE_PARTS}

#: Части из нескольких команд: ключ каждой — с номером шага (``configure_key(…, step)``).
_STEPPED_PARTS: Final[frozenset[str]] = frozenset({"stages", "task_stages"})

# ---------------------------------------------------------------------------
# Строки оператора — вывод (stdout)
# ---------------------------------------------------------------------------

type PartState = Literal["applied", "already", "absent"]

#: Состояние части словами (UI-SPEC § Copywriting «Состояние части»).
STATE_WORDS: Final[Mapping[PartState, str]] = {
    "applied": "применено этим прогоном",
    "already": "уже было так",
    "absent": "в файле нет — не тронуто",
}

#: Заголовок прогона: контур из ``--slug``, путь — как его набрал оператор (P12-27).
HEADER: Final = "контур «{slug}», файл {path}"

#: Строка части: «{Часть} — {что} — {состояние}». Номер и префикс ставит CLI.
_PART_LINE: Final = "{title} — {what} — {state}{was}"

#: Часть, которой в файле нет.
_ABSENT_LINE: Final = "{title} — {state}"

#: Класс по 41-ФЗ — что объявлено. Имена классов — один дом с командой и ``channel set``.
_LEGAL_WHAT: Final[Mapping[bool, str]] = {
    True: f"{LEGAL_CLASS_NAMES[True]}: Telegram и WhatsApp запрещены правом",
    False: f"{LEGAL_CLASS_NAMES[False]}: Telegram и WhatsApp правом не запрещены",
}

#: Класс СМЕНИЛСЯ — строка называет прежнее значение (снятие правового запрета видно).
_LEGAL_WAS: Final = " (было: {name})"

_THEME_BOTH: Final = "акцент светлой и тёмной темы, логотип: ширина {width}, высота {height}"
_THEME_ACCENT: Final = "акцент светлой и тёмной темы, без логотипа"
_THEME_LOGO: Final = "логотип: ширина {width}, высота {height}, акцент по умолчанию"
_THEME_RESET: Final = "снята, вернулось оформление по умолчанию"

#: Напоминание о логотипе (P12-09, решение владельца) — под частью темы, когда ЭТОТ прогон
#: поставил новый логотип; при «уже было так» не печатается.
LOGO_REMINDER: Final = "логотип стоит на панели как есть — проверьте его на тёмном и светлом фоне"

#: Стадии: сколько, что заведено и что убрано в архив — поимённо.
_STAGES_WHAT: Final = "стадий: {count} в порядке файла, заведено: {created}, в архив: {archived}"
_NONE: Final = "нет"

#: Этапы задач: сколько, какой финальный, что заведено и что убрано — поимённо (план ``12.2-05``).
_TASK_STAGES_WHAT: Final = (
    "этапов: {count} в порядке файла, финальный: «{final}», заведено: {created}, убрано: {archived}"
)

#: Политика агента.
_POLICY_WHAT: Final = (
    "порог по умолчанию: {default_mode}, поимённых порогов: {rules}, на паузе: {paused}"
)
_YES_NO: Final[Mapping[bool, str]] = {True: "да", False: "нет"}

#: Слой заказчика (UI-SPEC § Copywriting «Часть слоя»).
_LAYER_WHAT: Final = "инструментов включено: {tools}, канонизация идентичности: {canonicalize}"
_LAYER_EXACT: Final = "точная, как записано"
_LAYER_NOTHING: Final = "ничего не включено, всё из слоя у контура выключено"

#: Телефония (план ``12.1-12``). Числительные — формой с двоеточием, без согласования.
_TELEPHONY_PBX: Final = "АТС {host}:{port}, приложение {app}, пользователь {username}"
_TELEPHONY_NO_PBX: Final = "АТС не настроена — приёмник звонков контур не обслуживает"
_TELEPHONY_WHAT: Final = "{pbx}; срок хранения записей, дней: {days}; копия записи на АТС: {copy}"
_TELEPHONY_COPY: Final[Mapping[bool, str]] = {
    False: "удалять после проверенного присоединения",
    True: "оставлять на АТС",
}

#: Итог (UI-SPEC дословно).
DONE: Final = "готово — применено частей: {applied}, уже было так: {already}, не тронуто: {absent}"

#: Сколько команд шины исполнил прогон: ровно столько новых строк ``app.action_log``.
COMMANDS_DONE: Final = "команд шины исполнено: {count} — по строке журнала действий на каждую"

# ---------------------------------------------------------------------------
# Строки оператора — отказы (stderr, код 78)
# ---------------------------------------------------------------------------

#: Контура с таким слагом нет. Входит в счёт ошибок наравне с ошибками файла.
CONTOUR_MISSING: Final = "контура «{slug}» нет — проверьте машинное имя"

#: Контур есть, но заложен НЕ проходом ``tenant create`` (``D-12-38``, критерий 26 § Phase 12.1):
#: контур ``corecrm seed`` (демо-контур разработки, демо-установка) — его идентификатор от
#: генератора сида, а не от слага, — либо строка реестра под выведенным идентификатором без строки
#: ``tenant.create``/``ok``. Файл к нему не применяется (решение владельца, вариант «в» записи;
#: флаг ``--contour-id`` отложен): части исполнял бы проход, чьих поколений журнал контура не
#: знает. Входит в счёт ошибок, как и «контура нет».
CONTOUR_NOT_ONBOARDED: Final = (
    "контур «{slug}» заложен не командой tenant create — файл к нему не применяется"
)

#: Контур удалён: строка реестра — надгробие (ревизия ``0047``, критерий 10 § Phase 12.1).
#: Отдельная строка, а не «контура нет»: имя занято навсегда, и проверять его бесполезно.
CONTOUR_DELETED: Final = (
    "контур «{slug}» удалён — машинное имя занято навсегда; файл к нему не применяется"
)

#: Контур есть, АКТИВНОГО администратора нет — части некому исполнить (контур положен не
#: проходом, или все администраторы выключены): журнал назвал бы автором учётку, которая
#: действовать не может (WR-B06).
ADMIN_MISSING: Final = (
    "в контуре «{slug}» нет активного администратора — части исполнять некому: журнал "
    "назвал бы автором учётную запись, которая действовать не может; верните контуру "
    "активного администратора и повторите прогон"
)

#: Прогон ролью, обходящей RLS.
RUN_AS_BYPASS: Final = (
    "прогон запущен ролью, которая обходит RLS (суперпользователь или BYPASSRLS) — под ней "
    "изоляция контура не проверена бы ничем; запускайте прикладной ролью: bin/corecrm tenant "
    "configure делает это контейнером api"
)

#: В файле есть стадии, а живой воронки у контура нет.
PIPELINE_MISSING: Final = (
    "pipeline: у контура нет живой воронки — стадии ставить некуда; заведите её командой "
    "corecrm pipeline init"
)

#: Название из файла совпадает с живой стадией только без учёта регистра.
STAGE_CASE: Final = (
    "{path}: стадия «{name}» в контуре называется «{live}» — названия различаются только "
    "регистром букв; напишите в файле «{live}»"
)

#: Живая стадия со сделками, которой нет в файле: архивация требует приёмника.
STAGE_HAS_DEALS: Final = (
    "pipeline.stages: стадии «{name}» в файле нет, а сделок на ней: {deals} — куда их "
    "перенести, решает человек: перенесите сделки на вкладке «Воронка» или назовите стадию "
    "в файле"
)

#: Название этапа из файла совпадает с живым этапом только без учёта регистра (форма
#: :data:`STAGE_CASE`, словами этапа; план ``12.2-05``). Файл, написавший имя иначе, вероятнее
#: опечатка, чем переименование: переименование — вкладка «Этапы задач».
TASK_STAGE_CASE: Final = (
    "{path}: этап «{name}» в контуре называется «{live}» — названия различаются только "
    "регистром букв; напишите в файле «{live}»"
)

#: Живой рабочий этап С ЗАДАЧАМИ, которого нет в файле: уборка требует приёмника, а куда
#: переносить задачи, решает человек на вкладке, где уборка его спрашивает. Число — ВСЕ задачи
#: этапа, как считает команда уборки.
TASK_STAGE_HAS_TASKS: Final = (
    "tasks.stages: этапа «{name}» в файле нет, а задач на нём: {tasks} — куда их перенести, "
    "решает человек: уберите этап на вкладке «Этапы задач», выбрав, куда перенести задачи, "
    "или назовите этап в файле"
)

#: Последний элемент файла — финальный, и его имя занято ЖИВЫМ рабочим этапом: финальность
#: этапа неизменяема (``0055``), а два живых этапа с одним названием невыразимы
#: (``task_stage_live_name_uq``).
TASK_FINAL_NAME_TAKEN: Final = (
    "{path}: «{name}» — рабочий этап контура, а последний в списке — финальный: рабочий этап "
    "финальным не становится — назовите финальный иначе или уберите рабочий этап на вкладке "
    "«Этапы задач»"
)

#: Файл пароля АТС не по слагу ЭТОГО контура. Форма пути верна (её проверил файл), имя — нет:
#: процесс ``ari`` шлёт содержимое файла по адресу из той же строки, и путь к файлу соседа
#: отдал бы его пароль этой АТС. Законный путь — :func:`pbx_password_path` (дом правила —
#: команда ``tenant.set_telephony``).
TELEPHONY_FILE_NOT_OWN: Final = (
    "telephony.pbx_password_file: файл пароля АТС контура «{slug}» — {expected}: пароль каждого "
    "контура лежит в своём файле, названном его машинным именем; положите пароль в "
    ".secrets/ari/{slug} и укажите этот путь"
)

#: Часть не собирается в команду — дефект, а не ошибка файла: файл проверен тем же правилом.
PART_NOT_BUILT: Final = (
    "{title}: часть не собирается в команду — ничего не применено, подробности в журнале процесса"
)

#: Команда части отказала посреди применения — состояние контура сменилось после проверки.
PART_REFUSED: Final = (
    "{title}: команда отказала — состояние контура разошлось с проверкой файла; части выше с "
    "отметкой «применено этим прогоном» остались, повторный прогон их не удвоит; подробности "
    "в журнале процесса"
)

#: База недоступна до первой части (UI-SPEC дословно).
DB_DOWN_BEFORE: Final = (
    "база контура недоступна — ничего не применено, подробности в журнале процесса"
)

#: Где причина отказа загрузки слоя (WR-D03 ревью фазы 12). Строка загрузчика кончается
#: «причина названа исключением выше» — у процесса это правда, трейсбэк стоит выше
#: неё. Этот глагол трейсбэка не печатает (P12-28), поэтому хвост заменяется указателем:
#: причина с типом и текстом — полем ``cause`` строки журнала процесса, трейсбэк
#: целиком — ``corecrm version`` тем же образом.
LAYER_CAUSE: Final = (
    "причина — в журнале процесса, поле cause строки tenant.configure.refused; трассировку "
    "целиком печатает corecrm version тем же образом"
)

#: База недоступна после применённых частей (UI-SPEC дословно).
DB_DOWN_AFTER: Final = (
    "база контура недоступна — части выше с отметкой «применено этим прогоном» остались, "
    "повторный прогон их не удвоит; подробности в журнале процесса"
)

# ---------------------------------------------------------------------------
# Отказ, отчёт, сообщение о части
# ---------------------------------------------------------------------------


class ConfigureRefused(RuntimeError):
    """Прогон отказал. ``lines`` — строки оператора; ``counted`` — печатать ли итог-счёт."""

    def __init__(self, lines: Sequence[str], *, counted: bool, reason: str | None = None) -> None:
        super().__init__("; ".join(lines))
        self.lines: tuple[str, ...] = tuple(lines)
        #: ``True`` — отказ проверки: за строками идёт «ничего не применено — ошибок в файле: N».
        self.counted = counted
        #: Сырой текст причины — только для журнала процесса (P12-28).
        self.reason = reason


@dataclass(frozen=True)
class ConfigureReport:
    """Что сделал прогон: состояние каждой части и число исполненных команд шины."""

    contour_id: uuid.UUID
    states: Mapping[str, PartState]
    #: Команды, исполненные ЭТИМ прогоном (не повторы доставки) — новые строки журнала.
    executed: int

    def count(self, state: PartState) -> int:
        return sum(1 for value in self.states.values() if value == state)


class Progress(Protocol):
    """Кому сообщать о части сразу, как только её судьба решена (форма ``tenant create``)."""

    def __call__(
        self, part: ConfigurePart, *, state: PartState, line: str, logo_written: bool
    ) -> None: ...


# ---------------------------------------------------------------------------
# Ключи
# ---------------------------------------------------------------------------

#: Читатель прохода — пустоправный актор, только читающий; в журнал не попадает.
_READER_ID: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://tenant-configure/reader")


def configure_key(
    slug: str, incarnation: int, part: str, generation: int, step: int | None = None
) -> str:
    """Ключ идемпотентности команды части — от поколения контура и поколения части."""
    key = f"tenant-configure:{slug}:{incarnation}:{part}:{generation}"
    return key if step is None else f"{key}:{step}"


# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------

_BYPASS_SQL: Final[LiteralString] = (
    "select rolsuper or rolbypassrls from pg_catalog.pg_roles where rolname = current_user"
)
#: ``deleted_at`` читается, чтобы ОТКАЗАТЬ надгробию строкой :data:`CONTOUR_DELETED`.
_CONTOUR_SQL: Final[LiteralString] = (
    "select slug, deleted_at is not null from app.tenant where id = %s"
)
#: Занят ли слаг строкой реестра — дверь ревизии ``0053`` (``D-12-38``). Роль приложения под RLS
#: видит только строку своего тенанта; зовётся ТОЛЬКО когда строки под выведенным
#: идентификатором нет, и тогда «занято» значит «заложен не проходом онбординга».
_SLUG_TAKEN_SQL: Final[LiteralString] = "select app.contour_slug_taken(%s)"
#: Первый АКТИВНЫЙ администратор (WR-B06): шина не перепроверяет ``is_active`` у человека-
#: актора, и выключенная учётка ушедшего основателя исполнила бы и подписала каждую часть.
#: Так же выбирают человека ``task_create._ASSIGNEE_SQL`` и ``access_grant._GRANTEE_SQL``.
_ADMIN_SQL: Final[LiteralString] = (
    "select u.id from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where r.code = %s and u.is_active order by u.created_at, u.id limit 1"
)
#: Строки ``ok`` команд прохода у контура — поколения считаются в Python. Предиката по
#: тенанту нет — его делает RLS (``11-PATTERNS § 3.1``).
_JOURNAL_SQL: Final[LiteralString] = (
    "select command from app.action_log where outcome = 'ok' and command = any(%s)"
)
_CONFIG_SQL: Final[LiteralString] = (
    "select regulated_41fz, accent_light, accent_foreground_light, accent_dark,"
    " accent_foreground_dark, logo_sha256, layer_tools, identity_canonicalize"
    " from app.tenant_config"
)
#: Телефония контура — для «уже было так». ``last_success_at`` не читается: его пишет приёмник.
_TELEPHONY_SQL: Final[LiteralString] = (
    "select notice_text, retention_days, pbx_host, pbx_port, pbx_app, pbx_username,"
    " pbx_password_file, keep_copy_on_pbx from app.telephony_config"
)
_CHANNELS_SQL: Final[LiteralString] = (
    "select channel, forbidden_by_law from app.messenger_channel where channel = any(%s)"
)
#: Сделки воронки — по стадиям, ВСЕ сделки контура (у ``app.deal`` только изоляция тенанта).
_DEALS_SQL: Final[LiteralString] = "select stage_id from app.deal where pipeline_id = %s"
#: Этапы задач контура — ВСЕ строки (убранная тоже: контур без единой строки получает
#: ``task_stage.init``, а с убранными — нет, команда ответила бы ``STAGES_EXIST``).
_TASK_STAGES_SQL: Final[LiteralString] = (
    "select id, name, is_final, archived_at is null from app.task_stage order by position, id"
)
#: Задачи контура по этапам — ВСЕ (у ``app.task`` только изоляция тенанта; пустоправный
#: читатель увидел бы через видимость ноль): команда уборки считает так же.
_TASKS_SQL: Final[LiteralString] = "select stage_id from app.task"


@dataclass(frozen=True)
class _Live:
    """Состояние контура, прочитанное до первой команды."""

    incarnation: int
    admin: uuid.UUID
    generations: Mapping[str, int]
    regulated: bool | None
    law_flags: Mapping[str, bool]
    theme: tuple[str | None, ...]
    layer: tuple[tuple[str, ...], str | None]
    keys_stale: bool
    policy: tuple[bool, str, dict[str, str]] | None
    stages: _StagePlan | None
    #: Строка телефонии как есть; ``None`` — строки нет.
    telephony: tuple[object, ...] | None = None
    #: План этапов задач; ``None`` — раздела ``[tasks]`` в файле нет.
    task_stages: _TaskStagePlan | None = None


@dataclass(frozen=True)
class _StagePlan:
    pipeline_id: uuid.UUID
    names: tuple[str, ...]
    commands: tuple[Command, ...]
    created: tuple[str, ...]
    archived: tuple[str, ...]


@dataclass(frozen=True)
class _TaskStagePlan:
    names: tuple[str, ...]
    commands: tuple[Command, ...]
    created: tuple[str, ...]
    archived: tuple[str, ...]


async def _one(uow: UnitOfWork, sql: LiteralString, *args: object) -> tuple[object, ...] | None:
    cursor = await uow.execute(sql, args)
    row = await cursor.fetchone()
    return None if row is None else tuple(row)


# ---------------------------------------------------------------------------
# Стадии — план команд на модели живого порядка
# ---------------------------------------------------------------------------


async def _stage_plan(
    uow: UnitOfWork, names: tuple[str, ...]
) -> tuple[_StagePlan | None, list[str]]:
    view = await pipeline_stages(uow)
    if view is None:
        return None, [PIPELINE_MISSING]
    cursor = await uow.execute(_DEALS_SQL, (str(view.pipeline_id),))
    deals = Counter(str(row[0]) for row in await cursor.fetchall())

    live = [(stage.id, stage.name) for stage in view.stages]
    by_key = {name.lower(): (stage_id, name) for stage_id, name in live}
    wanted = {name.lower() for name in names}
    errors: list[str] = []
    for position, name in enumerate(names, start=1):
        found = by_key.get(name.lower())
        if found is not None and found[1] != name:
            errors.append(
                STAGE_CASE.format(
                    path=f"pipeline.stages[{position}]", name=echoed(name), live=echoed(found[1])
                )
            )
    leaving = [(stage_id, name) for stage_id, name in live if name.lower() not in wanted]
    for stage_id, name in leaving:
        if deals[str(stage_id)]:
            errors.append(STAGE_HAS_DEALS.format(name=echoed(name), deals=deals[str(stage_id)]))
    if errors:
        return None, errors

    # Модель живого порядка: оставшиеся — в их порядке, заведённые — последними, по файлу.
    created_ids = {name: uuid.uuid4() for name in names if name.lower() not in by_key}
    order = [stage_id for stage_id, name in live if name.lower() in wanted]
    order += list(created_ids.values())
    target = [
        by_key[name.lower()][0] if name.lower() in by_key else created_ids[name] for name in names
    ]
    commands: list[Command] = [
        CreateStage(stage_id=stage_id, pipeline_id=view.pipeline_id, name=name)
        for name, stage_id in created_ids.items()
    ]
    commands += [ArchiveStage(stage_id=stage_id) for stage_id, _ in leaving]
    for index, stage_id in enumerate(target):
        position = order.index(stage_id)
        while position > index:
            commands.append(
                ReorderStage(pipeline_id=view.pipeline_id, stage_id=stage_id, direction="up")
            )
            order[position - 1], order[position] = order[position], order[position - 1]
            position -= 1
    return (
        _StagePlan(
            pipeline_id=view.pipeline_id,
            names=names,
            commands=tuple(commands),
            created=tuple(created_ids),
            archived=tuple(name for _, name in leaving),
        ),
        [],
    )


# ---------------------------------------------------------------------------
# Этапы задач — план команд на модели живого порядка (план 12.2-05)
# ---------------------------------------------------------------------------


async def _task_stage_plan(
    uow: UnitOfWork, names: tuple[str, ...], contour_id: uuid.UUID
) -> tuple[_TaskStagePlan | None, list[str]]:
    """Команды ``task_stage.*``, приводящие живые этапы контура к файлу, — или отказы проверки.

    Последний элемент файла — ФИНАЛЬНЫЙ этап, остальные — рабочие по порядку (решение B3).
    Отличие от :func:`_stage_plan` — факт 8 ``12.2-PATTERNS.md`` § 0: ``task_stage.create``
    ставит новый этап ПЕРЕД финальным, а не последним, поэтому модель живого порядка —
    ``рабочие_оставшиеся + заведённые + [финальный]``, и финальный в пузырьке не двигается.
    Другое имя финального в файле — ``task_stage.rename`` того же этапа, а не заведение и уборка:
    финальность неизменяема (``0055``), закрытые задачи стоят на нём, а убрать его нельзя.

    Порядок команд несущий: переименование финального, заведение недостающих рабочих, уборка
    лишних, шаги «выше». Переименование первым освобождает прежнее имя финального рабочему из
    файла; заведение до уборки — последний рабочий этап не убирается никогда (в файле их не
    меньше одного). Контур без единой строки этапов — ``task_stage.init`` набором целиком.
    """
    cursor = await uow.execute(_TASK_STAGES_SQL)
    rows = [
        (uuid.UUID(str(row[0])), str(row[1]), bool(row[2]), bool(row[3]))
        for row in await cursor.fetchall()
    ]
    if not rows:
        command = InitTaskStages(contour_id=contour_id, names=list(names))
        return _TaskStagePlan(names=names, commands=(command,), created=names, archived=()), []

    working = [(stage_id, name) for stage_id, name, final, live in rows if live and not final]
    finals = [(stage_id, name) for stage_id, name, final, live in rows if live and final]
    if len(finals) != 1:
        # Невыразимо в схеме: финальный один (`task_stage_one_final_uq`) и не убирается
        # (`task_stage_final_not_archived`), а набор кладётся одной транзакцией.
        raise LookupError(f"у контура {contour_id} живых финальных этапов задач: {len(finals)}")
    final_id, final_name = finals[0]
    cursor = await uow.execute(_TASKS_SQL)
    tasks = Counter(str(row[0]) for row in await cursor.fetchall())

    working_file, final_file = names[:-1], names[-1]
    by_key = {name.lower(): (stage_id, name) for stage_id, name in working}
    wanted = {name.lower() for name in working_file}
    errors: list[str] = []
    for position, name in enumerate(working_file, start=1):
        found = by_key.get(name.lower())
        if found is not None and found[1] != name:
            errors.append(
                TASK_STAGE_CASE.format(
                    path=f"tasks.stages[{position}]", name=echoed(name), live=echoed(found[1])
                )
            )
    last = f"tasks.stages[{len(names)}]"
    taken = by_key.get(final_file.lower())
    if taken is not None:
        errors.append(TASK_FINAL_NAME_TAKEN.format(path=last, name=echoed(taken[1])))
    elif final_file.lower() == final_name.lower() and final_file != final_name:
        errors.append(
            TASK_STAGE_CASE.format(path=last, name=echoed(final_file), live=echoed(final_name))
        )
    leaving = [(stage_id, name) for stage_id, name in working if name.lower() not in wanted]
    for stage_id, name in leaving:
        if tasks[str(stage_id)]:
            errors.append(
                TASK_STAGE_HAS_TASKS.format(name=echoed(name), tasks=tasks[str(stage_id)])
            )
    if errors:
        return None, errors

    commands: list[Command] = []
    if final_file != final_name:
        commands.append(RenameTaskStage(stage_id=final_id, name=final_file))
    created_ids = {name: uuid.uuid4() for name in working_file if name.lower() not in by_key}
    commands += [
        CreateTaskStage(stage_id=stage_id, name=name) for name, stage_id in created_ids.items()
    ]
    commands += [ArchiveTaskStage(stage_id=stage_id) for stage_id, _ in leaving]
    # Модель живого порядка РАБОЧИХ: оставшиеся — в их порядке, заведённые — за ними (каждый
    # встал перед финальным), финальный — вне модели.
    order = [stage_id for stage_id, name in working if name.lower() in wanted]
    order += list(created_ids.values())
    target = [
        by_key[name.lower()][0] if name.lower() in by_key else created_ids[name]
        for name in working_file
    ]
    for index, stage_id in enumerate(target):
        position = order.index(stage_id)
        while position > index:
            commands.append(ReorderTaskStage(stage_id=stage_id, direction="up"))
            order[position - 1], order[position] = order[position], order[position - 1]
            position -= 1
    return (
        _TaskStagePlan(
            names=names,
            commands=tuple(commands),
            created=tuple(created_ids),
            archived=tuple(name for _, name in leaving),
        ),
        [],
    )


# ---------------------------------------------------------------------------
# Сравнение с состоянием
# ---------------------------------------------------------------------------


def _theme_wanted(plan: ThemePlan) -> tuple[str | None, ...]:
    accent = plan.accent
    return (
        None if accent is None else accent.accent_light,
        None if accent is None else accent.accent_foreground_light,
        None if accent is None else accent.accent_dark,
        None if accent is None else accent.accent_foreground_dark,
        None if plan.logo_facts is None else plan.logo_facts.sha256,
    )


def _legal_already(live: _Live, regulated: bool) -> bool:
    if live.regulated is not regulated:
        return False
    if regulated:
        return all(live.law_flags.get(channel) is True for channel in LAW_CHANNELS)
    return not any(live.law_flags.values())


def _paused(live: _Live, plan: PolicyPlan) -> bool:
    """Пауза новой ревизии: названная файлом — либо ЖИВАЯ (WR-B05); ревизии нет — снята."""
    if plan.paused is not None:
        return plan.paused
    return live.policy is not None and live.policy[0]


def _policy_already(live: _Live, plan: PolicyPlan) -> bool:
    return live.policy == (_paused(live, plan), plan.default_mode, dict(plan.rules))


def _layer_already(live: _Live, plan: LayerPlan) -> bool:
    return live.layer == (plan.tools, plan.identity_canonicalize) and not live.keys_stale


def _telephony_wanted(plan: TelephonyPlan) -> tuple[object, ...]:
    pbx = plan.pbx
    return (
        plan.notice_text,
        plan.retention_days,
        None if pbx is None else pbx.host,
        None if pbx is None else pbx.port,
        None if pbx is None else pbx.app,
        None if pbx is None else pbx.username,
        None if pbx is None else pbx.password_file,
        plan.keep_copy_on_pbx,
    )


def _telephony_already(live: _Live, plan: TelephonyPlan) -> bool:
    return live.telephony == _telephony_wanted(plan)


def _telephony_command(contour_id: uuid.UUID, plan: TelephonyPlan) -> SetTenantTelephony:
    pbx = plan.pbx
    return SetTenantTelephony(
        contour_id=contour_id,
        notice_text=plan.notice_text,
        retention_days=plan.retention_days,
        pbx=None
        if pbx is None
        else TelephonyPbxSpec(
            host=pbx.host,
            port=pbx.port,
            app=pbx.app,
            username=pbx.username,
            password_file=pbx.password_file,
        ),
        keep_copy_on_pbx=plan.keep_copy_on_pbx,
    )


# ---------------------------------------------------------------------------
# Сборка команд
# ---------------------------------------------------------------------------


def _theme_command(contour_id: uuid.UUID, plan: ThemePlan) -> SetTenantTheme:
    accent = plan.accent
    return SetTenantTheme(
        contour_id=contour_id,
        accent=None
        if accent is None
        else TenantAccentSpec(
            light=AccentPairSpec(
                accent=accent.accent_light, accent_foreground=accent.accent_foreground_light
            ),
            dark=AccentPairSpec(
                accent=accent.accent_dark, accent_foreground=accent.accent_foreground_dark
            ),
        ),
        # `Base64Bytes`: поле принимает запись base64 и раскрывает её само.
        logo=None if plan.logo is None else base64.b64encode(plan.logo),
        reset=plan.reset,
    )


def _build(part: ConfigurePart, make: Callable[[], tuple[Command, ...]]) -> tuple[Command, ...]:
    """Собрать команды части; ``ValidationError`` — отказ с заголовком части, текст — в журнал."""
    try:
        return make()
    except ValidationError as bad:
        raise ConfigureRefused(
            [PART_NOT_BUILT.format(title=part.title)], counted=False, reason=str(bad)
        ) from None


def _commands(
    contour_id: uuid.UUID, plan: ConfigPlan, live: _Live
) -> dict[str, tuple[Command, ...]]:
    """Команды частей, которые есть в файле и не «так», — ВСЕ до первой отправки."""
    built: dict[str, tuple[Command, ...]] = {}
    if not _legal_already(live, plan.regulated_41fz):
        built["legal_class"] = _build(
            _PARTS["legal_class"],
            lambda: (SetLegalClass(contour_id=contour_id, regulated_41fz=plan.regulated_41fz),),
        )
    theme = plan.theme
    if theme is not None and live.theme != _theme_wanted(theme):
        built["theme"] = _build(_PARTS["theme"], lambda: (_theme_command(contour_id, theme),))
    if live.stages is not None and live.stages.commands:
        built["stages"] = live.stages.commands
    policy = plan.policy
    if policy is not None and not _policy_already(live, policy):
        built["agent_policy"] = _build(
            _PARTS["agent_policy"],
            lambda: (
                SetAgentPolicy(
                    policy_id=uuid.uuid4(),
                    paused=_paused(live, policy),
                    rules=dict(policy.rules),
                    default_mode=policy.default_mode,
                ),
            ),
        )
    layer = plan.layer
    if layer is not None and not _layer_already(live, layer):
        built["layer"] = _build(
            _PARTS["layer"],
            lambda: (
                SetTenantLayer(
                    contour_id=contour_id,
                    tools=list(layer.tools),
                    identity_canonicalize=layer.identity_canonicalize,
                ),
            ),
        )
    telephony = plan.telephony
    if telephony is not None and not _telephony_already(live, telephony):
        built["telephony"] = _build(
            _PARTS["telephony"], lambda: (_telephony_command(contour_id, telephony),)
        )
    if live.task_stages is not None and live.task_stages.commands:
        built["task_stages"] = live.task_stages.commands
    return built


# ---------------------------------------------------------------------------
# Строки частей
# ---------------------------------------------------------------------------


def _what(part: str, plan: ConfigPlan, live: _Live) -> str:
    if part == "legal_class":
        return _LEGAL_WHAT[plan.regulated_41fz]
    if part == "theme" and plan.theme is not None:
        theme = plan.theme
        if theme.reset:
            return _THEME_RESET
        facts = theme.logo_facts
        if facts is None:
            return _THEME_ACCENT
        size = {"width": facts.width, "height": facts.height}
        return (_THEME_BOTH if theme.accent is not None else _THEME_LOGO).format(**size)
    if part == "stages" and plan.stages is not None:
        stages = live.stages
        created = len(stages.created) if stages is not None else 0
        archived = (
            ", ".join(f"«{echoed(name)}»" for name in stages.archived)
            if stages is not None and stages.archived
            else _NONE
        )
        return _STAGES_WHAT.format(count=len(plan.stages), created=created, archived=archived)
    if part == "agent_policy" and plan.policy is not None:
        policy = plan.policy
        return _POLICY_WHAT.format(
            default_mode=policy.default_mode,
            rules=len(policy.rules),
            paused=_YES_NO[_paused(live, policy)],
        )
    if part == "layer" and plan.layer is not None:
        layer = plan.layer
        if not layer.tools and layer.identity_canonicalize is None:
            return _LAYER_NOTHING
        canonical = layer.identity_canonicalize
        return _LAYER_WHAT.format(
            tools=len(layer.tools),
            canonicalize=_LAYER_EXACT if canonical is None else echoed(canonical),
        )
    if part == "telephony" and plan.telephony is not None:
        telephony = plan.telephony
        pbx = telephony.pbx
        return _TELEPHONY_WHAT.format(
            pbx=_TELEPHONY_NO_PBX
            if pbx is None
            else _TELEPHONY_PBX.format(
                host=echoed(pbx.host),
                port=pbx.port,
                app=echoed(pbx.app),
                username=echoed(pbx.username),
            ),
            days=telephony.retention_days,
            copy=_TELEPHONY_COPY[telephony.keep_copy_on_pbx],
        )
    if part == "task_stages" and plan.task_stages is not None:
        planned = live.task_stages
        archived = (
            ", ".join(f"«{echoed(name)}»" for name in planned.archived)
            if planned is not None and planned.archived
            else _NONE
        )
        return _TASK_STAGES_WHAT.format(
            count=len(plan.task_stages),
            final=echoed(plan.task_stages[-1]),
            created=len(planned.created) if planned is not None else 0,
            archived=archived,
        )
    raise LookupError(f"у части {part!r} нет строки")  # pragma: no cover - состав закрыт


def _line(part: ConfigurePart, plan: ConfigPlan, live: _Live, state: PartState) -> str:
    if state == "absent":
        return _ABSENT_LINE.format(title=part.title, state=STATE_WORDS[state])
    was = ""
    if (
        part.name == "legal_class"
        and live.regulated is not None
        and live.regulated is not plan.regulated_41fz
    ):
        was = _LEGAL_WAS.format(name=LEGAL_CLASS_NAMES[live.regulated])
    return _PART_LINE.format(
        title=part.title, what=_what(part.name, plan, live), state=STATE_WORDS[state], was=was
    )


def _present(part: str, plan: ConfigPlan) -> bool:
    return {
        "legal_class": True,
        "theme": plan.theme is not None,
        "stages": plan.stages is not None,
        "agent_policy": plan.policy is not None,
        "layer": plan.layer is not None,
        "telephony": plan.telephony is not None,
        "task_stages": plan.task_stages is not None,
    }[part]


# ---------------------------------------------------------------------------
# Проход
# ---------------------------------------------------------------------------


def refusal_without_database(slug: str, checked: Checked) -> ConfigureRefused | None:
    """Отказ, который виден без базы: слаг не по форме (плюс ошибки файла, если они есть)."""
    try:
        validate_slug(slug)
    except ValueError:
        return ConfigureRefused([SLUG_INVALID, *checked.errors], counted=True)
    return None


@dataclass
class _Run:
    """Изменяемое состояние одного прогона — сколько исполнено и что напечатано."""

    executed: int = 0
    states: dict[str, PartState] = field(default_factory=dict)


async def _read(
    bus: CommandBus, contour_id: uuid.UUID, slug: str, checked: Checked
) -> tuple[_Live | None, list[str], list[str]]:
    """Всё, что нужно знать о контуре до первой команды, — и ошибки, видимые только по базе.

    Ошибки — двумя списками: о КОНТУРЕ (нет его, нет администратора) печатаются первыми, как
    ошибки аргумента ``--slug``; о разделах файла (стадии со сделками, столкновения) — после
    ошибок самого файла.
    """
    reader = Actor(
        kind="system", id=UserId(_READER_ID), tenant=TenantId(contour_id), capabilities=frozenset()
    )
    head: list[str] = []
    errors: list[str] = []
    async with bus.unit_of_work_for(reader) as uow:
        bypass = await _one(uow, _BYPASS_SQL)
        if bypass is None or bool(bypass[0]):
            raise ConfigureRefused([RUN_AS_BYPASS], counted=False)
        contour = await _one(uow, _CONTOUR_SQL, str(contour_id))
        if contour is None:
            taken = await _one(uow, _SLUG_TAKEN_SQL, slug)
            if taken is not None and bool(taken[0]):
                return None, [CONTOUR_NOT_ONBOARDED.format(slug=echoed(slug))], []
            return None, [CONTOUR_MISSING.format(slug=echoed(slug))], []
        if bool(contour[1]):
            return None, [CONTOUR_DELETED.format(slug=echoed(slug))], []
        admin = await _one(uow, _ADMIN_SQL, Role.ADMIN.value)
        if admin is None:
            head.append(ADMIN_MISSING.format(slug=echoed(slug)))

        commands = [CreateTenant.Meta.name] + [
            name for part in CONFIGURE_PARTS for name in part.commands
        ]
        cursor = await uow.execute(_JOURNAL_SQL, (commands,))
        journal = Counter(str(row[0]) for row in await cursor.fetchall())
        # Строка под выведенным идентификатором есть, а воплощений ноль: контур положен мимо
        # прохода (12.1-PATTERNS § 0, факт 3) — тот же отказ, что у контура сида.
        if journal[CreateTenant.Meta.name] == 0:
            return None, [CONTOUR_NOT_ONBOARDED.format(slug=echoed(slug))], []

        config = await _one(uow, _CONFIG_SQL)
        cursor = await uow.execute(_CHANNELS_SQL, (list(LAW_CHANNELS),))
        law_flags = {str(row[0]): bool(row[1]) for row in await cursor.fetchall()}

        stages: _StagePlan | None = None
        if checked.stages is not None:
            stages, found = await _stage_plan(uow, checked.stages)
            errors += found

        task_stages: _TaskStagePlan | None = None
        if checked.task_stages is not None:
            task_stages, found = await _task_stage_plan(uow, checked.task_stages, contour_id)
            errors += found

        keys_stale = False
        if checked.layer is not None:
            name = checked.layer.identity_canonicalize
            canonicalize: IdentityCanonicalizer = (
                exact if name is None else layer_registry().canonicalizers[name]
            )
            cursor = await uow.execute(IDENTITIES_SQL)
            rows = [
                (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
                for row in await cursor.fetchall()
            ]
            changed, collisions, _unkeyed = recompute_keys(rows, canonicalize)
            if collisions:
                errors.append(canonicalize_collisions(name or exact.__name__, collisions))
            # Ключи отправителей реплик (ревизия 0051) — тот же вопрос «устарели ли»: после
            # отката 0051 и upgrade ключи идентичностей целы, а ключи реплик засеяны
            # отправителем, и часть слоя обязана быть «применено», а не «уже было так».
            cursor = await uow.execute(SENDERS_SQL)
            senders = recompute_sender_keys(
                [(str(row[0]), str(row[1])) for row in await cursor.fetchall()], canonicalize
            )
            keys_stale = bool(changed) or bool(senders)

        # Файл пароля АТС — только свой (T-12.1-12-01): форму проверил файл, имя — здесь,
        # слагом из строки реестра контура, тем же правилом, что у команды.
        declared = checked.telephony
        if declared is not None and declared.pbx is not None:
            own = str(contour[0])
            if declared.pbx.password_file != pbx_password_path(own):
                errors.append(
                    TELEPHONY_FILE_NOT_OWN.format(slug=echoed(own), expected=pbx_password_path(own))
                )
        telephony = await _one(uow, _TELEPHONY_SQL)

        acting = await acting_policy(uow, reader)

    if head or errors or admin is None:
        return None, head, errors
    regulated = None if config is None or config[0] is None else bool(config[0])
    theme = (
        (None,) * 5 if config is None else tuple(None if v is None else str(v) for v in config[1:6])
    )
    enabled = None if config is None else config[6]
    tools = tuple(sorted(str(v) for v in enabled)) if isinstance(enabled, list) else ()
    canonical = None if config is None or config[7] is None else str(config[7])
    generations = {
        part.name: sum(journal[name] for name in part.commands) for part in CONFIGURE_PARTS
    }
    return (
        _Live(
            incarnation=journal[CreateTenant.Meta.name],
            admin=uuid.UUID(str(admin[0])),
            generations=generations,
            regulated=regulated,
            law_flags=law_flags,
            theme=theme,
            layer=(tools, canonical),
            keys_stale=keys_stale,
            policy=None
            if acting.revision is None
            else (acting.paused, acting.default_mode, dict(acting.rules)),
            stages=stages,
            telephony=telephony,
            task_stages=task_stages,
        ),
        [],
        [],
    )


async def configure_tenant(
    bus: CommandBus, *, slug: str, checked: Checked, progress: Progress | None = None
) -> ConfigureReport:
    """Применить проверенный файл к контуру по частям — или отказать, не применив ничего.

    ``checked`` — итог :func:`~corecrm.app.tenants.configure_file.check_file`: при ошибках файла
    проход всё равно читает контур и добавляет ошибки, видимые только по базе («контура нет»,
    стадия со сделками, столкновения), — и отказывает всеми разом.

    :raises ConfigureRefused: отказ проверки (``counted``) или отказ посреди применения.
    """
    refused = refusal_without_database(slug, checked)
    if refused is not None:
        raise refused
    slug = validate_slug(slug)
    contour_id = contour_id_for(slug)

    try:
        live, head, tail = await _read(bus, contour_id, slug, checked)
    except Exception as failure:
        # Транзакция удалённого контура отказывает на входе (ревизия ``0054``): та же строка,
        # что у надгробия, прочитанного внутри (`_CONTOUR_SQL` остаётся вторым рубежом).
        if not contour_deleted(failure):
            raise
        live, head, tail = None, [CONTOUR_DELETED.format(slug=echoed(slug))], []
    if live is None or checked.plan is None:
        raise ConfigureRefused([*head, *checked.errors, *tail], counted=True)
    plan = checked.plan
    built = _commands(contour_id, plan, live)

    admin = Actor(
        kind="human",
        id=UserId(live.admin),
        tenant=TenantId(contour_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )
    run = _Run()
    for part in CONFIGURE_PARTS:
        state: PartState
        logo_written = False
        if not _present(part.name, plan):
            state = "absent"
        elif part.name not in built:
            state = "already"
        else:
            commands = built[part.name]
            laid = False
            for step, command in enumerate(commands):
                key = configure_key(
                    slug,
                    live.incarnation,
                    part.name,
                    live.generations[part.name],
                    step if part.name in _STEPPED_PARTS else None,
                )
                try:
                    outcome = await bus.execute(command, admin, idempotency_key=key)
                except CommandRejected as rejected:
                    raise ConfigureRefused(
                        [PART_REFUSED.format(title=part.title)], counted=False, reason=str(rejected)
                    ) from rejected
                if _laid(outcome):
                    laid = True
                    run.executed += 1
            state = "applied" if laid else "already"
            logo_written = (
                laid
                and part.name == "theme"
                and plan.theme is not None
                and plan.theme.logo_facts is not None
                and live.theme[4] != plan.theme.logo_facts.sha256
            )
        run.states[part.name] = state
        if progress is not None:
            progress(
                part, state=state, line=_line(part, plan, live, state), logo_written=logo_written
            )
    return ConfigureReport(contour_id=contour_id, states=dict(run.states), executed=run.executed)


def _laid(outcome: CommandOutcome) -> bool:
    """Исполнила ли команду ЭТА доставка. Повтор, чья первая доставка ещё идёт, — отказ."""
    if outcome.outcome != "ok":
        raise ConfigureRefused([STILL_RUNNING], counted=False)
    return not outcome.replayed
