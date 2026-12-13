"""Файл конфигурации контура: чтение, разбор и проверка ВСЕГО до первой команды (план ``12-15``).

Решения владельца B1 («декларативный файл слоя заказчика применяется командой ``corecrm
tenant configure`` ЧЕРЕЗ ШИНУ команд»), B5 (``regulated_41fz`` обязательно и без умолчания);
UI-SPEC фазы 12 § «Поверхность без пикселя», § Copywriting «CLI — ``tenant configure``»,
P12-20…P12-23, P12-27, P12-28. Проход по частям — :mod:`corecrm.app.tenants.configure`.

## Формат файла — TOML, и вот он целиком

TOML потому, что ``tomllib`` входит в stdlib (P12-25), а TOML уже живёт в дереве. Корень:

* ``regulated_41fz`` — ОБЯЗАТЕЛЕН, булево TOML (P12-22): строка ``"true"`` отвергается;
* ``[theme]`` — ``logo`` (путь от каталога ЭТОГО файла; PNG или WebP), ``reset = true``
  (явное снятие темы, P12-23); ``[theme.light]``/``[theme.dark]`` — ``accent`` и
  ``accent_foreground``. Раздел декларативен целиком, как команда ``tenant.set_theme``: что
  в нём не названо, снимается; раздела нет — тема не тронута;
* ``[pipeline] stages = [...]`` — живые стадии воронки в порядке доски;
* ``[agent_policy]`` — ``default_mode`` (обязателен в разделе), ``paused`` (НЕобязателен:
  нет ключа — пауза контура не трогается, WR-B05); ``[agent_policy.rules]`` —
  ``"<команда>" = "<порог>"``;
* ``[layer]`` — ``tools`` и ``identity_canonicalize`` (что из установленного слоя включить
  ЭТОМУ контуру, A4);
* ``[telephony]`` — ``notice_text`` и ``retention_days`` (обязательны в разделе: у строки
  телефонии они ``not null``), пять ключей АТС вместе или ни одного (``pbx_host``,
  ``pbx_port``, ``pbx_app``, ``pbx_username``, ``pbx_password_file``) и ``keep_copy_on_pbx``
  (нет ключа — ``false``: копия записи на АТС удаляется после проверенного присоединения).
  План ``12.1-12``, ``D-09-28``: АТС контура — данные тенанта, а не окружение процесса.
  Пароль АТС ключа не имеет вовсе — только ПУТЬ к файлу под ``/run/secrets/ari``; форму пути
  проверяет файл, а то, что имя — слаг ЭТОГО контура, — проход по базе. Существование файла
  не проверяется: в контейнере ``api``, где идёт прогон, каталога паролей АТС нет;
* ``[tasks] stages = [...]`` — живые этапы доски задач по порядку, ПОСЛЕДНИЙ — финальный (план
  ``12.2-05``, решение B3). Не меньше двух (хотя бы один рабочий до финального, B2); имя —
  правилом этапа (``app/tasks/stages.validate_task_stage_name``), строки — словами этапа, а не
  стадии. Что этап с задачами из файла не убирается и что имя финального не занято живым
  рабочим, проверяет проход по базе.

Ключ ``slug`` отвергается СВОЕЙ строкой (P12-27): один файл слоя применяется к нескольким
контурам установки, и слаг приходит аргументом ``--slug``.

## Схема ключей — один дом

:data:`CONFIG_SCHEMA` — «путь ключа → тип». Её читает валидатор (неизвестный ключ — строка
отказа) и её же печатает золотой файл публичной поверхности (план ``12-18``): второй список
ключей был бы вторым домом (довод ``onboarding.py``).

## Четыре отказа-одиночки и все остальные — разом (P12-20)

Файл, который не прочитан или не разобран (его нет; не читается; не UTF-8; не TOML), даёт
ОДНУ строку: полей, которые можно проверить, у него нет. Всё прочее :func:`validate_config`
собирает СПИСКОМ — оператору, правящему пять опечаток, пять запусков не нужны.

**BOM принимается** (``utf-8-sig``, ``12-RESEARCH.md`` Pitfall 7): Блокнот Windows сохраняет
«UTF-8» с BOM, это тоже UTF-8, а отказ «строка 1, знак 1» на верном файле — ловушка.

**Позиция ошибки разбора — без английского текста** (P12-28). ``TOMLDecodeError`` Python
3.13 позиции атрибутами не несёт (``lineno``/``colno`` — с 3.14, :func:`where` спрашивает
их первыми), поэтому строка и знак берутся из хвоста «(at line N, column M)»; «(at end of
document)» печатается «конец файла»; хвоста нет — сегмент позиции пропускается. Сам текст
исключения уходит вызывающему полем :attr:`SingleRefusal.reason` — для журнала процесса.

## Строки — константы ``Final`` и функции-сборщики рядом с валидатором

Форма ``NAME_TOO_LONG`` (``tenant_create.py``): начинаются с пути к ключу, без точки в конце,
«что не так — почему — что сделать», разделитель « — ». Каждая кодируется в cp1251 (узел
``tests/boundary/test_operator_strings.py``); значения оператора — через
:func:`~corecrm.app.operator_text.echoed` (P12-21). Строки темы, логотипа и слоя — НЕ
здесь: их дом — правила ``app/theme/rules.py`` и ``app/layer.py`` (тот же текст у команды
и у файла, P12-20). Строки стадий и политики — здесь: строки команд ``stage.*`` и
``agent.policy_set`` пути к ключу файла не знают, а «Делает сам» — слово экрана, а не файла
(UI-SPEC § Copywriting: строке существующей команды, не отвечающей правилам, план заводит
константу).

## Логотип читается здесь — и не дальше предела (``D-12-14``)

Правило логотипа взвешивает байты, которые ему дали. Поэтому чтение ограничено
``LOGO_MAX_BYTES + 1`` байтом: файл больше предела правилу отдаётся НАЧАЛОМ
(``LOGO_HEAD_BYTES``) с истинным весом ``size=`` — строка веса верна, а гигабайт оператора в
память не читается. Путь логотипа — от каталога ФАЙЛА конфигурации и только внутри него:
обёртка монтирует ровно этот каталог, а путь наружу в контейнере ``api`` вёл бы к его
собственным файлам (секрету прикладной роли, например), — отказ, а не чтение.

Базы модуль не читает: существование контура, живые стадии со сделками и столкновения
ключей идентичности проверяет проход (``configure.py``) — тоже до первой команды.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

from corecrm.app.commands.tenant_set_telephony import (
    BLANK_VALUE,
    PASSWORD_FILE_FORM,
    is_pbx_password_path,
)
from corecrm.app.commands.tenant_set_theme import RESET_WITH_THEME
from corecrm.app.deals.stages import (
    NAME_CONTROL_CHARACTER,
    NAME_EMPTY,
    NAME_TOO_LONG,
    STAGE_NAME_MAX,
    StageInvariantError,
    validate_name,
)
from corecrm.app.layer import (
    LAYER_NOT_INSTALLED,
    unknown_canonicalizer,
    unknown_tool,
)
from corecrm.app.operator_text import echoed
from corecrm.app.policy import POLICY_MODES, WIDEST, ActingPolicy, PolicyMode, verdict_of
from corecrm.app.tasks.stages import (
    TASK_STAGE_NAME_CONTROL_CHARACTER,
    TASK_STAGE_NAME_EMPTY,
    TASK_STAGE_NAME_TOO_LONG,
    validate_task_stage_name,
)
from corecrm.app.theme.rules import (
    LOGO_HEAD_BYTES,
    LOGO_MAX_BYTES,
    THEME_KEY,
    THEMES,
    Accent,
    LogoFacts,
    accent_or_raise,
    declares_accent,
    logo_missing,
    validate_accent,
    validate_logo,
)

if TYPE_CHECKING:
    from corecrm.app.commands.base import CommandMeta

__all__ = [
    "BLANK_VALUE",
    "CONFIG_SCHEMA",
    "EXPECTED",
    "FILE_MISSING",
    "FILE_NOT_TOML",
    "FILE_NOT_UTF8",
    "FILE_UNREADABLE",
    "LAYER_UNKNOWN_POINT",
    "LOGO_OUTSIDE",
    "LOGO_UNREADABLE",
    "POLICY_DEFAULT_MISSING",
    "POLICY_MODE_BAD",
    "POLICY_NOT_A_TOOL",
    "POLICY_NO_WAY_BACK",
    "POLICY_NO_WAY_BACK_BY_DEFAULT",
    "REFUSED_TOTAL",
    "REGULATED_KEY",
    "REGULATED_MISSING",
    "SLUG_IN_FILE",
    "STAGES_EMPTY",
    "STAGES_MISSING",
    "STAGE_DUPLICATE",
    "STAGE_NAME_CONTROL",
    "STAGE_NAME_EMPTY",
    "STAGE_NAME_TOO_LONG",
    "STAGE_NOT_TEXT",
    "TASK_STAGES_MISSING",
    "TASK_STAGES_TOO_FEW",
    "TASK_STAGE_DUPLICATE",
    "TASK_STAGE_NAME_CONTROL_LINE",
    "TASK_STAGE_NAME_EMPTY_LINE",
    "TASK_STAGE_NAME_TOO_LONG_LINE",
    "TASK_STAGE_NOT_TEXT",
    "TELEPHONY_KEY",
    "TELEPHONY_NOTICE_EMPTY",
    "TELEPHONY_NOTICE_WHAT",
    "TELEPHONY_PASSWORD_FILE_BAD",
    "TELEPHONY_PBX_KEYS",
    "TELEPHONY_PBX_PARTIAL",
    "TELEPHONY_PORT_BAD",
    "TELEPHONY_REQUIRED",
    "TELEPHONY_RETENTION_BAD",
    "TELEPHONY_RETENTION_WHAT",
    "THEME_EMPTY",
    "UNKNOWN_KEY",
    "Checked",
    "ConfigPlan",
    "Installed",
    "KeyType",
    "LayerPlan",
    "ParsedConfig",
    "PbxPlan",
    "PolicyPlan",
    "SingleRefusal",
    "TelephonyPlan",
    "ThemePlan",
    "check_file",
    "installed_now",
    "not_toml",
    "read_config_file",
    "refused_total",
    "validate_config",
    "where",
]

# ---------------------------------------------------------------------------
# Схема ключей — один дом
# ---------------------------------------------------------------------------

#: Тип ключа словами TOML. ``string table`` — раздел с ПРОИЗВОЛЬНЫМИ ключами и строковыми
#: значениями (``[agent_policy.rules]``: имя команды → порог). ``integer`` — целое TOML без
#: кавычек (порт АТС, срок хранения; план ``12.1-12``): без своей буквы порт прошёл бы разбор
#: строкой, а булево TOML — числом (``bool`` в Python — подкласс ``int``).
type KeyType = Literal["boolean", "integer", "string", "string array", "string table", "table"]

#: Ключ класса по 41-ФЗ — единственный обязательный ключ файла (B5, критерий 19).
REGULATED_KEY: Final = "regulated_41fz"

#: Схема ключей файла: путь → тип. Порядок — порядок частей и строк отказа.
CONFIG_SCHEMA: Final[Mapping[str, KeyType]] = MappingProxyType(
    {
        REGULATED_KEY: "boolean",
        "theme": "table",
        "theme.logo": "string",
        "theme.reset": "boolean",
        "theme.light": "table",
        "theme.light.accent": "string",
        "theme.light.accent_foreground": "string",
        "theme.dark": "table",
        "theme.dark.accent": "string",
        "theme.dark.accent_foreground": "string",
        "pipeline": "table",
        "pipeline.stages": "string array",
        "agent_policy": "table",
        "agent_policy.default_mode": "string",
        "agent_policy.paused": "boolean",
        "agent_policy.rules": "string table",
        "layer": "table",
        "layer.tools": "string array",
        "layer.identity_canonicalize": "string",
        "telephony": "table",
        "telephony.notice_text": "string",
        "telephony.retention_days": "integer",
        "telephony.pbx_host": "string",
        "telephony.pbx_port": "integer",
        "telephony.pbx_app": "string",
        "telephony.pbx_username": "string",
        "telephony.pbx_password_file": "string",
        "telephony.keep_copy_on_pbx": "boolean",
        "tasks": "table",
        "tasks.stages": "string array",
    }
)

#: Раздел телефонии (план ``12.1-12``) и пять его ключей АТС — заданы вместе или ни одного.
#: Порядок — порядок схемы и строк отказа.
TELEPHONY_KEY: Final = "telephony"
TELEPHONY_PBX_KEYS: Final[tuple[str, ...]] = tuple(
    path.removeprefix(f"{TELEPHONY_KEY}.")
    for path in CONFIG_SCHEMA
    if path.startswith(f"{TELEPHONY_KEY}.pbx_")
)

#: Ключ ``slug`` — не ключ схемы, а СВОЙ отказ (P12-27).
_SLUG_KEY: Final = "slug"

# ---------------------------------------------------------------------------
# Строки оператора — файл и разбор (одиночные, P12-20)
# ---------------------------------------------------------------------------

#: Файла ``--from`` нет.
FILE_MISSING: Final = "файла «{path}» нет — проверьте путь в --from"

#: Файл не читается: права, каталог вместо файла. Одна строка на ``PermissionError``
#: (каталог на Windows) и ``IsADirectoryError`` (каталог на Linux).
FILE_UNREADABLE: Final = (
    "файл «{path}» не читается — проверьте права на чтение и что это файл, а не каталог"
)

#: Файл сохранён не в UTF-8 (cp1251 Блокнота по умолчанию).
FILE_NOT_UTF8: Final = "файл «{path}» не в кодировке UTF-8 — пересохраните его в UTF-8"

#: Файл не разбирается. ``{where}`` — « строка N, знак M» / «: конец файла» или пусто.
FILE_NOT_TOML: Final = (
    "файл «{path}» не разбирается как TOML{where} — остальные поля не проверялись"
)

# ---------------------------------------------------------------------------
# Строки оператора — ключи и значения
# ---------------------------------------------------------------------------

#: Итог отказа проверки. Форма с двоеточием — без согласования числительного (UI-SPEC).
REFUSED_TOTAL: Final = "ничего не применено — ошибок в файле: {count}"

#: Слаг в файле (P12-27).
SLUG_IN_FILE: Final = "slug: машинное имя контура задаётся аргументом --slug, а не файлом"

#: Неизвестный ключ.
UNKNOWN_KEY: Final = (
    "{path}: такого ключа в файле конфигурации нет — опечатка или ключ другой версии скелета"
)

#: Неизвестный ключ под ``[layer]`` — вытесняет общую строку (UI-SPEC § «Слой заказчика»).
LAYER_UNKNOWN_POINT: Final = (
    "{path}: такой точки расширения в скелете нет — в этой версии их две: инструменты агента "
    "и identity.canonicalize"
)

#: Обязательное поле раздела телефонии: у строки ``app.telephony_config`` оно ``not null``.
TELEPHONY_REQUIRED: Final = "{path}: поле обязательно в разделе [telephony] — {what}"
TELEPHONY_NOTICE_WHAT: Final = "текст, который АТС проговаривает звонящему до начала записи"
TELEPHONY_RETENTION_WHAT: Final = "срок хранения записей звонков в днях"

#: Пустой текст уведомления (152-ФЗ): нечего проговорить.
TELEPHONY_NOTICE_EMPTY: Final = (
    "telephony.notice_text: текст уведомления пуст — АТС нечего проговорить звонящему до "
    "начала записи"
)

#: Срок хранения — целое число дней больше нуля (CHECK ``0031``).
TELEPHONY_RETENTION_BAD: Final = (
    "telephony.retention_days: срок хранения — целое число дней больше нуля — в файле «{value}»"
)

#: АТС задана частично (CHECK «вся или никак» ревизии ``0048``).
TELEPHONY_PBX_PARTIAL: Final = (
    "telephony: АТС задаётся пятью ключами вместе — pbx_host, pbx_port, pbx_app, pbx_username, "
    "pbx_password_file; в файле нет: {missing} — допишите их или уберите АТС из раздела целиком"
)

#: Порт вне TCP (CHECK ``0048``).
TELEPHONY_PORT_BAD: Final = (
    "telephony.pbx_port: порт — целое число от 1 до 65535 — в файле «{value}»"
)

#: Путь пароля не той формы — строка команды (один дом) с путём ключа и значением.
TELEPHONY_PASSWORD_FILE_BAD: Final = "{path}: " + PASSWORD_FILE_FORM + " — в файле «{value}»"

#: Значение не того типа. ``{what}`` — из :data:`_EXPECTED_WHAT`, ``{value}`` — форма TOML.
EXPECTED: Final = "{path}: ожидается {what} — в файле «{value}»"

#: Поле 41-ФЗ — строка UI-SPEC ДОСЛОВНО: поле, оба значения, критерий выбора и акт (B5).
REGULATED_MISSING: Final = (
    "regulated_41fz: поле обязательно и умолчания не имеет — true, если заказчик госорган, "
    "финансовая организация или субъект НПС (Федеральный закон № 41-ФЗ от 1 апреля 2025 года), "
    "иначе false"
)

#: Пустой ``[theme]``: раздел декларативен, и пустой означал бы снятие, которого никто не
#: называл (P12-23). Снятие — только явным ``reset = true``.
THEME_EMPTY: Final = "theme: раздел темы пуст — чтобы снять тему, напишите reset = true"

#: Логотип не читается (каталог, права).
LOGO_UNREADABLE: Final = (
    "theme.logo: файл «{name}» не читается — проверьте права на чтение и что это файл, а не каталог"
)

#: Путь логотипа ведёт за каталог файла конфигурации — единственное, что монтирует обёртка.
LOGO_OUTSIDE: Final = (
    "theme.logo: путь «{name}» ведёт за пределы каталога файла конфигурации — положите "
    "логотип рядом с файлом и укажите путь от его каталога"
)

#: ``[pipeline]`` без ``stages``.
STAGES_MISSING: Final = (
    "pipeline.stages: поле обязательно в разделе [pipeline] — перечислите стадии воронки по порядку"
)

#: Пустой список стадий — последнюю стадию убрать нельзя (``LAST_STAGE_STAYS``).
STAGES_EMPTY: Final = (
    "pipeline.stages: список стадий пуст — доске нужна хотя бы одна стадия; чтобы не трогать "
    "воронку, уберите раздел [pipeline]"
)

#: Стадия не строкой.
STAGE_NOT_TEXT: Final = "{path}: ожидается название стадии в кавычках — в файле «{value}»"

#: Пустое название (после обрезки краёв) — правило ``deals/stages.py::NAME_EMPTY``.
STAGE_NAME_EMPTY: Final = (
    "{path}: название стадии пустое — назовите стадию или уберите её из списка"
)

#: Длиннее предела — ``NAME_TOO_LONG``; число из того же дома, что у правила.
STAGE_NAME_TOO_LONG: Final = (
    "{path}: название стадии длиннее {limit} знаков — на вкладке «Воронка» оно не поместилось "
    "бы в строку"
)

#: Управляющий знак — ``NAME_CONTROL_CHARACTER``.
STAGE_NAME_CONTROL: Final = "{path}: в названии стадии перевод строки или табуляция — уберите их"

#: Повтор названия без учёта регистра — частичная уникальность ``lower(name)`` ревизии ``0035``.
STAGE_DUPLICATE: Final = (
    "{path}: стадия «{name}» уже названа в {first} — две стадии с одним названием дали бы "
    "две неразличимые кнопки «Поднять стадию»"
)

#: ``[tasks]`` без ``stages`` (план ``12.2-05``). Строки этапов задач — словами ЭТАПА: стадия —
#: слово доски сделок (решение B4, узел словаря фазы 12.2).
TASK_STAGES_MISSING: Final = (
    "tasks.stages: поле обязательно в разделе [tasks] — перечислите этапы задач по порядку, "
    "последний — финальный"
)

#: Меньше двух этапов: до финального нужен хотя бы один рабочий (решение B2) — новой задаче
#: иначе некуда встать. Число — сколько в списке сейчас.
TASK_STAGES_TOO_FEW: Final = (
    "tasks.stages: этапов в списке: {count} — нужно не меньше двух: хотя бы один рабочий и "
    "последний — финальный; чтобы не трогать этапы задач, уберите раздел [tasks]"
)

#: Этап не строкой.
TASK_STAGE_NOT_TEXT: Final = "{path}: ожидается название этапа в кавычках — в файле «{value}»"

#: Пустое название этапа — правило ``app/tasks/stages.TASK_STAGE_NAME_EMPTY``.
TASK_STAGE_NAME_EMPTY_LINE: Final = (
    "{path}: название этапа пустое — назовите этап или уберите его из списка"
)

#: Длиннее предела — ``TASK_STAGE_NAME_TOO_LONG``; число из того же дома, что у правила.
TASK_STAGE_NAME_TOO_LONG_LINE: Final = (
    "{path}: название этапа длиннее {limit} знаков — на вкладке «Этапы задач» оно не "
    "поместилось бы в строку"
)

#: Управляющий знак — ``TASK_STAGE_NAME_CONTROL_CHARACTER``.
TASK_STAGE_NAME_CONTROL_LINE: Final = (
    "{path}: в названии этапа перевод строки или табуляция — уберите их"
)

#: Повтор названия без учёта регистра — частичная уникальность ``task_stage_live_name_uq``.
TASK_STAGE_DUPLICATE: Final = (
    "{path}: этап «{name}» уже назван в {first} — два этапа с одним названием дали бы две "
    "неразличимые кнопки «Поднять этап»"
)

#: ``[agent_policy]`` без ``default_mode``: умолчания у порога нет — поставка его не угадывает.
POLICY_DEFAULT_MISSING: Final = (
    "agent_policy.default_mode: поле обязательно в разделе [agent_policy] — порог для "
    "действий, не названных в rules: auto, gate или deny"
)

#: Порог вне трёх слов ``PolicyMode``.
POLICY_MODE_BAD: Final = (
    "{path}: порог — одно из трёх слов: auto, gate или deny — в файле «{value}»"
)

#: Порог команде, которая не действие агента (``NOT_AN_AGENT_TOOL`` команды).
POLICY_NOT_A_TOOL: Final = (
    "{path}: «{name}» — не действие агента, порог ставится только действиям агента"
)

#: Написанное ``auto`` действию, которое нечем откатить (``NO_WAY_BACK`` команды).
POLICY_NO_WAY_BACK: Final = (
    "{path}: «{name}» нечем откатить, поэтому auto для неё недоступно — поставьте gate или deny"
)

#: ``auto`` умолчанием распространяется на действие, которое нечем откатить
#: (``NO_WAY_BACK_BY_DEFAULT`` команды; вердикт — та же :func:`verdict_of`, что у шины).
POLICY_NO_WAY_BACK_BY_DEFAULT: Final = (
    "agent_policy.default_mode: «{name}» нечем откатить, а умолчание auto распространяется и "
    "на неё — назовите ей порог явно в [agent_policy.rules]"
)

#: Что ожидалось — словами оператора, по типу схемы.
_EXPECTED_WHAT: Final[Mapping[KeyType, str]] = MappingProxyType(
    {
        "boolean": "true или false без кавычек",
        "integer": "целое число без кавычек",
        "string": "строка в кавычках",
        "string array": "список строк в квадратных скобках",
        "string table": "раздел [{path}] со строковыми значениями",
        "table": "раздел [{path}]",
    }
)

#: Правило названия стадии -> строка файла (дом правил — ``deals/stages.py``).
_STAGE_RULE_LINES: Final[Mapping[str, str]] = MappingProxyType(
    {
        NAME_EMPTY: STAGE_NAME_EMPTY,
        NAME_TOO_LONG: STAGE_NAME_TOO_LONG,
        NAME_CONTROL_CHARACTER: STAGE_NAME_CONTROL,
    }
)

#: Правило названия ЭТАПА -> строка файла. Ключ — текст отказа правила этапа (дом —
#: ``app/tasks/stages.py``), форма :data:`_STAGE_RULE_LINES`.
_TASK_STAGE_RULE_LINES: Final[Mapping[str, str]] = MappingProxyType(
    {
        TASK_STAGE_NAME_EMPTY: TASK_STAGE_NAME_EMPTY_LINE,
        TASK_STAGE_NAME_TOO_LONG: TASK_STAGE_NAME_TOO_LONG_LINE,
        TASK_STAGE_NAME_CONTROL_CHARACTER: TASK_STAGE_NAME_CONTROL_LINE,
    }
)

#: Предел эха значения оператора: длинная строка обрезается многоточием.
_ECHO_LIMIT: Final = 60

_AT: Final = re.compile(r"\(at line (\d+), column (\d+)\)$")
_AT_END: Final = "(at end of document)"

# ---------------------------------------------------------------------------
# Результаты
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SingleRefusal:
    """Файл не прочитан или не разобран: ОДНА строка оператору и сырой текст для журнала."""

    line: str
    #: Текст исключения как есть — только для ``structlog`` (P12-28), на экран не выходит.
    reason: str


@dataclass(frozen=True, slots=True)
class ParsedConfig:
    """Разобранный файл и каталог, от которого считаются пути внутри него."""

    raw: Mapping[str, object]
    base_dir: Path


@dataclass(frozen=True, slots=True)
class Installed:
    """Снимок установленного, снятый ВЫЗЫВАЮЩИМ (:func:`installed_now`) — валидатор реестров не
    читает: процесс ``tenant configure`` шину до проверки файла не трогает (ревизия 2 плана)."""

    #: Слой заказчика установлен (``layer_registry().identity``).
    layer: bool
    #: Инструменты агента установленного слоя (``layer_tools()``).
    layer_tools: frozenset[str]
    #: Реализации ``identity.canonicalize`` установленного слоя.
    canonicalizers: frozenset[str]
    #: Действия агента — имя -> ``Meta`` (``model_facing_commands()``).
    agent_tools: Mapping[str, type[CommandMeta]]
    #: Действия агента, которые нечем откатить (``unrecoverable_commands()``).
    unrecoverable: frozenset[str]


@dataclass(frozen=True, slots=True)
class ThemePlan:
    """Часть темы: явное снятие либо акцент и/или логотип — как у ``tenant.set_theme``."""

    reset: bool
    accent: Accent | None
    logo: bytes | None
    logo_facts: LogoFacts | None


@dataclass(frozen=True, slots=True)
class PolicyPlan:
    """Часть политики агента — ревизия целиком, кроме паузы, если файл её не называет."""

    #: ``None`` — ключа ``paused`` в файле нет: пауза — состояние контура, а не данные
    #: поставки, и проход переносит в новую ревизию ЖИВОЕ значение (WR-B05). Иначе повтор
    #: того же файла (RUNBOOK, после обновления) снимал бы паузу, которую администратор
    #: поставил на экране агента во время инцидента.
    paused: bool | None
    default_mode: PolicyMode
    rules: Mapping[str, PolicyMode]


@dataclass(frozen=True, slots=True)
class LayerPlan:
    """Часть слоя — включение целиком: что не названо, выключено."""

    tools: tuple[str, ...]
    identity_canonicalize: str | None


@dataclass(frozen=True, slots=True)
class PbxPlan:
    """АТС контура — пять ключей раздела телефонии, заданных вместе."""

    host: str
    port: int
    app: str
    username: str
    password_file: str


@dataclass(frozen=True, slots=True)
class TelephonyPlan:
    """Часть телефонии — декларативна целиком, как команда ``tenant.set_telephony``."""

    notice_text: str
    retention_days: int
    #: ``None`` — АТС в разделе не названа: её у контура нет.
    pbx: PbxPlan | None
    keep_copy_on_pbx: bool


@dataclass(frozen=True, slots=True)
class ConfigPlan:
    """План частей. ``None`` у раздела — «в файле нет — не тронуто» (кроме 41-ФЗ)."""

    regulated_41fz: bool
    theme: ThemePlan | None
    stages: tuple[str, ...] | None
    policy: PolicyPlan | None
    layer: LayerPlan | None
    telephony: TelephonyPlan | None = None
    #: Этапы задач по порядку, последний — финальный (план ``12.2-05``). Поле — в КОНЕЦ, с
    #: умолчанием: прежние вызывающие по позиции его не задевают (форма ``telephony``).
    task_stages: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class Checked:
    """Итог проверки файла для прохода: план ЛИБО ошибки — и разделы для проверки по базе.

    Проход проверяет по базе то, чего по файлу не узнать: живые стадии со сделками и
    столкновения ключей идентичности. Делает он это и тогда, когда в ДРУГОМ разделе файла
    ошибка (P12-20: «проверяется всё, что можно проверить»), поэтому разделы стадий и слоя
    приезжают отдельно — каждый, если он верен сам по себе.
    """

    plan: ConfigPlan | None
    errors: tuple[str, ...]
    stages: tuple[str, ...] | None
    layer: LayerPlan | None
    #: Раздел телефонии, верный сам по себе: проход сверяет путь пароля со слагом контура.
    telephony: TelephonyPlan | None = None
    #: Раздел этапов задач, верный сам по себе: проход сверяет его с живыми этапами и задачами.
    task_stages: tuple[str, ...] | None = None


# ---------------------------------------------------------------------------
# Снимок установленного
# ---------------------------------------------------------------------------


def installed_now() -> Installed:
    """Что установлено в ЭТОМ процессе — через единственный вход читателей слоя.

    ``layer_registry()`` зовётся ПЕРВЫМ: в процессе, не тронувшем шину (``corecrm tenant
    configure`` в свежем процессе), он и загружает реестр команд вместе со слоем (``12-11``).
    Импорты — в теле функции: ``app.layer`` ↔ ``tool_registry`` ↔ ``agent_policy_set``
    (замечание проверки планов фазы 12, п. 2).
    """
    from corecrm.app.layer import layer_registry, layer_tools

    registry = layer_registry()
    from corecrm.app.commands.agent_policy_set import unrecoverable_commands
    from corecrm.app.tool_registry import model_facing_commands

    return Installed(
        layer=registry.identity is not None,
        layer_tools=frozenset(layer_tools()),
        canonicalizers=frozenset(registry.canonicalizers),
        agent_tools=MappingProxyType(
            {name: command.Meta for name, command in model_facing_commands()}
        ),
        unrecoverable=unrecoverable_commands(),
    )


# ---------------------------------------------------------------------------
# Чтение и разбор — четыре одиночных отказа
# ---------------------------------------------------------------------------


def where(exc: tomllib.TOMLDecodeError) -> str | None:
    """Позиция ошибки разбора словами оператора; ``None`` — позиции не нашлось (P12-28)."""
    line, column = getattr(exc, "lineno", None), getattr(exc, "colno", None)
    if isinstance(line, int) and isinstance(column, int):
        return f"строка {line}, знак {column}"
    message = str(exc)
    if (found := _AT.search(message)) is not None:
        return f"строка {found[1]}, знак {found[2]}"
    if message.endswith(_AT_END):
        return "конец файла"
    return None


def not_toml(shown: str, position: str | None) -> str:
    """Строка «не разбирается как TOML» — с позицией или без неё."""
    return FILE_NOT_TOML.format(
        path=echoed(shown), where="" if position is None else f": {position}"
    )


def refused_total(count: int) -> str:
    """Итог отказа проверки: «ничего не применено — ошибок в файле: N»."""
    return REFUSED_TOTAL.format(count=count)


def read_config_file(path: Path, shown: str) -> ParsedConfig | SingleRefusal:
    """Прочитать и разобрать файл. ``shown`` — путь, как его НАБРАЛ оператор (для строки).

    Четыре одиночных отказа (P12-20): нет; не читается (права, каталог); не UTF-8; не
    TOML. BOM принимается (``utf-8-sig``).
    """
    name = echoed(shown)
    try:
        data = path.read_bytes()
    except FileNotFoundError as missing:
        return SingleRefusal(FILE_MISSING.format(path=name), _reason(missing))
    except OSError as unreadable:
        return SingleRefusal(FILE_UNREADABLE.format(path=name), _reason(unreadable))
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as undecodable:
        return SingleRefusal(FILE_NOT_UTF8.format(path=name), _reason(undecodable))
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as unparsable:
        return SingleRefusal(not_toml(shown, where(unparsable)), _reason(unparsable))
    return ParsedConfig(raw=raw, base_dir=path.parent)


def _reason(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# Эхо значений
# ---------------------------------------------------------------------------


def _cut(text: str) -> str:
    return text if len(text) <= _ECHO_LIMIT else f"{text[:_ECHO_LIMIT]}…"


def _toml(value: object) -> str:
    """Значение в форме TOML — для отказа ПО ТИПУ: кавычки строки и есть ошибка."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{_cut(echoed(value))}"'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        items = ", ".join(_toml(item) for item in value[:3])
        return f"[{items}{', …' if len(value) > 3 else ''}]"
    if isinstance(value, dict):
        return "{…}"
    return _cut(echoed(str(value)))


