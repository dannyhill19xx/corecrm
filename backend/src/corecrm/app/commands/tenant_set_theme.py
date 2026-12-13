"""``tenant.set_theme`` — тема контура: акцент четырьмя значениями и логотип (PLAT-02, PLAT-03).

Решения владельца B1 и B2; UI-SPEC фазы 12 § «Данные, которые UI обязан получить»,
P12-15, P12-23, § «Деструктивные действия»; план ``12-09``.

**Правила — те же, что у прохода ``tenant configure``, и строки отказа те же.**
Валидаторы ниже только зовут :func:`~corecrm.app.theme.rules.accent_or_raise` и
:func:`~corecrm.app.theme.rules.logo_or_raise` (план ``12-08``): второй формулировки
отказа нет ни у CLI, ни у записи в обход него. Отказ правила — ошибка проверки тела
ДО шины, поэтому он не оставляет ни строки конфигурации, ни байтов, ни строки
``app.action_log``.

Пять решений ``Meta`` — каждое абзацем, а не «как у всех».

**``surfaces`` — только ``api``. Агент тему не ставит.** Тема — бренд заказчика на
каждом экране контура; сменить её по письму клиента значило бы дать модели перекрасить
продукт. Права ``tenant:theme`` у роли агента нет (``app/defaults.py``), и поверхность —
вторая половина того же рубежа.

**``capability = "tenant:theme"``, ``authorize = None``.** Право сводится к capability
целиком: у темы нет ответственного и нет дерева подчинения — проверять хуку нечего.
Право выдано администратору ревизией ``0045`` и ``DEFAULT_ROLES`` одним коммитом
(план ``12-07``).

**``reversibility = IRREVERSIBLE`` — решение принято ДО кода, и вот разбор по двум
таблицам.** ``app.tenant_config`` — одна строка контура под ``zz_audit``: её образы до и
после в журнале аудита есть, но первое действие — ВСТАВКА строки, и обратное к ней —
``DELETE``, а ``delete`` на конфигурации прикладной роли не выдан (``0045``: снять
объявление = ``null`` правкой). ``app.tenant_logo`` — байты по адресу содержимого, без
аудита; строки неизменны и не удаляются (``select, insert``): обратного диффа к вставке
байтов нет вовсе, и он не нужен — прежний образ конфигурации находит старые байты по
``logo_sha256``. Generic-откат по двум таблицам, одна из которых не под аудитом, — это
``REVERSIBLE`` без проверенного обратного диффа, то есть кнопка, падающая в рантайме
(``10-PATTERNS § 2.3``). ``COMPENSATABLE`` тоже неверно: компенсации нет. Возврат темы —
повторный прогон прежнего файла (UI-SPEC § «Деструктивные действия»). Агенту команда
недостижима (поверхности ``agent`` нет), поэтому ``unrecoverable_commands()`` её не
видит, а узел вектора «необратимое» (``tests/eval``) называет её поимённо.

**``subject = Subject("tenant", "contour_id")``, ``idempotency = "required"``.**
Субъект действия — контур, чья тема меняется. Ключ обязателен: обрыв сети на записи
логотипа — норма, и повтор доставки обязан ответить исходом первой.

**Поле называется ``contour_id``, а не ``tenant_id``, и это НЕ обход TENANT-04** —
довод ``tenant_create.py`` дословно: реестр отвергает поле ``tenant_id`` на любом
уровне (``FORBIDDEN_FIELD_NAMES``), аргумент тенанта не ВЫБИРАЕТ, а называет субъект,
и субъект обязан совпасть с тенантом сессии: иное значение отвергается
:data:`FOREIGN_CONTOUR` ДО записи, а ``with check`` политик ``0045`` остаётся вторым
рубежом.

**Раздел темы декларативен ЦЕЛИКОМ.** Команда несёт тему, которой контур ДОЛЖЕН
стать: что не названо, снимается — акцент без логотипа снимает логотип, и наоборот.
Явное снятие — ``reset = true`` (P12-23): отсутствие раздела в файле тему не снимает
(это решает проход файла, ``12-15``), но команда без единого значения — не «ничего не
делать», а отказ :data:`NOTHING_NAMED`; ``reset`` вместе с акцентом или логотипом —
отказ :data:`RESET_WITH_THEME`.

**Байты логотипа в бессрочный журнал не попадают** — тем же механизмом, что пароль
``user.create``: ключ ``logo`` стоит в ``SENSITIVE_KEYS`` шины, и ``action_log.params``
несёт «скрыто». Вместо байтов журнал хранит АДРЕС — вычисляемое поле
:attr:`SetTenantTheme.logo_sha256`, — то есть по строке журнала можно найти, какой
логотип поставлен, не храня его второй раз. ``hide_input_in_errors`` — по той же
причине: отказ проверки не повторяет вызывающему присланный base64 (довод
``CreateUser``).

**Предел ЧТЕНИЯ логотипа — у команды** (``D-12-14``). Правило взвешивает байты, которые
ему дали; base64 длиннее записи :data:`~corecrm.app.theme.rules.LOGO_MAX_BYTES` + 1 байт
команда не раскрывает: вес считается по числу знаков алфавита записи, тип — по началу
длиной :data:`~corecrm.app.theme.rules.LOGO_HEAD_BYTES`, и правило отвечает строкой
типа или веса — той же, что у файла, прочитанного целиком.

**Строки ленты у команды нет, и это следствие, а не пропуск** (довод
``tenant_create.py``): шина пишет ``history_event`` только при ``subject.kind ==
"client"``. След полный: строка ``app.action_log`` и образ ``audit.change_log`` строки
конфигурации с её номером.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Annotated, Final, LiteralString, Self
from uuid import UUID

from pydantic import (
    Base64Bytes,
    BaseModel,
    ConfigDict,
    Field,
    WithJsonSchema,
    computed_field,
    field_validator,
    model_validator,
)

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.theme.rules import (
    LOGO_HEAD_BYTES,
    LOGO_MAX_BYTES,
    THEME_KEY,
    LogoFacts,
    accent_or_raise,
    logo_or_raise,
)

__all__ = [
    "FOREIGN_CONTOUR",
    "LOGO_SHOWN_NAME",
    "NOTHING_NAMED",
    "RESET_WITH_THEME",
    "AccentPairSpec",
    "LogoBytes",
    "SetTenantTheme",
    "TenantAccentSpec",
    "set_tenant_theme",
]

#: Имя, которым строки отказа логотипа называют файл. У команды имени файла нет —
#: байты приходят полем, — и строка называет логотип именем этого поля; всё остальное
#: в строке — дословно строка правила.
LOGO_SHOWN_NAME: Final = "logo"

#: Чужой контур. Объявленный отказ ДО записи, а не молчаливый отказ RLS: с ``with
#: check`` Postgres отвергнет вставку, но сообщение будет про политику, а не про то,
#: что человек попросил чужой контур.
FOREIGN_CONTOUR: Final = (
    "Тему можно поставить только своему контуру: идентификатор не совпадает с контуром сессии"
)

#: Явное снятие вместе с новой темой — два противоречащих утверждения в одной команде.
RESET_WITH_THEME: Final = (
    f"{THEME_KEY}: снятие темы (reset) не сочетается с акцентом или логотипом — "
    "снимите тему отдельно либо задайте новую без reset"
)

#: Ни акцента, ни логотипа, ни снятия. Не «ничего не делать»: раздел декларативен, и
#: пустой означал бы снятие, которого никто не называл (P12-23).
NOTHING_NAMED: Final = (
    f"{THEME_KEY}: тема не названа — задайте акцент, логотип или явное снятие (reset); "
    "пустая команда тему не снимает"
)

#: Длина base64 файла ровно в предел ЧТЕНИЯ — ``LOGO_MAX_BYTES + 1`` байт. Запись не
#: длиннее раскрывается целиком: это не больше предела чтения плюс остаток группы.
_ENCODED_READ_LIMIT: Final = 4 * -(-(LOGO_MAX_BYTES + 1) // 3)

#: Знаки алфавита base64 и их отсутствие: всё прочее ``b64decode`` отбрасывает.
_ALPHABET: Final = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_NOT_ALPHABET: Final = re.compile(rb"[^A-Za-z0-9+/]")

#: Знаков алфавита на начало длиной ``LOGO_HEAD_BYTES`` — с запасом до целой группы.
_HEAD_SYMBOLS: Final = 4 * -(-LOGO_HEAD_BYTES // 3)

_LOGO_SQL: Final[LiteralString] = (
    "insert into app.tenant_logo (tenant_id, sha256, mime, width, height, bytes)"
    " values (%s, %s, %s, %s, %s, %s)"
    " on conflict (tenant_id, sha256) do nothing"
)

#: Upsert строки контура: ВСЕ колонки темы явно — раздел декларативен, а
#: ``regulated_41fz``, ``layer_tools`` и ``identity_canonicalize`` не трогаются (их
#: пишут свои команды, ``12-10`` и ``12-14``). ``updated_at`` ставит команда (форма
#: ``0031``); ``tenant_id`` не правится (колоночный грант ``0045``).
_CONFIG_SQL: Final[LiteralString] = (
    "insert into app.tenant_config (tenant_id, accent_light, accent_foreground_light,"
    " accent_dark, accent_foreground_dark, logo_sha256, logo_mime, logo_width, logo_height)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " on conflict (tenant_id) do update set"
    " accent_light = excluded.accent_light,"
    " accent_foreground_light = excluded.accent_foreground_light,"
    " accent_dark = excluded.accent_dark,"
    " accent_foreground_dark = excluded.accent_foreground_dark,"
    " logo_sha256 = excluded.logo_sha256,"
    " logo_mime = excluded.logo_mime,"
    " logo_width = excluded.logo_width,"
    " logo_height = excluded.logo_height,"
    " updated_at = now()"
)


#: Байты логотипа в base64 — ``Base64Bytes`` с ОБЪЯВЛЕННОЙ схемой. Без неё FastAPI
#: (``_compat.v2.GenerateJsonSchema.bytes_schema``) дописывает телу запроса
#: ``contentMediaType: application/octet-stream``, а ``model_json_schema()`` — нет, и
#: HTTP-контракт команды расходится с её собственной схемой (гейт
#: ``test_command_schemas_match_tool_schemas`` допускает расхождение только в
#: ``default``). Схема — та, что даёт pydantic: строка формата ``base64``.
LogoBytes = Annotated[Base64Bytes, WithJsonSchema({"type": "string", "format": "base64"})]


class AccentPairSpec(BaseModel):
    """Акцент одной темы: цвет и текст на нём. ``#rrggbb``; прописные хранятся строчными."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    accent: str = Field(description="Цвет акцента, #rrggbb")
    accent_foreground: str = Field(description="Текст на акценте — оттенок серого, #rrggbb")


