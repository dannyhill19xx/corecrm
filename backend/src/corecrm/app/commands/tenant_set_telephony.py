"""``tenant.set_telephony`` — телефония контура: уведомление, срок хранения, АТС, копия записи.

Решения владельца фазы 12.1 (``12.1-CONTEXT.md``): «Настройки АТС (``D-09-28``)» — адрес, порт,
приложение и пользователь АТС лежат в строке тенанта, пароль — ссылкой на файл секрета, всё
применяется тем же ``tenant configure --from <файл>``; «Копия записи на АТС» — настройка тенанта,
по умолчанию копия удаляется после проверенного присоединения. План ``12.1-12``, критерий 6.
Писатель конфигурации телефонии у контура один — эта команда; проход ``corecrm tenant configure``
(часть «Телефония») зовёт её же. Читатель АТС — процесс ``ari`` через дверь
``app.telephony_list()`` (ревизия ``0048``).

Пять решений ``Meta`` — каждое абзацем, а не «как у всех».

**``surfaces`` — только ``api``. Агент телефонию не настраивает.** Команда решает, на какой адрес
процесс приёма понесёт пароль АТС и сколько хранятся записи разговоров (152-ФЗ). Модель, правящая
то и другое, — канал утечки и способ снять закон одной строкой. Права ``tenant:telephony`` у роли
агента нет (``app/defaults.py``), и поверхность — вторая половина того же рубежа.

**``capability = "tenant:telephony"``, ``authorize = None``.** Право сводится к capability
целиком: у настройки телефонии нет ответственного и дерева подчинения. Выдано администратору
ревизией ``0048`` и ``DEFAULT_ROLES`` одним коммитом.

**``reversibility = IRREVERSIBLE`` — решение принято ДО кода.** ``app.telephony_config`` вне
``AUDITED_TABLES`` (``NOT_AUDITED`` с доводом: отметку ``last_success_at`` приёмник бьёт на каждом
событии, и образ каждой удвоил бы журнал на каждом звонке), поэтому образов до и после у строки
нет; первое действие — ВСТАВКА строки, а ``delete`` прикладной роли не выдан (``0031``).
Generic-откат по таблице без аудита — ``REVERSIBLE`` без проверенного обратного диффа, то есть
кнопка, падающая в рантайме (``10-PATTERNS § 2.3``); компенсации нет. Возврат — повторный прогон
прежнего файла. Агенту команда недостижима, и узел вектора «необратимое» (``tests/eval``) называет
её поимённо.

**``subject = Subject("tenant", "contour_id")``, ``idempotency = "required"``.** Субъект —
контур, чья телефония меняется; повтор доставки отвечает исходом первой.

**Поле называется ``contour_id``, а не ``tenant_id``, и это НЕ обход TENANT-04** — довод
``tenant_create.py`` дословно: аргумент тенанта не ВЫБИРАЕТ, а называет субъект, и субъект обязан
совпасть с тенантом сессии — иное значение отвергается :data:`FOREIGN_CONTOUR` ДО записи, а
``with check`` политики ``0031`` — второй рубеж.

**Команда декларативна ЦЕЛИКОМ** (форма ``tenant.set_layer``). Она несёт телефонию, которой контур
ДОЛЖЕН стать: ``pbx = null`` — АТС у контура нет (пять колонок пусты, процесс ``ari`` контур не
обслуживает); ``keep_copy_on_pbx`` без значения — ``false``, умолчание владельца.

**Пароль приезжает ПУТЁМ — и путь не выбирается, а сверяется** (T-12.1-12-01). Команда открыта
администратору контура по HTTP, а процесс ``ari`` читает файл по пути из строки и шлёт его
содержимое на адрес из той же строки. Путь к файлу соседа рядом со своим адресом выдал бы
администратору контура пароль АТС соседа. Поэтому файл пароля контура — ровно
:func:`pbx_password_path` его слага: форму держат валидатор поля и CHECK ``0048``, имя — проверка
команды по строке реестра своего контура. Значения пароля в команде нет по построению, и в
``app.action_log.params`` уходит только путь.

**Строки ленты у команды нет, и это следствие, а не пропуск** (довод ``tenant_create.py``):
шина пишет ``history_event`` только при ``subject.kind == "client"``. След — строка
``app.action_log`` с конфигурацией в ``params``.
"""

from __future__ import annotations

from typing import Final, LiteralString
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.commands.tenant_create import validate_slug