def _value(value: object) -> str:
    """Значение для отказа ПО СОДЕРЖИМОМУ: строка — как есть, прочее — формой TOML."""
    return _cut(echoed(value)) if isinstance(value, str) else _toml(value)


def _expected(path: str, kind: KeyType, value: object) -> str:
    return EXPECTED.format(
        path=path, what=_EXPECTED_WHAT[kind].format(path=path), value=_toml(value)
    )


def _is(kind: KeyType, value: object) -> bool:
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        # `bool` — подкласс `int`: `true` числом не является.
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "string array":
        return isinstance(value, list)
    return isinstance(value, dict)


def _unknown(table: Mapping[str, object], prefix: str) -> list[str]:
    """Ключи раздела ``prefix``, которых нет в схеме, — в порядке файла."""
    lines: list[str] = []
    for key in table:
        path = f"{prefix}.{key}" if prefix else key
        if prefix == "" and key == _SLUG_KEY:
            lines.append(SLUG_IN_FILE)
        elif path not in CONFIG_SCHEMA:
            lines.append(UNKNOWN_KEY.format(path=echoed(path)))
    return lines


def _typed(table: Mapping[str, object], prefix: str) -> list[str]:
    """Значения известных ключей раздела, не совпавшие с типом схемы."""
    lines: list[str] = []
    for key, value in table.items():
        path = f"{prefix}.{key}" if prefix else key
        kind = CONFIG_SCHEMA.get(path)
        if kind is not None and not _is(kind, value):
            lines.append(_expected(path, kind, value))
    return lines