class TenantAccentSpec(BaseModel):
    """Акцент контура — четыре значения сразу: светлая и тёмная темы (P12-05)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    light: AccentPairSpec
    dark: AccentPairSpec


def _encoded_logo_over_the_read_limit(value: object) -> tuple[bytes, int] | None:
    """Начало и истинный вес логотипа, если его запись длиннее предела чтения; иначе ``None``.

    Вес — по числу знаков алфавита (переносы строк и ``=`` не в счёт), начало —
    первые знаки алфавита, раскрытые до :data:`LOGO_HEAD_BYTES`. Запись, которую
    ``b64decode`` и так не примет (не ASCII), отдаётся типу поля как есть.
    """
    if isinstance(value, str):
        if not value.isascii():
            return None
        encoded = value.encode("ascii")
    elif isinstance(value, bytes):
        encoded = value
    else:
        return None
    if len(encoded) <= _ENCODED_READ_LIMIT:
        return None
    symbols = len(encoded) - len(encoded.translate(None, delete=_ALPHABET))
    size = symbols * 3 // 4
    if size <= LOGO_MAX_BYTES:
        # Переносы строк удлинили запись, файл — в пределе: раскрывается целиком.
        return None
    head_symbols = _NOT_ALPHABET.sub(b"", encoded[: 2 * _HEAD_SYMBOLS])[:_HEAD_SYMBOLS]
    try:
        head = base64.b64decode(head_symbols[: len(head_symbols) // 4 * 4])
    except binascii.Error:
        head = b""
    return head[:LOGO_HEAD_BYTES], size


@register
class SetTenantTheme(Command):
    """Поставить тему контура — акцент светлой и тёмной темы и логотип PNG или WebP — \