__all__ = [
    "BLANK_VALUE",
    "CONTOUR_DELETED",
    "FOREIGN_CONTOUR",
    "PASSWORD_FILE_FORM",
    "PBX_SECRETS_DIR",
    "SetTenantTelephony",
    "TelephonyPbxSpec",
    "is_pbx_password_path",
    "password_file_not_own",
    "pbx_password_path",
    "set_tenant_telephony",
]

#: Каталог файлов паролей АТС в контейнере ``ari``: bind-монтаж ``.secrets/ari`` только на
#: чтение (``compose.yaml``). Тот же путь держит CHECK ревизии ``0048``.
PBX_SECRETS_DIR: Final = "/run/secrets/ari"

#: Чужой контур. Объявленный отказ ДО записи, а не молчаливый отказ RLS.
FOREIGN_CONTOUR: Final = (
    "Телефонию можно настроить только своему контуру: идентификатор не совпадает с контуром сессии"
)

#: Путь не той формы — валидатор поля (до шины).
PASSWORD_FILE_FORM: Final = (
    f"путь к файлу пароля АТС — {PBX_SECRETS_DIR}/<машинное имя контура>: одно имя в каталоге "
    "паролей АТС, без вложенных каталогов"
)

#: Пустое значение или пробел внутри адреса, приложения, пользователя.
BLANK_VALUE: Final = (
    "значение пусто или содержит пробел — адрес, приложение и пользователь АТС пишутся одним словом"
)

#: Файл пароля чужого контура — проверка команды по строке реестра своего контура.
_PASSWORD_FILE_NOT_OWN: Final = (
    "Файл пароля АТС этого контура — {expected}: пароль каждого контура лежит в своём файле, "
    "названном машинным именем контура, и путь к файлу другого контура отдал бы его пароль "
    "чужой АТС"
)

#: Удалённый контур (надгробие ``0047``): АТС ему не настраивается — процесс ``ari`` его и не
#: обслуживает (дверь отфильтровывает надгробие).
CONTOUR_DELETED: Final = "Контур удалён — АТС ему не настраивается"

#: Слаг своего контура. Предиката по тенанту нет — его делает RLS реестра (``0001``); предикат
#: надгробия — есть: удалённый контур слага для пути пароля не отдаёт.
_SLUG_SQL: Final[LiteralString] = "select slug from app.tenant where deleted_at is null"

#: Телефония контура — вся разом. ``last_success_at`` не упомянут: его пишет приёмник.
#: ``updated_at`` ставит команда (форма ``0031``).
_CONFIG_SQL: Final[LiteralString] = (
    "insert into app.telephony_config (tenant_id, notice_text, retention_days, pbx_host,"
    " pbx_port, pbx_app, pbx_username, pbx_password_file, keep_copy_on_pbx)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " on conflict (tenant_id) do update set"
    " notice_text = excluded.notice_text,"
    " retention_days = excluded.retention_days,"
    " pbx_host = excluded.pbx_host,"
    " pbx_port = excluded.pbx_port,"
    " pbx_app = excluded.pbx_app,"
    " pbx_username = excluded.pbx_username,"
    " pbx_password_file = excluded.pbx_password_file,"
    " keep_copy_on_pbx = excluded.keep_copy_on_pbx,"
    " updated_at = now()"
)


def pbx_password_path(slug: str) -> str:
    """Путь к файлу пароля АТС контура со слагом ``slug`` — единственный законный для него."""
    return f"{PBX_SECRETS_DIR}/{slug}"


def is_pbx_password_path(value: str) -> bool:
    """Одно имя формы слага прямо в :data:`PBX_SECRETS_DIR` — ни ``..``, ни вложенного каталога."""
    directory, _, name = value.rpartition("/")
    if directory != PBX_SECRETS_DIR:
        return False
    try:
        return validate_slug(name) == name
    except ValueError:
        return False


def password_file_not_own(slug: str) -> str:
    """Отказ «файл пароля не этого контура», называющий законный путь."""
    return _PASSWORD_FILE_NOT_OWN.format(expected=pbx_password_path(slug))


def _one_word(value: str) -> str:
    """Значение без краевых пробелов, непустое и без пробела или управляющего знака внутри."""
    stripped = value.strip()
    if not stripped or any(char.isspace() or not char.isprintable() for char in stripped):
        raise ValueError(BLANK_VALUE)
    return stripped