# ---------------------------------------------------------------------------
# Разделы
# ---------------------------------------------------------------------------


def _theme(section: Mapping[str, object], base_dir: Path) -> tuple[ThemePlan | None, list[str]]:
    errors = _unknown(section, THEME_KEY) + _typed(section, THEME_KEY)
    for theme in THEMES:
        part = section.get(theme)
        if isinstance(part, dict):
            prefix = f"{THEME_KEY}.{theme}"
            errors += _unknown(part, prefix)
    reset = section.get("reset") is True
    # «Названо» — по ЗНАЧЕНИЯМ, а не по ключам (WR-B04): пустой `[theme.light]` оставляет в
    # разделе ключ `light` без единого значения, и план без акцента и логотипа команда
    # отвергла бы «ничего не названо» строкой дефекта, а контур без темы получил бы ложное
    # «уже было так». Пустая тема — отказ THEME_EMPTY (P12-23), как пустой `[theme]`.
    named = declares_accent(section) or "logo" in section
    if reset and named:
        return None, [*errors, RESET_WITH_THEME]
    if not reset and not named:
        return None, [*errors, THEME_EMPTY]

    accent_errors = validate_accent(section)
    errors += accent_errors
    logo: bytes | None = None
    facts: LogoFacts | None = None
    written = section.get("logo")
    if isinstance(written, str):
        logo, facts, logo_errors = _read_logo(base_dir, written)
        errors += logo_errors
    if errors:
        return None, errors
    accent = None if accent_errors else accent_or_raise(section)
    return ThemePlan(reset=reset, accent=accent, logo=logo, logo_facts=facts), []


