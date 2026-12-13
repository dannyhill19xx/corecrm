"""``tenant.set_legal_class`` — класс организации по 41-ФЗ (критерий 19, решение B5).

Решения владельца B5 («поле ``regulated_41fz`` обязательно и без умолчания; ``true``
ставит ``forbidden_by_law`` Telegram и WhatsApp; класс заказчика кодом не угадывается»)
и «41-ФЗ — один источник правды» (``12-CONTEXT.md`` § «Решено владельцем после
исследования»); UI-SPEC фазы 12 § «Достройка B», P12-17, P12-22; план ``12-10``.

**Класс адресует ОРГАНИЗАЦИЮ, а не данные.** ФЗ от 01.04.2025 № 41-ФЗ (в силе с
01.06.2025) запрещает госорганам, финансовым организациям и субъектам НПС переписку с
физическими лицами в мессенджерах из перечня, и оба мессенджера продукта в нём. По данным
в базе класс не определить, широкое умолчание выключило бы каналы у всех, узкое — оставило
бы нарушение незамеченным. Поэтому ответ приходит ОБЪЯВЛЕНИЕМ заказчика (``corecrm tenant
configure``, план ``12-15``), и эта команда — его единственный писатель.

Пять решений ``Meta`` — каждое абзацем, а не «как у всех».

**``surfaces`` — только ``api``. Агент класс не объявляет.** Класс — юридическое
объявление контура; угадывать его нельзя коду (``D44``), тем более модели. Права
``tenant:legal_class`` у роли агента нет (``app/defaults.py``), и поверхность — вторая
половина того же рубежа.

**``capability = "tenant:legal_class"``, ``authorize = None``.** Право сводится к
capability целиком: у объявления класса нет ответственного и нет дерева подчинения —
проверять хуку нечего. Право выдано администратору ревизией ``0045`` и ``DEFAULT_ROLES``
одним коммитом (план ``12-07``); отдельное от темы, потому что ошибка класса — запрет
каналов по праву, а не цвет кнопки.

**``reversibility = IRREVERSIBLE`` — решение принято ДО кода, и вот разбор по двум
таблицам.** ``app.tenant_config`` — строка контура под ``zz_audit``: образы до и после
есть, но первое действие — ВСТАВКА строки, обратное к ней — ``DELETE``, а ``delete`` на
конфигурации прикладной роли не выдан (``0045``). ``app.messenger_channel`` образов не
имеет вовсе (``NOT_AUDITED``: ``last_seen_at`` бьётся каждым оборотом цикла канала), и
строки, РОЖДЁННЫЕ ``true`` на свежем контуре, обратного диффа не имеют: удалить строку
канала прикладная роль не может, а «вернуть как было» по таблице без образов — значит
угадать, была ли строка. Generic-откат по таблице без аудита — это ``REVERSIBLE`` без
проверенного обратного диффа, то есть кнопка, падающая в рантайме (``10-PATTERNS §
2.3``). ``COMPENSATABLE`` тоже неверно: компенсации нет. Возврат — повторный прогон
прежнего файла (UI-SPEC § «Деструктивные действия»). Агенту команда недостижима
(поверхности ``agent`` нет), поэтому ``unrecoverable_commands()`` её не видит, а узел
вектора «необратимое» (``tests/eval``) называет её поимённо.

**``subject = Subject("tenant", "contour_id")``, ``idempotency = "required"``.** Субъект
действия — контур, чей класс объявляется. Ключ обязателен: повтор доставки обязан
ответить исходом первой.

**Поле называется ``contour_id``, а не ``tenant_id``, и это НЕ обход TENANT-04** —
довод ``tenant_create.py`` дословно: реестр отвергает поле ``tenant_id`` на любом уровне
(``FORBIDDEN_FIELD_NAMES``), аргумент тенанта не ВЫБИРАЕТ, а называет субъект, и субъект
обязан совпасть с тенантом сессии: иное значение отвергается :data:`FOREIGN_CONTOUR` ДО
записи, а ``with check`` политик ``0026``/``0045`` остаётся вторым рубежом.

**``regulated_41fz`` — ``StrictBool``, обязательное, без умолчания** (B5, P12-22).
Непустая строка ``"false"`` истинна везде, где её однажды проверят на истинность, а
``1``/``0`` — догадка о намерении. Отказ проверки — до шины: ни строки канала, ни строки
конфигурации, ни строки журнала.

**Две ветки — и обе несущие.**

* ``true`` — upsert ОБОИХ мессенджеров: строка, которой нет, создаётся (P12-17). На свежем
  контуре строк канала нет; запись, ставящая флаг только существующим, оставила бы
  Экран 26 со словами «не подключён · Обратитесь к администратору» — пригласила бы
  регулируемую организацию подключить запрещённый ей канал. Причина ``forbidden_by_law``
  старше ``not_configured`` (``STUB_PRIORITY``), поэтому достаточно, чтобы флаг
  существовал. Свежая строка получает ``enabled = false`` УМОЛЧАНИЕМ КОЛОНКИ, и
  ``channel_declarations`` читает её как «не объявлен, запрещён правом».
* ``false`` — снимает флаг только у СУЩЕСТВУЮЩИХ строк: отсутствие строки и так значит
  «правом не запрещено», а строка, рождённая ``false``, была бы декларацией канала,
  которой никто не делал.

**Команда пишет ТОЛЬКО ``forbidden_by_law``** (T-12-10-04). ``enabled`` и ``token_file``
прикладной роли не выданы ни на вставку, ни на правку (``0045``, S5): роль, умеющая
вставить строку с ``enabled = true`` или со своим путём к секрету, умела бы включить себе
канал. Довод ``cli._CHANNEL_UPSERT_SQL`` переезжает сюда дословно: умолчание ``false`` в
``excluded`` снимало бы запрет по праву при любой правке конфига — то есть включало бы
канал вопреки акту, и молча (``D34``). Поэтому значение флага называется ВСЕГДА явно.

**Звонок команда не трогает.** 41-ФЗ адресует мессенджеры из перечня
(:data:`LAW_CHANNELS`), а у звонка своя правовая оговорка (фаза 9) — строка
``app.telephony_config`` вне этой команды.

**Строки ленты у команды нет, и это следствие, а не пропуск** (довод
``tenant_create.py``): шина пишет ``history_event`` только при ``subject.kind ==
"client"``. След полный (T-12-10-02): строка ``app.action_log`` с классом в ``params`` и
образ ``audit.change_log`` строки конфигурации с её номером.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, StrictBool

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.messenger.channels import channel_of

__all__ = [
    "FOREIGN_CONTOUR",
    "LAW_CHANNELS",
    "LEGAL_CLASS_NAMES",
    "SetLegalClass",
    "set_legal_class",
]

#: Мессенджеры из перечня 41-ФЗ — ключи РЕЕСТРА каналов, проверенные при импорте
#: (``channel_of`` отказывает громко на незнакомом ключе). Один дом: его читают
#: команда и отказ ручного ``corecrm channel set``.
LAW_CHANNELS: Final[tuple[str, ...]] = tuple(
    channel_of(key).key for key in ("telegram", "whatsapp")
)

#: Имя класса словами — для строк оператора (отказ ``channel set``, вывод ``tenant
#: configure``). Один дом у обоих: UI-SPEC § Copywriting «Класс по 41-ФЗ — …».
LEGAL_CLASS_NAMES: Final[Mapping[bool, str]] = MappingProxyType(
    {True: "регулируемая организация", False: "нерегулируемая организация"}
)

#: Чужой контур. Объявленный отказ ДО записи, а не молчаливый отказ RLS: с ``with
#: check`` Postgres отвергнет вставку, но сообщение будет про политику, а не про то,
#: что человек попросил чужой контур.
FOREIGN_CONTOUR: Final = (
    "Класс по 41-ФЗ можно объявить только своему контуру: идентификатор не совпадает "
    "с контуром сессии"
)

#: ``true``: строка канала, которой нет, создаётся — ``enabled`` из умолчания колонки,
#: ``token_file`` не упомянут; существующая получает ТОЛЬКО запрет. Колоночные гранты
#: ``0045``: ``insert (tenant_id, channel, forbidden_by_law)`` и ``update
#: (forbidden_by_law)``.
_FORBID_SQL: Final[LiteralString] = (
    "insert into app.messenger_channel (tenant_id, channel, forbidden_by_law)"
    " values (%s, %s, true)"
    " on conflict (tenant_id, channel) do update set forbidden_by_law = excluded.forbidden_by_law"
)

#: ``false``: снять запрет у СУЩЕСТВУЮЩИХ строк. Предиката по тенанту нет — его делает
#: RLS (сессия шины ставит тенант актора), как у всех запросов прикладной роли.
_PERMIT_SQL: Final[LiteralString] = (
    "update app.messenger_channel set forbidden_by_law = false where channel = any(%s)"
)

#: Класс в конфигурации контура. Колонки темы и слоя не упомянуты — их пишут свои
#: команды (``12-09``, ``12-14``); ``updated_at`` ставит команда (форма ``0031``).
_CONFIG_SQL: Final[LiteralString] = (
    "insert into app.tenant_config (tenant_id, regulated_41fz) values (%s, %s)"
    " on conflict (tenant_id) do update set"
    " regulated_41fz = excluded.regulated_41fz,"
    " updated_at = now()"
)


@register
class SetLegalClass(Command):
    """Объявить класс организации по 41-ФЗ: регулируемой организации Telegram и WhatsApp \
