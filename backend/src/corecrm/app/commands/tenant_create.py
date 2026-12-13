"""``tenant.create`` — завести контур: строку реестра и его роли (TENANT-05, TENANT-01).

**Строка контура рождается КОМАНДОЙ, а не вставкой.** Ревизия ``0042`` навесила
``zz_audit`` на ``app.tenant``, и вставка мимо действия даёт образ с ПУСТЫМ
``action_id`` — «событие, которого никто не совершал» (класс ``D-10-37``). Заводить
контур вставкой в той фазе, что включила его аудит, значило бы отгрузить дефект
вместе с прибором, который его ловит. Здесь у строки есть владелец действия,
строка ``app.action_log`` и объявленная необратимость.

**Шов вставки найден замером, второго пути нет.** Политика ``app.tenant`` объявлена
``for all`` с ``using`` И ``with check`` по ``app.tenant_id`` (ревизия ``0001``),
грант — ``insert``. Прикладная роль вставляет строку НОВОГО контура, если тенант
сессии и есть этот контур; роли кладёт дверь ``app.provision_default_roles``
(ревизия ``0042``), потому что ``insert`` на ``app.role``/``app.role_capability``
прикладной роли не выдан и выдаваться не должен.

Пять решений ``Meta`` — каждое абзацем, а не «как у всех».

**``surfaces`` — только ``api``.** Агент контуров не заводит: «агент не заводит себе
инструменты» (``custom_field_create.py:8-12``), а контур — самый крупный инструмент
из всех. Права ``tenant:create`` у агента нет, и поверхность — вторая половина того
же рубежа.

**``capability = "tenant:create"``, ``authorize = None``.** Право сводится к
capability целиком: у заведения контура нет ответственного и нет дерева
подчинения, проверять хуку нечего. Кто вправе применить право — решает не хук, а
физика сессии (абзац о поле ниже).

**``reversibility = IRREVERSIBLE`` — решение принято ДО кода, и вот разбор.** Тронутых
таблиц ТРИ: ``app.tenant`` (строка реестра), ``app.role`` (четыре роли) и
``app.role_capability`` (их права). Обратный дифф для INSERT — это DELETE по всем
трём, а ``delete`` на ``app.role``/``app.role_capability`` прикладной роли не выдан
вовсе: откатчик, исполняемый под ней, упал бы на первой же строке. Но и будь право —
удалить строку реестра нельзя, не удалив всё, что успело на неё сослаться:
таблицы контура несут ``tenant_id`` со ссылкой на ``app.tenant``, и через
неделю обратное к заведению контура — это снос людей, клиентов, документов и
истории. Кнопка «Откатить» на такой команде либо падала бы в рантайме, либо, хуже,
срабатывала. ``10-PATTERNS § 2.3`` прескриптивно: ``REVERSIBLE`` без проверенного
обратного диффа по ВСЕМ тронутым таблицам рисует кнопку, падающую в рантайме.
``COMPENSATABLE`` тоже неверно: компенсации у заведения контура нет — снятие
контура есть отдельная операция эксплуатации, а не «отменить последнее действие».
§ Класс записи контракта говорит то же с другой стороны: «кнопки „Откатить“ нет ни
на одной поверхности фазы».

**``subject = Subject("tenant", "contour_id")``, ``idempotency = "required"``.**
Субъект действия — сам рождаемый контур. Ключ обязателен: обрыв сети на заведении
контура — норма, а не исключение, и повтор доставки обязан ответить исходом первой,
а не заводить второй контур или отказывать ``SLUG_TAKEN`` на собственной строке.

**Поле называется ``contour_id``, а не ``tenant_id``, и это НЕ обход TENANT-04.**
Реестр команд отвергает поле ``tenant_id`` на любом уровне вложенности
(``FORBIDDEN_FIELD_NAMES``): тенант берётся из контекста сессии, а не из аргументов,
иначе «сделай это в тенанте B» становится межтенантной записью. Здесь аргумент
тенанта НЕ ВЫБИРАЕТ — он называет субъект, и субъект обязан совпадать с тенантом
сессии: иное значение отвергается объявленным :data:`FOREIGN_TENANT` ДО вставки, а
``with check`` политики реестра остаётся вторым рубежом. Поле нужно затем же, зачем
``stage_id`` у ``stage.create``: идентификатор приходит СНАРУЖИ, иначе субъект
действия неизвестен до вставки, а идемпотентность перестаёт быть сквозной.

**Следствие названо вслух: живой контур этой командой второй контур не заведёт.**
Сессия живого администратора принадлежит его контуру; чужой ``contour_id`` даёт
:data:`FOREIGN_TENANT`, свой — :data:`CONTOUR_TAKEN`, и даёт его ДО вставки, то есть
не доходя до глобальной уникальности ``slug``: занятость чужого слага через
поверхность ``api`` не узнаётся. Рождать контур может только актор, чей тенант
сессии ещё не существует, — проход онбординга ``11-08``.

**Строки ленты у команды нет, и это следствие, а не пропуск.** Лента принадлежит
истории КАРТОЧКИ клиента: шина пишет ``history_event`` только при
``subject.kind == "client"``, а субъект здесь — контур. След действия при этом
полный: строка ``app.action_log`` и образы ``audit.change_log`` по всем трём таблицам
с её номером (``zz_audit`` на реестре — ревизия ``0042``, на ролях — ``0004``).
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, constraint_name_of, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.defaults import DEFAULT_ROLES

__all__ = [
    "CONTOUR_NAME_MAX",
    "CONTOUR_TAKEN",
    "FOREIGN_TENANT",
    "NAME_CONTROL_CHARACTER",
    "NAME_EMPTY",
    "NAME_TOO_LONG",
    "SLUG_INVALID",
    "SLUG_TAKEN",
    "TIMEZONE_UNKNOWN",
    "CreateTenant",
    "create_tenant",
    "default_role_spec",
    "validate_contour_name",
    "validate_slug",
]

#: Предел имени контура в ЗНАКАХ (P11-14). Держит его КОМАНДА, а не экран.
#: Арифметика контракта: 32 знака Label 13/20 ≈ 218px, верхняя панель на 1280
#: держит 48 + 80 + 24 + 218 + 32 + 240 + 72 + 16 + 40 = 770 из 1280. Обрезка на
#: экране нарушила бы правило 9 линта («юрлица и ФИО не обрезаются никогда»);
#: отказ на входе — нет. Полное юридическое имя второй колонкой не заводится:
#: заказчик в скелете называется родовым именем, а не юридическим.
CONTOUR_NAME_MAX: Final = 32

#: Пустое имя после обрезки краёв. Строка реестра без имени — контур, который
#: верхняя панель назвать не может.
NAME_EMPTY: Final = "Имя контура не может быть пустым"

#: Имя длиннее предела. Текст называет ПРИЧИНУ, а не только число: человек,
#: получивший отказ, должен понять, что сокращать имя — решение, а не прихоть.
NAME_TOO_LONG: Final = (
    f"Имя контура длиннее {CONTOUR_NAME_MAX} знаков: оно стоит в верхней панели "
    "целиком и не обрезается — сократите его"
)

#: Управляющий символ внутри имени (``D-12-40``, ``UR-10``): категории Юникода ``Cc`` (C0, DEL,
#: C1) и ``Cf`` (невидимые знаки формата — U+200B, U+FEFF). Имя печатают верхняя панель и экран
#: выбора контура (409): перевод строки рвёт строку, а C1 и знак формата — невидимый «знак» на
#: панели, по которому два имени различимы только базой. Номер символа в строке — затем, чтобы
#: оператор нашёл невидимое. Правило по КАТЕГОРИЯМ, а не по диапазону ``< " "`` (форма
#: ``deals/stages.py``): диапазон пропускает C1 и знаки формата.
NAME_CONTROL_CHARACTER: Final = (
    "Имя контура содержит управляющий символ {code}: переводы строки, табуляции и невидимые"
    " знаки в имени не допускаются — уберите его"
)

#: Категории Юникода, которых в имени контура быть не может (``NAME_CONTROL_CHARACTER``).
_CONTROL_CATEGORIES: Final = frozenset({"Cc", "Cf"})

#: Машинное имя контура: строчная латиница, цифры, дефис между ними. Им контур
#: называют в командах эксплуатации, и пробел или регистр в нём дали бы два
#: «одинаковых» слага, различимых только базой.
SLUG_INVALID: Final = "Машинное имя контура — строчная латиница и цифры, слова через дефис"

#: Шаблон слага. Классы перечислены ЯВНО, без PCRE-шорткатов: тот же запрет, что
#: в tool-схемах (``\\d``/``\\w`` в llama.cpp не поддержаны), держится и здесь,
#: чтобы правило не разошлось само с собой при переносе в схему.
_SLUG_PATTERN: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

#: Чужой контур. Объявленный код ДО вставки, а не молчаливый отказ RLS: с
#: ``with check`` Postgres отвергнет вставку, но сообщение будет про политику, а не
#: про то, что человек попросил чужой контур.
FOREIGN_TENANT: Final = (
    "Контур можно завести только из его собственной сессии: идентификатор не "
    "совпадает с контуром сессии"
)

#: Контур уже есть. Ответ на повтор БЕЗ ключа первой доставки и на попытку живого
#: контура «завести себя». Повтор С тем же ключом этого отказа не видит — шина
#: отвечает исходом первой доставки.
CONTOUR_TAKEN: Final = "Этот контур уже заведён"

#: Машинное имя занято другим контуром. Уникальность слага глобальна по природе
#: реестра; достижим отказ только из сессии ещё не существующего контура — см.
#: докстроку модуля, абзац о следствии.
SLUG_TAKEN: Final = "Машинное имя контура уже занято другим контуром"

#: Часовой пояс, которого не знает база. Проверка — по ``pg_timezone_names``,
#: потому что потребитель величины — сама база (``at time zone t.timezone`` в
#: дайджесте и задачах): пояс, которого она не знает, сломал бы эти запросы у
#: живого контура, а не у формы заведения.
TIMEZONE_UNKNOWN: Final = "Такого часового пояса база не знает"

_EXISTS_SQL: Final[LiteralString] = "select 1 from app.tenant where id = %s"

_TIMEZONE_SQL: Final[LiteralString] = "select 1 from pg_catalog.pg_timezone_names where name = %s"

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.tenant (id, slug, display_name, timezone) values (%s, %s, %s, %s)"
)

#: Дверь провижининга ревизии ``0042``. Состава прав она не решает — он едет
#: аргументом из :func:`default_role_spec`.
_DOOR_SQL: Final[LiteralString] = "select app.provision_default_roles(%s, %s::jsonb)"


def validate_contour_name(value: str) -> str:
    """Правило имени контура: края обрезаются, пусто нельзя, управляющих символов нельзя,
    длиннее 32 знаков нельзя.

    Чистая функция: её зовёт валидатор команды и — до отправки команды — проход
    онбординга ``11-08``, чтобы отказ пришёл человеку строкой, а не трассой.
    Возвращает ОБРЕЗАННОЕ значение: предел меряется по тому, что ляжет в базу, и
    управляющие символы ищутся в нём же (пробельные C0 по краям в базу не попадают).
    """
    name = value.strip()
    if not name:
        raise ValueError(NAME_EMPTY)
    for character in name:
        if unicodedata.category(character) in _CONTROL_CATEGORIES:
            raise ValueError(NAME_CONTROL_CHARACTER.format(code=f"U+{ord(character):04X}"))
    if len(name) > CONTOUR_NAME_MAX:
        raise ValueError(NAME_TOO_LONG)
    return name


def validate_slug(value: str) -> str:
    """Правило машинного имени: края обрезаются, остальное — шаблон целиком."""
    slug = value.strip()
    if _SLUG_PATTERN.fullmatch(slug) is None:
        raise ValueError(SLUG_INVALID)
    return slug


def default_role_spec() -> str:
    """Состав ролей двери — jsonb-массив ``{code, display_name, capabilities}``.

    Собирается из ``DEFAULT_ROLES`` при КАЖДОМ вызове и не кэшируется константой
    модуля: связанное имя замерло бы на значении момента импорта (довод
    ``_budgets``, ``api/agent.py``). Порядок ролей и прав отсортирован — один и тот
    же состав даёт одну и ту же строку.
    """
    return json.dumps(
        [
            {
                "code": role.value,
                "display_name": defaults.display_name,
                "capabilities": sorted(str(item) for item in defaults.capabilities),
            }
            for role, defaults in sorted(DEFAULT_ROLES.items(), key=lambda pair: pair[0].value)
        ],
        ensure_ascii=False,
    )


@register
class CreateTenant(Command):
    """Завести контур: строку реестра и его роли с правами по умолчанию."""

    #: Идентификатор рождаемого контура. Обязан совпадать с тенантом сессии —
    #: почему поле так называется и почему это не выбор тенанта, сказано в
    #: докстроке модуля.
    contour_id: UUID
    slug: str = Field(description="Машинное имя контура: строчная латиница, цифры, дефис")
    display_name: str = Field(
        description=f"Имя контура для верхней панели, до {CONTOUR_NAME_MAX} знаков"
    )
    #: Часовой пояс контура. Умолчания НЕТ: оно уже есть у колонки (ревизия
    #: ``0001``), и второе здесь стало бы вторым домом одной величины.
    timezone: str = Field(description="Часовой пояс контура, например Europe/Moscow")

    class Meta(CommandMeta):
        name = "tenant.create"
        surfaces = frozenset({"api"})
        capability = "tenant:create"
        authorize = None
        reversibility = Reversibility.IRREVERSIBLE
        subject = Subject("tenant", "contour_id")
        idempotency = "required"

    @field_validator("display_name")
    @classmethod
    def _name_fits_the_top_bar(cls, value: str) -> str:
        """Предел — у команды, а не у экрана (P11-14); здесь только вызов правила."""
        return validate_contour_name(value)

    @field_validator("slug")
    @classmethod
    def _slug_is_a_machine_name(cls, value: str) -> str:
        return validate_slug(value)


@handles(CreateTenant)
async def create_tenant(command: CreateTenant, ctx: CommandContext) -> FeedFacts:
    """Три шага в одной транзакции шины: отказ на чужой контур, строка реестра, роли."""
    # (1) Чужой контур — объявленным кодом и ДО вставки. `with check` политики
    # реестра остаётся вторым рубежом и не убирается: два независимых рубежа
    # против одной ошибки — та же дисциплина, что у CAPABILITY_PATTERN и CHECK.
    if command.contour_id != ctx.actor.tenant:
        raise CommandRejected(FOREIGN_TENANT)

    # Свой контур уже есть — отказ ДО вставки, а не всплытие первичного ключа:
    # вставка проверила бы и глобальный `slug`, и ответ зависел бы от порядка
    # уникальных индексов, то есть был бы оракулом чужого слага (докстрока).
    cursor = await ctx.uow.execute(_EXISTS_SQL, (str(command.contour_id),))
    if await cursor.fetchone() is not None:
        raise CommandRejected(CONTOUR_TAKEN)

    cursor = await ctx.uow.execute(_TIMEZONE_SQL, (command.timezone,))
    if await cursor.fetchone() is None:
        raise CommandRejected(TIMEZONE_UNKNOWN)

    # (2) Строка реестра — внутри действия: `app.begin_action` уже выставил
    # `app.action_id`, и `zz_audit` реестра кладёт образ с его номером.
    try:
        await ctx.uow.execute(
            _INSERT_SQL,
            (str(command.contour_id), command.slug, command.display_name, command.timezone),
        )
    except Exception as conflict:
        # Конфликт читается по ИМЕНИ констрейнта, а не по тексту драйвера
        # (`stage_create.py`). Оба имени — умолчания PostgreSQL для объявления
        # ревизии `0001` (`primary key`, `unique`).
        constraint = constraint_name_of(conflict)
        if constraint == "tenant_slug_key":
            raise CommandRejected(SLUG_TAKEN) from conflict
        if constraint == "tenant_pkey":
            # Гонка двух первых доставок с РАЗНЫМИ ключами: проверка выше их
            # обеих пропустила, первичный ключ остановил вторую.
            raise CommandRejected(CONTOUR_TAKEN) from conflict
        raise

    # (3) Роли — через объявленную дверь, ровно один раз. Состав собирается
    # здесь, а не в константе модуля (см. `default_role_spec`).
    cursor = await ctx.uow.execute(_DOOR_SQL, (str(command.contour_id), default_role_spec()))
    row = await cursor.fetchone()
    roles = 0 if row is None or row[0] is None else int(row[0])

    # Имени контура в payload нет: имя переименовываемо, а след бессрочен.
    return FeedFacts(
        title="Заведён контур",
        payload={"contour_id": str(command.contour_id), "roles": roles},
    )