def _read_logo(base_dir: Path, written: str) -> tuple[bytes | None, LogoFacts | None, list[str]]:
    """Логотип по пути из файла — от каталога файла, внутри него и не дальше предела чтения."""
    root = base_dir.resolve()
    target = (base_dir / written).resolve()
    if not target.is_relative_to(root):
        return None, None, [LOGO_OUTSIDE.format(name=echoed(written))]
    try:
        with target.open("rb") as handle:
            data = handle.read(LOGO_MAX_BYTES + 1)
            size = os.fstat(handle.fileno()).st_size
    except FileNotFoundError:
        return None, None, [logo_missing(written)]
    except OSError:
        return None, None, [LOGO_UNREADABLE.format(name=echoed(written))]
    if len(data) > LOGO_MAX_BYTES:
        # Предел чтения (`D-12-14`): правилу — начало и истинный вес, а не весь файл.
        _, errors = validate_logo(data[:LOGO_HEAD_BYTES], written, size=max(size, len(data)))
        return None, None, errors
    facts, errors = validate_logo(data, written)
    return (data if facts is not None else None), facts, errors


def _stages(section: Mapping[str, object]) -> tuple[tuple[str, ...] | None, list[str]]:
    errors = _unknown(section, "pipeline")
    if "stages" not in section:
        return None, [*errors, STAGES_MISSING]
    stages = section["stages"]
    if not isinstance(stages, list):
        return None, [*errors, _expected("pipeline.stages", "string array", stages)]
    if not stages:
        return None, [*errors, STAGES_EMPTY]
    names: list[str] = []
    first_of: dict[str, int] = {}
    for position, item in enumerate(stages, start=1):
        path = f"pipeline.stages[{position}]"
        if not isinstance(item, str):
            errors.append(STAGE_NOT_TEXT.format(path=path, value=_toml(item)))
            continue
        try:
            name = validate_name(item)
        except StageInvariantError as bad:
            errors.append(_STAGE_RULE_LINES[str(bad)].format(path=path, limit=STAGE_NAME_MAX))
            continue
        key = name.lower()
        if key in first_of:
            errors.append(
                STAGE_DUPLICATE.format(
                    path=path, name=echoed(name), first=f"pipeline.stages[{first_of[key]}]"
                )
            )
            continue
        first_of[key] = position
        names.append(name)
    return (None, errors) if errors else (tuple(names), [])