либо явно снять её. Что не названо, снимается."""

    model_config = ConfigDict(hide_input_in_errors=True)

    #: Контур, чья тема меняется. Обязан совпадать с тенантом сессии — почему поле так
    #: называется, сказано в докстроке модуля.
    contour_id: UUID
    accent: TenantAccentSpec | None = Field(
        default=None, description="Акцент светлой и тёмной темы; null — акцент скелета"
    )
    #: ``repr=False`` — байты не печатаются ни в одном ``repr`` команды; в журнал их не
    #: пускает шина (ключ ``logo`` в ``SENSITIVE_KEYS``).
    logo: LogoBytes | None = Field(
        default=None,
        description="PNG или WebP в base64, до 256 КБ; null — вордмарк скелета",
        repr=False,
    )
    reset: bool = Field(default=False, description="Явно снять тему: вернуть оформление скелета")

    class Meta(CommandMeta):
        name = "tenant.set_theme"
        surfaces = frozenset({"api"})
        capability = "tenant:theme"
        authorize = None
        reversibility = Reversibility.IRREVERSIBLE
        subject = Subject("tenant", "contour_id")
        idempotency = "required"

    @field_validator("accent")
    @classmethod
    def _accent_passes_the_rules(cls, value: TenantAccentSpec | None) -> TenantAccentSpec | None:
        """Только вызов правила; хранимая форма (строчные) — то, что правило вернуло."""
        if value is None:
            return None
        stored = accent_or_raise(value.model_dump())
        if stored is None:  # pragma: no cover - четыре значения обязательны схемой
            return None
        return TenantAccentSpec(
            light=AccentPairSpec(
                accent=stored.accent_light, accent_foreground=stored.accent_foreground_light
            ),
            dark=AccentPairSpec(
                accent=stored.accent_dark, accent_foreground=stored.accent_foreground_dark
            ),
        )

    @field_validator("logo", mode="before")
    @classmethod
    def _logo_read_is_capped(cls, value: object) -> object:
        """Предел чтения (``D-12-14``): запись больше предела не раскрывается целиком."""
        over = _encoded_logo_over_the_read_limit(value)
        if over is not None:
            head, size = over
            logo_or_raise(head, LOGO_SHOWN_NAME, size=size)
        return value

    @field_validator("logo")
    @classmethod
    def _logo_passes_the_rules(cls, value: bytes | None) -> bytes | None:
        if value is not None:
            logo_or_raise(value, LOGO_SHOWN_NAME)
        return value

    @model_validator(mode="after")
    def _section_says_one_thing(self) -> Self:
        named = self.accent is not None or self.logo is not None
        if self.reset and named:
            raise ValueError(RESET_WITH_THEME)
        if not self.reset and not named:
            raise ValueError(NOTHING_NAMED)
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def logo_sha256(self) -> str | None:
        """Адрес логотипа — то, что хранит журнал вместо байтов (``action_log.params``)."""
        return None if self.logo is None else hashlib.sha256(self.logo).hexdigest()


@handles(SetTenantTheme)
async def set_tenant_theme(command: SetTenantTheme, ctx: CommandContext) -> FeedFacts:
    """Отказ на чужой контур, затем байты, затем строка конфигурации — в одной транзакции."""
    # (1) Чужой контур — объявленным кодом и ДО записи; `with check` политик — второй рубеж.
    if command.contour_id != ctx.actor.tenant:
        raise CommandRejected(FOREIGN_CONTOUR)

    # (2) Байты РАНЬШЕ строки конфигурации: внешний ключ `(tenant_id, logo_sha256)`
    # (`0045`) делает строку, называющую логотип без байтов, невыразимой. Повтор того же
    # файла второй строки не кладёт — адрес по содержимому.
    facts: LogoFacts | None = None
    if command.logo is not None:
        # Правило чистое: валидатор его уже прошёл, второй вызов отдаёт факты, а не отказ.
        facts = logo_or_raise(command.logo, LOGO_SHOWN_NAME)
        await ctx.uow.execute(
            _LOGO_SQL,
            (
                str(ctx.actor.tenant),
                facts.sha256,
                facts.mime,
                facts.width,
                facts.height,
                command.logo,
            ),
        )

    # (3) Строка контура — вся тема разом: что не названо, снимается.
    accent = command.accent
    await ctx.uow.execute(
        _CONFIG_SQL,
        (
            str(ctx.actor.tenant),
            None if accent is None else accent.light.accent,
            None if accent is None else accent.light.accent_foreground,
            None if accent is None else accent.dark.accent,
            None if accent is None else accent.dark.accent_foreground,
            None if facts is None else facts.sha256,
            None if facts is None else facts.mime,
            None if facts is None else facts.width,
            None if facts is None else facts.height,
        ),
    )

    # Ни цветов, ни байтов в payload нет: строка ленты у команды не пишется, а адрес
    # логотипа уже лежит в `params`.
    return FeedFacts(
        title="Тема контура снята" if command.reset else "Поставлена тема контура",
        payload={
            "contour_id": str(command.contour_id),
            "accent": accent is not None,
            "logo_sha256": None if facts is None else facts.sha256,
        },
    )