class TelephonyPbxSpec(BaseModel):
    """АТС контура: адрес сокета событий ARI, учётка и ПУТЬ к файлу пароля — пять полей вместе."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: StrictStr = Field(
        max_length=253, description="Адрес Asterisk ARI в сети установки, без схемы и порта"
    )
    port: StrictInt = Field(
        ge=1, le=65535, description="Порт HTTP-интерфейса Asterisk (умолчание http.conf — 8088)"
    )
    app: StrictStr = Field(
        max_length=200, description="Имя Stasis-приложения из extensions.conf: Stasis(<имя>)"
    )
    username: StrictStr = Field(max_length=200, description="Пользователь ARI из ari.conf")
    password_file: StrictStr = Field(
        description=(
            f"Путь к файлу пароля ARI в контейнере ari: {PBX_SECRETS_DIR}/<машинное имя "
            "контура>. Пароль значением не передаётся"
        )
    )

    @field_validator("host", "app", "username")
    @classmethod
    def _filled(cls, value: str) -> str:
        return _one_word(value)

    @field_validator("password_file")
    @classmethod
    def _under_the_directory(cls, value: str) -> str:
        if not is_pbx_password_path(value):
            raise ValueError(PASSWORD_FILE_FORM)
        return value


@register
class SetTenantTelephony(Command):
    """Настроить телефонию контура: текст уведомления о записи, срок хранения записей, АТС \
и политику копии записи на АТС. Что не названо, снимается."""

    #: Контур, чья телефония меняется. Обязан совпадать с тенантом сессии.
    contour_id: UUID
    notice_text: StrictStr = Field(
        description="Текст, который АТС проговаривает звонящему до начала записи (152-ФЗ)"
    )
    retention_days: StrictInt = Field(gt=0, description="Срок хранения записей звонков, дней")
    pbx: TelephonyPbxSpec | None = Field(
        default=None,
        description="АТС контура; null — АТС не настроена, процесс приёма контур не обслуживает",
    )
    keep_copy_on_pbx: StrictBool = Field(
        default=False,
        description=(
            "true — копия записи остаётся на АТС; false — удаляется после проверенного "
            "присоединения к звонку"
        ),
    )

    class Meta(CommandMeta):
        name = "tenant.set_telephony"
        surfaces = frozenset({"api"})
        capability = "tenant:telephony"
        authorize = None
        reversibility = Reversibility.IRREVERSIBLE
        subject = Subject("tenant", "contour_id")
        idempotency = "required"

    @field_validator("notice_text")
    @classmethod
    def _notice_said(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("текст уведомления о записи пуст — АТС нечего проговорить звонящему")
        return stripped


@handles(SetTenantTelephony)
async def set_tenant_telephony(command: SetTenantTelephony, ctx: CommandContext) -> FeedFacts:
    """Отказ на чужой контур, сверка файла пароля со слагом контура, затем строка — целиком."""
    # (1) Чужой контур — объявленным кодом и ДО записи; `with check` политики — второй рубеж.
    if command.contour_id != ctx.actor.tenant:
        raise CommandRejected(FOREIGN_CONTOUR)

    # (2) Файл пароля — только свой (T-12.1-12-01). Слаг читается строкой реестра своего
    # контура под RLS, а не приезжает аргументом: аргумент выбирал бы его.
    pbx = command.pbx
    if pbx is not None:
        cursor = await ctx.uow.execute(_SLUG_SQL)
        row = await cursor.fetchone()
        if row is None:
            raise CommandRejected(CONTOUR_DELETED)
        slug = str(row[0])
        if pbx.password_file != pbx_password_path(slug):
            raise CommandRejected(password_file_not_own(slug))

    # (3) Строка телефонии — вся разом: что не названо, снято.
    await ctx.uow.execute(
        _CONFIG_SQL,
        (
            str(ctx.actor.tenant),
            command.notice_text,
            command.retention_days,
            None if pbx is None else pbx.host,
            None if pbx is None else pbx.port,
            None if pbx is None else pbx.app,
            None if pbx is None else pbx.username,
            None if pbx is None else pbx.password_file,
            command.keep_copy_on_pbx,
        ),
    )

    return FeedFacts(
        title="Телефония контура: уведомление о записи, срок хранения и АТС",
        payload={
            "contour_id": str(command.contour_id),
            "retention_days": command.retention_days,
            "pbx": None if pbx is None else pbx.model_dump(mode="json"),
            "keep_copy_on_pbx": command.keep_copy_on_pbx,
        },
    )