def _task_stages(section: Mapping[str, object]) -> tuple[tuple[str, ...] | None, list[str]]:
    """Раздел ``[tasks]``: форма :func:`_stages`, правило имени — ЭТАПА, не меньше двух.

    Последний элемент — финальный этап; что он значит для живых этапов (переименование, а не
    заведение), решает проход по базе (``configure._task_stage_plan``).
    """
    errors = _unknown(section, "tasks")
    if "stages" not in section:
        return None, [*errors, TASK_STAGES_MISSING]
    stages = section["stages"]
    if not isinstance(stages, list):
        return None, [*errors, _expected("tasks.stages", "string array", stages)]
    if len(stages) < 2:
        return None, [*errors, TASK_STAGES_TOO_FEW.format(count=len(stages))]
    names: list[str] = []
    first_of: dict[str, int] = {}
    for position, item in enumerate(stages, start=1):
        path = f"tasks.stages[{position}]"
        if not isinstance(item, str):
            errors.append(TASK_STAGE_NOT_TEXT.format(path=path, value=_toml(item)))
            continue
        try:
            name = validate_task_stage_name(item)
        except StageInvariantError as bad:
            errors.append(_TASK_STAGE_RULE_LINES[str(bad)].format(path=path, limit=STAGE_NAME_MAX))
            continue
        key = name.lower()
        if key in first_of:
            errors.append(
                TASK_STAGE_DUPLICATE.format(
                    path=path, name=echoed(name), first=f"tasks.stages[{first_of[key]}]"
                )
            )
            continue
        first_of[key] = position
        names.append(name)
    return (None, errors) if errors else (tuple(names), [])


