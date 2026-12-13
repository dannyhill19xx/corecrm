"""``user.create`` — завести человека контура с ролью и паролем (TENANT-05, план ``11-07``).

**До этой команды людей контура клал ТОЛЬКО загрузчик сида** (``seed/loader._INSERTS``)
— ролью-владельца, в одной транзакции, с погашенными триггерами аудита. То есть
ровно тем путём, который решение 1 владельца запрещает: выдача прав человеку
была бесследной. Теперь путь один и тот же, что у любой другой записи, — шина
команд: строка ``action_log``, образ в ``audit.change_log``, право и объявленный
откат.

**``surfaces`` — только ``api``.** Агент акторов не заводит. Довод дословно тот же,
что у ``custom_field.create``: «в фазе 5 это же ограничение не даст
промпт-инжекшну „заведи поле и запиши туда“ стать путём обхода валидации». Человек
с правами — предмет того же класса, только дороже: «заведи администратора с таким
паролем» — это захват контура одним письмом. Права ``user:create`` у агента нет
(``DEFAULT_ROLES``, ревизия ``0043``), и поверхность команды — вторая половина
того же рубежа.

**``compensatable``, а не ``reversible`` и не ``irreversible`` — решение записано до
кода.** Тронутая таблица одна, ``app.app_user`` (замыкание ``app.user_subtree``
перестраивает триггер ``0005``, команда его не пишет). Обратный дифф для INSERT
— это DELETE, и ``delete`` на ``app.app_user`` прикладной роли ВЫДАН (ревизия
``0001``) — в отличие от стадии, у которой его нет. Но выданное право не делает
DELETE правильным откатом: человек — субъект прав и автор строк журнала. На
строку ``app.app_user`` ссылаются сессии, задачи, ответственные, записи ленты; с
первого же входа обратный дифф падал бы на внешнем ключе, то есть кнопка
«Откатить» работала бы ровно до момента, когда она нужна. А удачный DELETE
стёр бы субъекта строк бессрочного журнала (D-15) — «кто это сделал» перестало
бы иметь ответ. Человек, которого уже видели строки ленты и журнала, снимается
ДЕАКТИВАЦИЕЙ (``is_active = false``; неактивная учётка на входе не совпадает
никогда — ``api/auth.py::confirmed_accounts``), и именно это означает «Откатить» у
команды, которая его завела.

``irreversible`` неверно по той же причине с другой стороны: обратное состояние
определено и достижимо одной колонкой — это компенсация, а не невозможность.
(Необратимая команда в продукте ровно одна, ``tenant.create``, и узел
``tests/eval/test_agent_injection.py`` держит именно это.)

**Хука ``@compensates`` у этой команды НЕТ — намеренно, формой ``stage.create``.**
Продуктовой команды деактивации в дереве пока нет; пока её нет, ``action.revert``
отвечает объявленным ``NOT_REVERSIBLE``, а не падает в рантайме. Компенсация
приезжает вместе с командой деактивации (долг ``D-11-13``), и тогда же узел
``test_user_create_is_registered_with_its_decisions`` переворачивается.

**Роль ищется по КОДУ в своём тенанте, а не принимается ``role_id``.** ``role_id``
чужого контура был бы идентификатором, который вызывающий не может проверить, а
RLS отфильтровала бы его молча, и отказ пришёл бы не про то (внешний ключ
``app_user_role_same_tenant_fk``, а не «такой роли нет»). Код роли ограничен
:data:`~corecrm.domain.access.HUMAN_ROLES`: агентская роль людям не назначается
(ACCESS-04, узел ``tests/integration/test_agent_identity.py``), и команда не имеет
права его обойти.

**Пароль в бессрочный журнал не попадает.** Поле называется ``password``, и это
законно: ``SENSITIVE_KEYS`` шины подменяет значение на «скрыто» ДО записи
``action_log.params``. Хеш в образе ``audit.change_log`` маскирует триггер
(``0004``: ``password_hash`` — секретная колонка). Узел читает СТРОКУ журнала, а не
список ключей.

**Строки ленты у этой команды нет, и это не пропуск** — субъект не клиент, шина
пишет ``history_event`` только при ``subject.kind == "client"``. След полный:
``action_log`` плюс образ в ``audit.change_log``.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue, field_validator

from corecrm.app.bus import (
    CommandContext,
    CommandRejected,
    SubjectNotFound,
    constraint_name_of,
    handles,
)
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.domain.access import HUMAN_ROLES

__all__ = [
    "DISPLAY_NAME_EMPTY",
    "EMAIL_INVALID",
    "EMAIL_MAX_LENGTH",
    "EMAIL_TAKEN",
    "ID_TAKEN",
    "NO_HASHER",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "PASSWORD_TOO_LONG",
    "PASSWORD_TOO_SHORT",
    "ROLE_NOT_FOUND",
    "ROLE_NOT_HUMAN",
    "CreateUser",
    "create_user",
]

#: Предел длины почты — RFC 5321 (64 + 1 + 255), и он же у формы входа
#: (``LoginRequest.email``): почту, которую форма не примет, заводить нельзя.
EMAIL_MAX_LENGTH: Final = 320

#: Нижний предел пароля — ASVS V2.1.1 (не короче 12 знаков). Тот стандарт, на
#: который уже опирается хеш (``adapters/security/passwords.py``, ASVS V2.4).
PASSWORD_MIN_LENGTH: Final = 12

#: Верхний предел пароля — ТОТ ЖЕ, что у формы входа (``LoginRequest.password``):
#: пароль длиннее неё завёл бы человека, который не войдёт никогда. Равенство
#: держит узел ``test_the_password_bounds_are_the_bounds_of_the_login_form``.
PASSWORD_MAX_LENGTH: Final = 1024

#: Отказ на код роли, которой у людей нет (в том числе ``agent``). Допустимые
#: коды текст не перечисляет: их перечисляет схема (``enum``), и второй список в
#: тексте разошёлся бы с ``HUMAN_ROLES`` молча.
ROLE_NOT_HUMAN: Final = (
    "Код роли не принадлежит людям: агентская роль и неизвестные коды человеку не назначаются"
)

#: Роли с таким кодом нет В ЭТОМ контуре — контур не провижинен. Чужой тенант и
#: несуществующая роль неразличимы: RLS отфильтровывает строку до ``where``.
ROLE_NOT_FOUND: Final = "такой роли в контуре нет"

#: Почта занята в этом контуре. Не оракул: список людей своего контура
#: администратор видит на том же экране, а уникальность почты per-tenant
#: (``0001_foundation``), так что о чужих контурах отказ не говорит ничего.
#: Обратная сторона той же per-tenant уникальности — почта соседа, заведённая
#: здесь, — входа у соседа больше НЕ отнимает: вход сверяет пароль со всеми
#: учётками почты, и пароль выбирает учётку (``D-11-12``, решение владельца
#: 2026-11-04, закрыто планом ``11-21``). Поэтому и проверять почту в чужих
#: контурах команде незачем — и не вправе: такой отказ был бы оракулом
#: существования почты за границей контура.
EMAIL_TAKEN: Final = "Человек с такой почтой в контуре уже есть"

#: Идентификатор строки уже занят (CR-01 ревью фазы 11). Первичный ключ
#: ``app.app_user.id`` ГЛОБАЛЕН, а идентификатор приходит от вызывающего, поэтому
#: конфликт ключа возможен и с чужой строкой — RLS ошибок целостности не
#: подавляет. Текст обязан быть ОДНИМ для «занято здесь» и «занято в другом
#: контуре»: ни слова о том, где. Отказ «занято где-то» остаётся наблюдаемым по
#: построению (ключ глобален), но идентификатор чужой строки угадать нельзя —
#: продукт их выводимыми не делает. Тот же текст отдают ``agent.account_create`` и
#: ``agent.policy_set`` — дом один.
ID_TAKEN: Final = "Этот идентификатор уже занят — повторите действие с новым"

EMAIL_INVALID: Final = "Почта должна быть вида имя@домен, без пробелов"
DISPLAY_NAME_EMPTY: Final = "Имя человека не может быть пустым"
PASSWORD_TOO_SHORT: Final = f"Пароль короче {PASSWORD_MIN_LENGTH} знаков"
PASSWORD_TOO_LONG: Final = f"Пароль длиннее {PASSWORD_MAX_LENGTH} знаков"

#: Коды ролей людей — из ДЕКЛАРАЦИИ, а не литералом: третий список кодов
#: разошёлся бы с ``Role`` на первой же правке.
_HUMAN_ROLE_CODES: Final[frozenset[str]] = frozenset(role.value for role in HUMAN_ROLES)

#: Те же коды в схеме OpenAPI — перечислением, отсортированным ради стабильного
#: документа (``frontend/src/lib/openapi.json`` сверяется с приложением побайтово).
_ROLE_ENUM: Final[list[JsonValue]] = [code for code in sorted(_HUMAN_ROLE_CODES)]

#: Отказ на команду без порта хеша. Дефект СБОРКИ поверхности, а не отказ
#: пользователю (форма ``import.apply``/``NO_READER``): команда без порта не
#: имеет права завести человека без пароля или с открытым паролем в колонке хеша.
NO_HASHER: Final = (
    "user.create вызван без порта хеша пароля: поверхность обязана "
    "передать PasswordHasher в CommandBus(passwords=...)"
)

#: Роль по коду В СВОЁМ тенанте: ``where`` по тенанту не пишется — его делает
#: RLS (``select`` на ``app.role`` прикладной роли выдан ревизией ``0002``).
_ROLE_SQL: Final[LiteralString] = "select id from app.role where code = %s"

_INSERT_SQL: Final[LiteralString] = (
    "insert into app.app_user (id, tenant_id, email, display_name, role_id, password_hash)"
    " values (%s, %s, %s, %s, %s, %s)"
)

#: Имя уникального индекса почты (``0001_foundation``). Конфликт читается по ИМЕНИ,
#: а не по тексту драйвера (``custom_field_create.py``, ``stage_create.py``).
_EMAIL_UQ: Final = "app_user_tenant_email_uq"

#: Имя первичного ключа (умолчание PostgreSQL для ``0001_foundation``).
_ID_PK: Final = "app_user_pkey"


@register
class CreateUser(Command):
    """Завести человека контура с ролью и паролем."""

    #: Отказ проверки не повторяет ВХОД в своём тексте: без этого
    #: ``str(ValidationError)`` слишком короткого пароля печатал бы сам пароль
    #: (``input_value='…'``) в любой трассировке и в выводе прохода онбординга.
    #: Настройка сливается с ``Command.model_config`` (``frozen``,
    #: ``extra="forbid"``), а не заменяет её.
    model_config = ConfigDict(hide_input_in_errors=True)

    #: Идентификатор приходит снаружи — довод ``stage.create``: без него субъект
    #: действия неизвестен до вставки, и повтор доставки создал бы второго.
    user_id: UUID
    email: str = Field(description="Почта для входа; приводится к нижнему регистру")
    display_name: str = Field(description="Имя человека, как его видят в контуре")
    role: str = Field(
        description="Код роли человека",
        json_schema_extra={"enum": _ROLE_ENUM},
    )
    #: ``repr=False`` — пароль не печатается ни в одном ``repr`` команды
    #: (трассировки, отладочные логи). В журнал его не пускает шина
    #: (``SENSITIVE_KEYS``), и это проверяет узел, читающий строку журнала.
    password: str = Field(description="Пароль для входа", repr=False)

    class Meta(CommandMeta):
        name = "user.create"
        surfaces = frozenset({"api"})
        capability = "user:create"
        # Право сводится к capability целиком: у заведения человека нет
        # ответственного и нет поддерева, в которое его надо пускать.
        authorize = None
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("user", "user_id")
        idempotency = "required"

    @field_validator("email")
    @classmethod
    def _email_is_an_address(cls, value: str) -> str:
        """Обрезать и привести к нижнему регистру — так её ищет ``app.resolve_login``."""
        normalized = value.strip().lower()
        local, at, domain = normalized.partition("@")
        if (
            not at
            or not local
            or not domain
            or "@" in domain
            or any(character.isspace() for character in normalized)
            or len(normalized) > EMAIL_MAX_LENGTH
        ):
            raise ValueError(EMAIL_INVALID)
        return normalized

    @field_validator("display_name")
    @classmethod
    def _display_name_is_not_empty(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError(DISPLAY_NAME_EMPTY)
        return trimmed

    @field_validator("role")
    @classmethod
    def _role_is_a_human_role(cls, value: str) -> str:
        """Только роли людей: ``agent`` — роль актора, а не должность (ACCESS-04)."""
        if value not in _HUMAN_ROLE_CODES:
            raise ValueError(ROLE_NOT_HUMAN)
        return value

    @field_validator("password")
    @classmethod
    def _password_fits_the_bounds(cls, value: str) -> str:
        # Текст отказа значения не повторяет: пароль не печатается и в отказе.
        if len(value) < PASSWORD_MIN_LENGTH:
            raise ValueError(PASSWORD_TOO_SHORT)
        if len(value) > PASSWORD_MAX_LENGTH:
            raise ValueError(PASSWORD_TOO_LONG)
        return value


@handles(CreateUser)
async def create_user(command: CreateUser, ctx: CommandContext) -> FeedFacts:
    """Найти роль по коду в своём тенанте, посчитать хеш, вставить человека."""
    if ctx.passwords is None:
        raise RuntimeError(NO_HASHER)

    cursor = await ctx.uow.execute(_ROLE_SQL, (command.role,))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(ROLE_NOT_FOUND)
    # Хеш — ПОСЛЕ поиска роли: отказ «роли нет» не платит за argon2id.
    password_hash = await ctx.passwords.hash(command.password)

    try:
        await ctx.uow.execute(
            _INSERT_SQL,
            (
                str(command.user_id),
                str(ctx.actor.tenant),
                command.email,
                command.display_name,
                str(row[0]),
                password_hash,
            ),
        )
    except Exception as conflict:
        constraint = constraint_name_of(conflict)
        if constraint == _EMAIL_UQ:
            raise CommandRejected(EMAIL_TAKEN) from conflict
        if constraint == _ID_PK:
            raise CommandRejected(ID_TAKEN) from conflict
        raise

    # Ни почты, ни имени в payload нет: строка ленты у команды не пишется, а
    # почта — персональные данные, которым в событии делать нечего.
    return FeedFacts(
        title="Заведён человек контура",
        payload={"user_id": str(command.user_id), "role": command.role},
    )
