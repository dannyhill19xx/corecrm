"""``tenant.set_layer`` — что из установленного слоя заказчика включено контуру (критерий 3, A4).

Решения владельца A4 («инструменты и реализации точек расширения включаются ПО ТЕНАНТУ и
по умолчанию выключены — канон ``07 §8.4.1``»), B3 (точка ``identity.canonicalize``) и B4
(инструмент слоя — обычная команда шины); UI-SPEC фазы 12 § Copywriting «Слой заказчика»;
план ``12-14``. Писатель конфигурации у слоя один — эта команда; проход ``corecrm tenant
configure`` (``12-15``) зовёт её же.

Пять решений ``Meta`` — каждое абзацем, а не «как у всех».

**``surfaces`` — только ``api``. Агент себе инструменты не включает.** Включение определяет,
что агент контура ВПРАВЕ делать (замок прав ``agent_capabilities_for`` и замок блока
``all_tool_schemas``); команда, которой модель расширяла бы себе права, сняла бы оба замка
разом. Права ``tenant:layer`` у роли агента нет (``app/defaults.py``), и поверхность —
вторая половина того же рубежа.

**``capability = "tenant:layer"``, ``authorize = None``.** Право сводится к capability
целиком: у включения слоя нет ответственного и дерева подчинения. Выдано администратору
ревизией ``0045`` и ``DEFAULT_ROLES`` одним коммитом (план ``12-07``).

**``reversibility = IRREVERSIBLE`` — решение принято ДО кода, и вот разбор.** Команда пишет
ТРИ таблицы. ``app.tenant_config`` — под ``zz_audit``, но первое действие — ВСТАВКА строки, а
``delete`` на конфигурации прикладной роли не выдан (``0045``). ``public.identity`` и
``app.messenger_message`` вне ``AUDITED_TABLES`` (``import_apply.py``): пересчёт ключей образов
до и после не оставляет, и обратного диффа у него нет. Generic-откат по таблице без аудита — это
``REVERSIBLE`` без проверенного обратного диффа, то есть кнопка, падающая в рантайме
(``10-PATTERNS § 2.3``). ``COMPENSATABLE`` тоже неверно: компенсации нет. Возврат — повторная
команда с прежней конфигурацией: ключи она пересчитает прежней реализацией. Агенту команда
недостижима (поверхности ``agent`` нет), поэтому ``unrecoverable_commands()`` её не видит, а
узел вектора «необратимое» (``tests/eval``) называет её поимённо.

**``subject = Subject("tenant", "contour_id")``, ``idempotency = "required"``.** Субъект —
контур, чья конфигурация меняется. Ключ обязателен: повтор ДОСТАВКИ отвечает исходом первой.
Повтор КОМАНДЫ новым ключом — другое: он исполняется заново и ключи пересчитывает (ниже).

**Поле называется ``contour_id``, а не ``tenant_id``, и это НЕ обход TENANT-04** — довод
``tenant_create.py`` дословно: реестр отвергает поле ``tenant_id`` на любом уровне, аргумент
тенанта не ВЫБИРАЕТ, а называет субъект, и субъект обязан совпасть с тенантом сессии: иное
значение отвергается :data:`FOREIGN_CONTOUR` ДО записи, а ``with check`` политики ``0045`` —
второй рубеж.

**Раздел декларативен ЦЕЛИКОМ.** Команда несёт конфигурацию, которой контур ДОЛЖЕН стать:
инструмент, не названный в ``tools``, выключается; ``identity_canonicalize = null`` — точное
сравнение (``exact``). Команда без единого значения законна: «ничего из слоя не включено» —
состояние по умолчанию (A4), его выражает строка UI-SPEC «ничего не включено, всё из слоя у
контура выключено».

**Имена проверяются ДО шины и против ``layer_registry()``.** Валидатор поля зовёт
:func:`~corecrm.app.layer.layer_tools` и реестр реализаций — единственный вход читателей
реестра слоя, который загружает слой сам (``12-11``): валидация идёт раньше ``handler_for``,
где шина грузит слой, и прямое чтение реестра в процессе API, построившем роутер до слоя,
нашло бы пустоту. Отказ проверки тела не оставляет ни строки конфигурации, ни строки журнала.

**Пересчёт ключей — в той же транзакции, что запись имени, и ВСЕГДА** (``D-12-19``). Шесть
мест поиска сравнивают ``match_key`` с ключом, который вычисляет реализация контура
(``12-13``); имя реализации без пересчитанных ключей не узнало бы никого. Пересчёт идёт и
тогда, когда имя не сменилось: после отката ``0046`` и повторного ``upgrade`` ключи засеяны
значением, и повтор команды с прежней реализацией — путь восстановления (раздел
``docs/RUNBOOK.md`` «Обновление версии и откат»). Строки, чей ключ не меняется, не правятся.

**Ключи отправителей реплик — тем же проходом** (критерий 20 § Phase 12.1, ``D-12-21``,
ревизия ``0051``). Карточка клиента соединяет реплику мессенджера с идентичностью по ключу
(``sender_match_key = match_key``), и ключ реплики, оставленный прежней реализацией, увёл бы
канал с карточки так же молча, как устаревший ключ идентичности уводит клиента в разбор.
Правило ключа — то, которым пишет приём (``ingest._identity``): ключ реализации по виду
``account``, без него — отправитель как пришёл. Пересчёт однофазный: уникального индекса у
ключа реплики нет, реплик одного отправителя сколько угодно, столкновений не бывает.

**Склеить разных людей команда не может** (T-12-14-02). Новые ключи считаются В PYTHON до
первой записи: две идентичности одного вида под одним новым ключом — отказ
:func:`~corecrm.app.layer.canonicalize_collisions` с числом таких ключей, ничего не применено.
Уникальный индекс ``identity_match_key_key`` — второй рубеж, а не путь отказа: исключение
драйвера человеку ничего не объясняет. Счёт — в Python, литерала агрегата в модуле нет
(``12-RESEARCH.md`` Pitfall 11).

**Пересчёт — под исключительным замком ключей контура** (WR-B01,
:func:`~corecrm.app.identity_keys.lock_identity_keys`). Шина работает на READ COMMITTED, а
имя реализации и ключи лежат в разных таблицах: писатель, прочитавший имя до коммита этой
команды и вставивший строку после её чтения идентичностей, оставил бы ключ прежней
реализации под новой конфигурацией; вторая команда, посчитавшая ключи по снимку до первой,
записала бы свою конфигурацию поверх чужих ключей. Писатели берут тот же замок общим.

**Пересчёт двухфазный.** Уникальный индекс ключа не отложенный, а Postgres сверяет его
построчно, не в конце оператора: цепочка «ключ A уходит в B, ключ B — в C» в одном
``update`` упёрлась бы в индекс на середине. Поэтому сначала изменившиеся строки
«паркуются» временным ключом (адрес строки — уникален по построению), затем получают новый.
Отложенный индекс не выход: он не может быть арбитром ``on conflict`` у писателей
идентичности (``12-12``).

**Строки ленты у команды нет, и это следствие, а не пропуск** (довод ``tenant_create.py``):
шина пишет ``history_event`` только при ``subject.kind == "client"``. След: строка
``app.action_log`` с конфигурацией в ``params`` и образ ``audit.change_log`` строки
конфигурации.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Annotated, Final, LiteralString, NamedTuple
from uuid import UUID

from pydantic import AfterValidator, Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.identity_keys import exact, key_of, lock_identity_keys, stored_key
from corecrm.app.layer import (
    LAYER_NOT_INSTALLED,
    canonicalize_collisions,
    layer_registry,
    layer_tools,
    unknown_canonicalizer,
    unknown_tool,
)
from corecrm.app.ports import IdentityCanonicalizer

__all__ = [
    "FOREIGN_CONTOUR",
    "IDENTITIES_SQL",
    "SENDERS_SQL",
    "Recomputed",
    "SetTenantLayer",
    "recompute_keys",
    "recompute_sender_keys",
    "set_tenant_layer",
]

#: Чужой контур. Объявленный отказ ДО записи, а не молчаливый отказ RLS.
FOREIGN_CONTOUR: Final = (
    "Слой можно включить только своему контуру: идентификатор не совпадает с контуром сессии"
)

#: Префикс временного ключа первой фазы пересчёта. За ним — адрес строки, уникальный по
#: построению, поэтому две «запаркованные» строки не столкнутся друг с другом.
_PARKED: Final = "match_key.recompute:"

#: Идентичности контура. Тенант — у RLS транзакции шины, предиката здесь нет. Читатели два:
#: команда и проверка прохода ``tenant configure`` до первой команды (``12-15``).
IDENTITIES_SQL: Final[LiteralString] = "select id, kind, value, match_key from public.identity"

#: Пакетная правка ключа по адресам. Правится ТОЛЬКО ключ: ``value`` не трогается (перепись
#: писателей ``test_identity_writers.py`` требует ключ лишь там, где правится значение).
_SET_KEYS_SQL: Final[LiteralString] = (
    "update public.identity as i set match_key = v.match_key"
    "  from unnest(%s::uuid[], %s::text[]) as v(id, match_key)"
    " where i.id = v.id"
)

#: Отправители реплик мессенджера контура и их хранимые ключи — по строке на пару. Тенант — у
#: RLS транзакции шины. Реплика без автора ключа не имеет (ограничение ``0051``) и не читается.
#: Читатели два, как у :data:`IDENTITIES_SQL`: команда и проверка прохода ``tenant configure``.
SENDERS_SQL: Final[LiteralString] = (
    "select distinct sender_key, sender_match_key from app.messenger_message"
    " where sender_key is not null"
)

#: Пакетная правка ключа отправителя по значению отправителя — только там, где ключ меняется.
#: Правится ТОЛЬКО ключ: провенанс (``sender_key`` «как пришёл») не трогается.
_SET_SENDER_KEYS_SQL: Final[LiteralString] = (
    "update app.messenger_message as m set sender_match_key = v.sender_match_key"
    "  from unnest(%s::text[], %s::text[]) as v(sender_key, sender_match_key)"
    " where m.sender_key = v.sender_key"
    "   and m.sender_match_key is distinct from v.sender_match_key"
)

#: Конфигурация слоя контура. Колонки темы и класса не упомянуты — их пишут свои команды
#: (``12-09``, ``12-10``); ``updated_at`` ставит команда (форма ``0031``).
_CONFIG_SQL: Final[LiteralString] = (
    "insert into app.tenant_config (tenant_id, layer_tools, identity_canonicalize)"
    " values (%s, %s::text[], %s)"
    " on conflict (tenant_id) do update set"
    " layer_tools = excluded.layer_tools,"
    " identity_canonicalize = excluded.identity_canonicalize,"
    " updated_at = now()"
)


class Recomputed(NamedTuple):
    """Итог расчёта ключей: что сменится, сколько столкновений, сколько строк без ключа."""

    #: ``(адрес, новый ключ)`` строк, чей ключ меняется.
    changed: list[tuple[str, str]]
    #: Ключей (вид + новый ключ), под которыми оказались бы две и больше идентичностей.
    collisions: int
    #: Строк, для которых реализация не дала ключа: их ключ — значение как записано.
    unkeyed: int


def recompute_keys(
    rows: Iterable[tuple[str, str, str, str]], canonicalize: IdentityCanonicalizer
) -> Recomputed:
    """Изменившиеся ключи ``(адрес, новый ключ)`` и число столкновений — в Python, до записи.

    ``rows`` — строки :data:`IDENTITIES_SQL` (адрес, вид, значение, ключ). Столкновение — ключ
    (вид + новый ключ), под которым оказались бы две и больше идентичностей. Один дом у
    команды и у проверки прохода ``tenant configure``: проход отказывает строкой
    :func:`~corecrm.app.layer.canonicalize_collisions` ДО первой команды и узнаёт, что ключи
    после отката ``0046`` устарели (``D-12-23``), тем же расчётом, которым команда их пишет.

    Строка, для которой реализация ключа не дала (:func:`~corecrm.app.identity_keys.key_of`:
    пустой, не строка, исключение), хранит ключ, равный значению, — как пишет её писатель — и
    считается ОТДЕЛЬНО (WR-B02): два мусорных телефона под пустым ключом — не «склейка
    разных записей», и вкладка «Дубли», куда отправляет строка столкновения, их не покажет.
    """
    recomputed: list[tuple[str, str, str, str]] = []
    unkeyed = 0
    for identity_id, kind, value, key in rows:
        new = key_of(canonicalize, kind, value)
        if new is None:
            unkeyed += 1
            new = value
        recomputed.append((identity_id, kind, new, key))
    landing = Counter((kind, new) for _, kind, new, _ in recomputed)
    collisions = sum(1 for under in landing.values() if under > 1)
    changed = [(identity_id, new) for identity_id, _, new, key in recomputed if new != key]
    return Recomputed(changed=changed, collisions=collisions, unkeyed=unkeyed)


def recompute_sender_keys(
    rows: Iterable[tuple[str, str]], canonicalize: IdentityCanonicalizer
) -> list[tuple[str, str]]:
    """``(отправитель, новый ключ)`` отправителей, у чьих реплик ключ меняется, — в Python.

    ``rows`` — строки :data:`SENDERS_SQL` (отправитель как пришёл, хранимый ключ). Ключ — тот,
    что кладёт приём: :func:`~corecrm.app.identity_keys.stored_key` по виду ``account``
    (ключ реализации; «ключа нет» — отправитель как пришёл). Реализация зовётся ОДИН раз на
    отправителя, сколько бы ключей у его реплик ни лежало: отправитель со смешанными ключами
    (обрыв, ручная правка) — тоже «меняется». Один дом у команды и у проверки прохода
    ``tenant configure``: проход узнаёт, что ключи реплик устарели после отката ``0051``, тем
    же расчётом, которым команда их пишет.
    """
    stored: dict[str, set[str]] = {}
    for sender, key in rows:
        stored.setdefault(sender, set()).add(key)
    changed: list[tuple[str, str]] = []
    for sender in sorted(stored):
        new = stored_key(canonicalize, "account", sender)
        if stored[sender] != {new}:
            changed.append((sender, new))
    return changed


def _installed_tool(name: str) -> str:
    """Инструмент, который установленный слой даёт агенту; иначе — строка отказа."""
    registry = layer_registry()
    if registry.identity is None:
        raise ValueError(LAYER_NOT_INSTALLED)
    if name not in layer_tools():
        raise ValueError(unknown_tool(name))
    return name


@register
class SetTenantLayer(Command):
    """Включить контуру инструменты агента и реализацию identity.canonicalize из установленного \