def _mode(value: object) -> PolicyMode | None:
    return value if isinstance(value, str) and value in POLICY_MODES else None


def _policy(
    section: Mapping[str, object], installed: Installed
) -> tuple[PolicyPlan | None, list[str]]:
    errors = _unknown(section, "agent_policy")
    default_mode: PolicyMode | None = None
    if "default_mode" not in section:
        errors.append(POLICY_DEFAULT_MISSING)
    else:
        default_mode = _mode(section["default_mode"])
        if default_mode is None:
            errors.append(
                POLICY_MODE_BAD.format(
                    path="agent_policy.default_mode", value=_value(section["default_mode"])
                )
            )
    # Пауза — НЕ умолчанием `false` (WR-B05): нет ключа — `None`, пауза контура не трогается.
    paused = section.get("paused")
    if paused is not None and not isinstance(paused, bool):
        errors.append(_expected("agent_policy.paused", "boolean", paused))
    rules: dict[str, PolicyMode] = {}
    written = section.get("rules", {})
    if not isinstance(written, dict):
        errors.append(_expected("agent_policy.rules", "string table", written))
    else:
        for name, value in written.items():
            path = f'agent_policy.rules."{echoed(name)}"'
            mode = _mode(value)
            if name not in installed.agent_tools:
                errors.append(POLICY_NOT_A_TOOL.format(path=path, name=echoed(name)))
            if mode is None:
                errors.append(POLICY_MODE_BAD.format(path=path, value=_value(value)))
            elif mode == WIDEST and name in installed.unrecoverable:
                errors.append(POLICY_NO_WAY_BACK.format(path=path, name=echoed(name)))
            else:
                rules[name] = mode
    if errors or default_mode is None or not (paused is None or isinstance(paused, bool)):
        return None, errors

    # Вердикт — ТОЙ ЖЕ функцией, которой решает шина: своё «rules.get(name, default)»
    # было бы вторым определением одного слова (довод валидатора `agent.policy_set`).
    # Пауза, которую файл не называет, проверяется как СНЯТАЯ: экран агента вправе снять
    # её в любой момент, и тогда `auto` умолчанием дошло бы до действия без отката.
    acting = ActingPolicy(
        revision=None, paused=paused is True, default_mode=default_mode, rules=rules
    )
    for name in sorted(installed.unrecoverable):
        meta = installed.agent_tools.get(name)
        if name in rules or meta is None:
            continue
        if verdict_of(acting, meta).mode == WIDEST:
            errors.append(POLICY_NO_WAY_BACK_BY_DEFAULT.format(name=echoed(name)))
    if errors:
        return None, errors
    return PolicyPlan(paused=paused, default_mode=default_mode, rules=MappingProxyType(rules)), []