запрещены правом."""

    #: Контур, чей класс объявляется. Обязан совпадать с тенантом сессии — почему поле
    #: так называется, сказано в докстроке модуля.
    contour_id: UUID
    regulated_41fz: StrictBool = Field(
        description=(
            "true — госорган, финансовая организация или субъект НПС (Федеральный закон "
            "№ 41-ФЗ от 1 апреля 2025 года); иначе false. Умолчания нет"
        )
    )

    class Meta(CommandMeta):
        name = "tenant.set_legal_class"
        surfaces = frozenset({"api"})
        capability = "tenant:legal_class"
        authorize = None
        reversibility = Reversibility.IRREVERSIBLE
        subject = Subject("tenant", "contour_id")
        idempotency = "required"


@handles(SetLegalClass)
async def set_legal_class(command: SetLegalClass, ctx: CommandContext) -> FeedFacts:
    """Отказ на чужой контур, затем флаги мессенджеров, затем класс — в одной транзакции."""
    # (1) Чужой контур — объявленным кодом и ДО записи; `with check` политик — второй рубеж.
    if command.contour_id != ctx.actor.tenant:
        raise CommandRejected(FOREIGN_CONTOUR)

    tenant = str(ctx.actor.tenant)

    # (2) Флаги мессенджеров. `true` рождает недостающие строки (P12-17), `false` правит
    # только существующие.
    if command.regulated_41fz:
        for channel in LAW_CHANNELS:
            await ctx.uow.execute(_FORBID_SQL, (tenant, channel))
    else:
        await ctx.uow.execute(_PERMIT_SQL, (list(LAW_CHANNELS),))

    # (3) Класс — в строку конфигурации контура: её образ под `zz_audit` и есть история
    # объявлений класса.
    await ctx.uow.execute(_CONFIG_SQL, (tenant, command.regulated_41fz))

    return FeedFacts(
        title=f"Объявлен класс по 41-ФЗ: {LEGAL_CLASS_NAMES[command.regulated_41fz]}",
        payload={
            "contour_id": str(command.contour_id),
            "regulated_41fz": command.regulated_41fz,
            "channels": list(LAW_CHANNELS),
        },
    )