слоя. Что не названо, выключается."""

    #: Контур, чья конфигурация меняется. Обязан совпадать с тенантом сессии.
    contour_id: UUID
    tools: list[Annotated[str, AfterValidator(_installed_tool)]] = Field(
        default_factory=list,
        description="Инструменты агента из установленного слоя; не названные — выключены",
    )
    identity_canonicalize: str | None = Field(
        default=None,
        description="Реализация identity.canonicalize из установленного слоя; null — точное "
        "сравнение",
    )

    class Meta(CommandMeta):
        name = "tenant.set_layer"
        surfaces = frozenset({"api"})
        capability = "tenant:layer"
        authorize = None
        reversibility = Reversibility.IRREVERSIBLE
        subject = Subject("tenant", "contour_id")
        idempotency = "required"

    @field_validator("tools")
    @classmethod
    def _each_tool_once_by_name(cls, value: list[str]) -> list[str]:
        """Хранимая форма — по имени и без повторов: порядок не несёт смысла."""
        return sorted(set(value))

    @field_validator("identity_canonicalize")
    @classmethod
    def _installed_canonicalizer(cls, value: str | None) -> str | None:
        if value is None:
            return None
        registry = layer_registry()
        if registry.identity is None:
            raise ValueError(LAYER_NOT_INSTALLED)
        if value not in registry.canonicalizers:
            raise ValueError(unknown_canonicalizer(value))
        return value


@handles(SetTenantLayer)
async def set_tenant_layer(command: SetTenantLayer, ctx: CommandContext) -> FeedFacts:
    """Отказ на чужой контур, расчёт ключей, отказ при столкновении, пересчёт, конфигурация."""
    # (1) Чужой контур — объявленным кодом и ДО записи; `with check` политики — второй рубеж.
    if command.contour_id != ctx.actor.tenant:
        raise CommandRejected(FOREIGN_CONTOUR)

    # (2) Реализация контура. Валидатор поля уже сверил имя с реестром; здесь — то же чтение.
    name = command.identity_canonicalize
    canonicalize: IdentityCanonicalizer = (
        exact if name is None else layer_registry().canonicalizers[name]
    )

    # (3) Новые ключи — в Python, до первой записи. Столкновение — отказ, ничего не применено.
    # Сначала — исключительный замок ключей контура (WR-B01): писатели идентичности держат
    # общий до своего коммита, поэтому чтение ниже видит их строки, а новые писатели ждут
    # коммита конфигурации и ключей этой команды.
    await lock_identity_keys(ctx.uow)
    cursor = await ctx.uow.execute(IDENTITIES_SQL)
    rows = [(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in await cursor.fetchall()]
    changed, collisions, unkeyed = recompute_keys(rows, canonicalize)
    if collisions:
        raise CommandRejected(canonicalize_collisions(name or exact.__name__, collisions))

    # (4) Двухфазный пересчёт изменившихся строк: сначала временный ключ, затем новый.
    if changed:
        ids = [identity_id for identity_id, _ in changed]
        await ctx.uow.execute(_SET_KEYS_SQL, (ids, [f"{_PARKED}{item}" for item in ids]))
        await ctx.uow.execute(_SET_KEYS_SQL, (ids, [new for _, new in changed]))

    # (4б) Ключи отправителей реплик — под тем же замком, той же реализацией, одной фазой.
    cursor = await ctx.uow.execute(SENDERS_SQL)
    senders = recompute_sender_keys(
        [(str(row[0]), str(row[1])) for row in await cursor.fetchall()], canonicalize
    )
    if senders:
        await ctx.uow.execute(
            _SET_SENDER_KEYS_SQL,
            ([sender for sender, _ in senders], [new for _, new in senders]),
        )

    # (5) Конфигурация контура — вся разом: что не названо, выключено.
    await ctx.uow.execute(_CONFIG_SQL, (str(ctx.actor.tenant), list(command.tools), name))

    return FeedFacts(
        title="Включение по контуру: инструменты агента и канонизация идентичности",
        payload={
            "contour_id": str(command.contour_id),
            "tools": list(command.tools),
            "identity_canonicalize": name,
            "recomputed": len(changed),
            "unkeyed": unkeyed,
            "senders_recomputed": len(senders),
        },
    )