def _layer(
    section: Mapping[str, object], installed: Installed
) -> tuple[LayerPlan | None, list[str]]:
    errors = [
        LAYER_UNKNOWN_POINT.format(path=echoed(f"layer.{key}"))
        for key in section
        if f"layer.{key}" not in CONFIG_SCHEMA
    ]
    errors += _typed(section, "layer")
    tools_written = section.get("tools", [])
    tools = (
        [item for item in tools_written if isinstance(item, str)]
        if isinstance(tools_written, list)
        else []
    )
    if isinstance(tools_written, list):
        errors += [
            _expected(f"layer.tools[{position}]", "string", item)
            for position, item in enumerate(tools_written, start=1)
            if not isinstance(item, str)
        ]
    written = section.get("identity_canonicalize")
    canonicalizer = written if isinstance(written, str) else None
    if tools or canonicalizer is not None:
        if not installed.layer:
            errors.append(LAYER_NOT_INSTALLED)
        else:
            errors += [unknown_tool(name) for name in tools if name not in installed.layer_tools]
            if canonicalizer is not None and canonicalizer not in installed.canonicalizers:
                errors.append(unknown_canonicalizer(canonicalizer))
    if errors:
        return None, errors
    return LayerPlan(tools=tuple(sorted(set(tools))), identity_canonicalize=canonicalizer), []


def _telephony(section: Mapping[str, object]) -> tuple[TelephonyPlan | None, list[str]]:
    """Раздел ``[telephony]``: ключи, типы, затем свои правила — строками в порядке схемы.

    Правила — те же, что держат команда ``tenant.set_telephony`` и CHECK-и ``0048``, и строки
    у них из одного дома (:data:`BLANK_VALUE`, :data:`PASSWORD_FILE_FORM` — у команды): файл
    обязан отказать раньше команды, иначе проход упал бы посреди применения строкой дефекта.
    """
    prefix = TELEPHONY_KEY
    errors = _unknown(section, prefix) + _typed(section, prefix)

    notice = section.get("notice_text")
    if "notice_text" not in section:
        errors.append(
            TELEPHONY_REQUIRED.format(path=f"{prefix}.notice_text", what=TELEPHONY_NOTICE_WHAT)
        )
    elif isinstance(notice, str) and not notice.strip():
        errors.append(TELEPHONY_NOTICE_EMPTY)
    retention = section.get("retention_days")
    if "retention_days" not in section:
        errors.append(
            TELEPHONY_REQUIRED.format(
                path=f"{prefix}.retention_days", what=TELEPHONY_RETENTION_WHAT
            )
        )
    elif isinstance(retention, int) and _is("integer", retention) and retention <= 0:
        errors.append(TELEPHONY_RETENTION_BAD.format(value=_value(retention)))

    written = [key for key in TELEPHONY_PBX_KEYS if key in section]
    if written and len(written) != len(TELEPHONY_PBX_KEYS):
        missing = ", ".join(key for key in TELEPHONY_PBX_KEYS if key not in section)
        errors.append(TELEPHONY_PBX_PARTIAL.format(missing=missing))
    for key in TELEPHONY_PBX_KEYS:
        value = section.get(key)
        path = f"{prefix}.{key}"
        if key == "pbx_port":
            if isinstance(value, int) and _is("integer", value) and not 1 <= value <= 65535:
                errors.append(TELEPHONY_PORT_BAD.format(value=_value(value)))
        elif key == "pbx_password_file":
            if isinstance(value, str) and not is_pbx_password_path(value):
                errors.append(TELEPHONY_PASSWORD_FILE_BAD.format(path=path, value=_value(value)))
        elif isinstance(value, str) and (
            not value.strip()
            or any(char.isspace() or not char.isprintable() for char in value.strip())
        ):
            errors.append(f"{path}: {BLANK_VALUE}")

    if errors:
        return None, errors
    assert isinstance(notice, str) and isinstance(retention, int)
    pbx: PbxPlan | None = None
    if written:
        host, port, stasis = section["pbx_host"], section["pbx_port"], section["pbx_app"]
        username, password_file = section["pbx_username"], section["pbx_password_file"]
        assert isinstance(host, str) and isinstance(port, int) and isinstance(stasis, str)
        assert isinstance(username, str) and isinstance(password_file, str)
        pbx = PbxPlan(
            host=host.strip(),
            port=port,
            app=stasis.strip(),
            username=username.strip(),
            password_file=password_file,
        )
    keep = section.get("keep_copy_on_pbx", False)
    return (
        TelephonyPlan(
            notice_text=notice.strip(),
            retention_days=retention,
            pbx=pbx,
            keep_copy_on_pbx=keep is True,
        ),
        [],
    )


# ---------------------------------------------------------------------------
# Проверка целиком
# ---------------------------------------------------------------------------


def validate_config(
    raw: Mapping[str, object], base_dir: Path, *, installed: Installed
) -> tuple[ConfigPlan | None, list[str]]:
    """Проверить файл ЦЕЛИКОМ: план частей и ``[]`` — либо ``None`` и ВСЕ ошибки разом.

    Порядок строк — порядок ключей: класс по 41-ФЗ, ключи корня (в порядке файла), затем
    разделы в порядке частей — тема, стадии, политика, слой, телефония, этапы задач.
    """
    errors: list[str] = []
    regulated = raw.get(REGULATED_KEY)
    if REGULATED_KEY not in raw:
        errors.append(REGULATED_MISSING)
    elif not isinstance(regulated, bool):
        errors.append(_expected(REGULATED_KEY, "boolean", regulated))
    errors += _unknown(raw, "")
    errors += [line for line in _typed(raw, "") if not line.startswith(f"{REGULATED_KEY}:")]

    theme: ThemePlan | None = None
    stages: tuple[str, ...] | None = None
    policy: PolicyPlan | None = None
    layer: LayerPlan | None = None
    telephony: TelephonyPlan | None = None
    task_stages: tuple[str, ...] | None = None
    section = raw.get("theme")
    if isinstance(section, dict):
        theme, found = _theme(section, base_dir)
        errors += found
    section = raw.get("pipeline")
    if isinstance(section, dict):
        stages, found = _stages(section)
        errors += found
    section = raw.get("agent_policy")
    if isinstance(section, dict):
        policy, found = _policy(section, installed)
        errors += found
    section = raw.get("layer")
    if isinstance(section, dict):
        layer, found = _layer(section, installed)
        errors += found
    section = raw.get(TELEPHONY_KEY)
    if isinstance(section, dict):
        telephony, found = _telephony(section)
        errors += found
    section = raw.get("tasks")
    if isinstance(section, dict):
        task_stages, found = _task_stages(section)
        errors += found

    if errors or not isinstance(regulated, bool):
        return None, errors
    return (
        ConfigPlan(
            regulated_41fz=regulated,
            theme=theme,
            stages=stages,
            policy=policy,
            layer=layer,
            telephony=telephony,
            task_stages=task_stages,
        ),
        [],
    )


def check_file(raw: Mapping[str, object], base_dir: Path, *, installed: Installed) -> Checked:
    """:func:`validate_config` плюс разделы стадий, слоя, телефонии и этапов, верные сами."""
    plan, errors = validate_config(raw, base_dir, installed=installed)
    if plan is not None:
        return Checked(
            plan=plan,
            errors=(),
            stages=plan.stages,
            layer=plan.layer,
            telephony=plan.telephony,
            task_stages=plan.task_stages,
        )
    pipeline, layer = raw.get("pipeline"), raw.get("layer")
    telephony, tasks = raw.get(TELEPHONY_KEY), raw.get("tasks")
    stages = _stages(pipeline)[0] if isinstance(pipeline, dict) else None
    enabled = _layer(layer, installed)[0] if isinstance(layer, dict) else None
    declared = _telephony(telephony)[0] if isinstance(telephony, dict) else None
    task_stages = _task_stages(tasks)[0] if isinstance(tasks, dict) else None
    return Checked(
        plan=None,
        errors=tuple(errors),
        stages=stages,
        layer=enabled,
        telephony=declared,
        task_stages=task_stages,
    )
