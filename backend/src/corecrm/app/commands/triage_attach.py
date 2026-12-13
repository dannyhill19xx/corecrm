"""``triage.attach`` — «это клиент X»: решение человека делает письмо историей.

CLIENT-11: неопознанное письмо не становится историей само и не рождает
клиента молча. Привязка — явная команда через шину: аудит и откат приезжают
слоем команд, а identity у лица создаёт человек, не канал (граница
``test_identity_boundary_is_declared`` — запись identity живёт только в
``app/commands/triage_*``).

**Граница расширена ПИСЬМЕННО планом ``10-15``: второй писатель identity —
команды импорта ``app/commands/import_*`` (план ``10-16``, ``import.apply``).**
Довод тот же, что у триажа: identity у нового лица появляется РЕШЕНИЕМ
человека — он загрузил файл и применил предпросмотр, — а не магией канала.
Сопоставление (``app/imports/match.py``) identity только ЧИТАЕТ, той же формой,
что каналы. Гейт знает путь по имени; писатель приезжает ``10-16``, и до него
объявление опережает код — граница, обойдённая молча, перестаёт быть границей.

**Ключ команды — ``mail_message_id``, не идентификатор строки очереди.**
Решение блокера плана 03-09 (вариант a): у письма, отсечённого шумовым
правилом при ingest, строки очереди нет вовсе, а «привязка доступна прямо из
шума» (UI-SPEC, вкладка «Шум») обязана быть ОДНОЙ командой — одно человеческое
решение = одно аудит-действие = одна единица отката. Составной флоу
reopen→attach дал бы два. Строка очереди поэтому create-or-resolve: открытая
закрывается, отсутствующая (шум по правилу) записывается сразу решённой —
решение записано и для шума.

**Хендлер не пишет ленту и не пишет interaction.** Группа письма становится
историей функцией контракта CHAN-01 — :func:`record_attached_group` из
``app/mail/ingest.py``: тот же хвост цепочки (interaction → history_event →
outbox), что у ingest'а, в той же транзакции команды. Свою строку ленты о
самой привязке пишет шина из :class:`FeedFacts` (AST-гейт
``test_no_handler_writes_the_feed_directly``).
"""

from __future__ import annotations

import uuid
from typing import Final, LiteralString

from pydantic import Field

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    FeedSpec,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.identity_keys import canonicalizer_for_write, stored_key
from corecrm.app.mail.ingest import EventOrigin, record_attached_group
from corecrm.domain.ids import ClientId, ContactId

__all__ = [
    "ADDRESS_TAKEN",
    "ALREADY_ATTACHED",
    "CONTACT_CHOICE",
    "EMPTY_CONTACT_NAME",
    "MAX_NAME_LENGTH",
    "TriageAttach",
    "attach_identity",
    "require_unattached_mail",
    "resolve_item",
    "triage_attach",
]

#: Письмо уже классифицировано 'history' — привязывать нечего. Отдельный текст,
#: а не общий отказ: человек, нажавший «Привязать» на уже разобранном письме
#: (гонка двух вкладок), должен понять, что решение уже принято, а не «нельзя».
ALREADY_ATTACHED: Final = "Письмо уже привязано к клиенту"

#: XOR лица: существующее ИЛИ новое, но не оба и не ни одного. UI-SPEC A-15 —
#: лицо обязательно по модели: identity живёт у contact, не у клиента.
CONTACT_CHOICE: Final = "Укажите контактное лицо: существующее или новое"

#: Конфликт ключа сравнения identity_match_key_key (до 0046 — identity_tenant_kind_value_uq;
#: при exact это одно и то же). Уникальность проверяется в границах
#: тенанта под RLS, поэтому текст безопасен (в отличие от ИНН — Pitfall 6):
#: чужого тенанта этот конфликт не наблюдает по построению.
ADDRESS_TAKEN: Final = "Адрес письма уже привязан к контактному лицу"

#: Имя из одних пробелов проходит min_length модели — та же дыра, что у заметки.
EMPTY_CONTACT_NAME: Final = "Имя контактного лица не может быть пустым"

#: Потолок имён и должностей. Значения уезжают в бессрочный action_log.params.
MAX_NAME_LENGTH: Final = 500

#: Заголовок записи ленты о привязке. Родовой (PLAT-05); вид записи «привязка
#: письма» подставит ``lib/copy.ts`` по имени команды (план 03-12).
FEED_TITLE_PREFIX: Final = "Привязано письмо"

_MAIL_SQL: Final[LiteralString] = (
    "select from_addr, subject_raw, classification, group_id from app.mail_message where id = %s"
)

_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

_CONTACT_SQL: Final[LiteralString] = "select 1 from public.contact where id = %s and client_id = %s"

_INSERT_CONTACT_SQL: Final[LiteralString] = (
    "insert into public.contact (id, tenant_id, client_id, full_name, role_title)"
    " values (%s, %s, %s, %s, %s)"
)

# ON CONFLICT по КЛЮЧУ сравнения (identity_match_key_key, ревизия 0046): занятый
# адрес — отказ командой, а не нарушение уникальности с текстом драйвера. Цель —
# ключ, а не значение, и это решение плана 12-12: при exact ключ равен значению и
# цель совпадает с прежней; у контура с реализацией identity.canonicalize второе
# написание уже записанного адреса — тот же человек, и оно получает тот же отказ,
# что повтор точного значения. Склеивает только ОДИН вид и только реализация слоя,
# включённая контуру: «over-merge дороже under-merge» (решение фазы 3) не нарушено.
# Писателей identity в продукте ТРИ: триаж (этот helper, его зовёт и
# triage_new_client), import.apply и загрузчик сида; каждый называет match_key
# явно (перепись tests/boundary/test_identity_writers.py).
_INSERT_IDENTITY_SQL: Final[LiteralString] = (
    "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
    " values (%s, %s, %s, 'email', %s, %s)"
    " on conflict (tenant_id, kind, match_key) do nothing"
    " returning id"
)

_RESOLVE_ITEM_SQL: Final[LiteralString] = (
    "update app.triage_item set status = 'resolved', resolution = %s, resolved_action_id = %s"
    " where mail_message_id = %s and status = 'open'"
    " returning id"
)

_INSERT_RESOLVED_ITEM_SQL: Final[LiteralString] = (
    "insert into app.triage_item"
    " (id, tenant_id, mail_message_id, status, resolution, resolved_action_id)"
    " values (%s, %s, %s, 'resolved', %s, %s)"
    " returning id"
)

# Привязка захватывает ГРУППУ письма (см. record_attached_group), и открытые
# строки очереди остальных захваченных писем закрываются тем же решением:
# item, оставшийся открытым на письме класса 'history', был бы очередью,
# зовущей разобрать уже разобранное. classification='history' здесь — точный
# предикат захвата: record_attached_group только что проставил его ровно тем
# письмам группы (тот же адрес), которые продвинул.
_RESOLVE_GROUP_ITEMS_SQL: Final[LiteralString] = (
    "update app.triage_item as t"
    "   set status = 'resolved', resolution = %s, resolved_action_id = %s"
    "  from app.mail_message as m"
    " where m.tenant_id = t.tenant_id and m.id = t.mail_message_id"
    "   and t.status = 'open'"
    "   and m.group_id = %s and m.from_addr = %s"
    "   and m.classification = 'history'"
)


@register
class TriageAttach(Command):
    """Привязать письмо и всю его цепочку к клиенту.

    Лицо задаётся ЛИБО ``contact_id`` (существующее), ЛИБО парой плоских полей
    нового лица. Поля плоские, а не вложенной моделью, намеренно: вложенная
    модель разводит HTTP-схему и tool-схему по ``$defs``/``$ref`` (FastAPI
    выносит подмодель в components, ``model_json_schema()`` — нет), роняя
    гарантию 3 контракта команд, а плоские схемы прескриптивно требует и
    tool-контракт агента (STACK: JSON Schema → GBNF). Предзаполнение имени
    display-name'ом письма делает интерфейс (A-15) — команде приходит уже
    правленное человеком значение.
    """

    mail_message_id: uuid.UUID
    client_id: ClientId
    contact_id: ContactId | None = None
    new_contact_full_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_NAME_LENGTH,
        description="Имя нового контактного лица — вместо contact_id.",
    )
    new_contact_role_title: str | None = Field(
        default=None,
        max_length=MAX_NAME_LENGTH,
        description="Должность нового лица. Пустая — законное состояние (D-06).",
    )

    class Meta(CommandMeta):
        name = "triage.attach"
        surfaces = frozenset({"api", "agent"})
        capability = "triage:resolve"
        # Право сводится к capability: письмо очереди не принадлежит ни одному
        # клиенту (A-16), а видимость выбранного клиента доводит RLS — SELECT
        # хендлера не увидит чужую карточку раньше, чем что-либо запишет.
        authorize = None
        reversibility = Reversibility.REVERSIBLE
        subject = Subject("client", "client_id")
        idempotency = "required"
        # source_kind='action': привязка — действие человека, не содержимое.
        # Вид «привязка письма» в ленте подставляет copy.ts по Meta.name (03-12).
        feed = FeedSpec()


async def require_unattached_mail(
    ctx: CommandContext, mail_message_id: uuid.UUID
) -> tuple[str, str | None, uuid.UUID]:
    """Письмо существует и ещё не привязано: (from_addr, subject_raw, group_id).

    Общая проба всех четырёх команд триажа: ключ у них один (mail_message_id),
    и отказы обязаны совпадать дословно — два текста об одном состоянии стали
    бы двумя источниками правды. classification проверяется здесь только на
    'history': и 'triage', и 'noise' привязываются одной командой (вкладка
    «Шум» — см. докстроку модуля).
    """
    cursor = await ctx.uow.execute(_MAIL_SQL, (str(mail_message_id),))
    row = await cursor.fetchone()
    if row is None:
        raise SubjectNotFound(f"письма {mail_message_id} нет или оно не видно")
    if str(row[2]) == "history":
        raise CommandRejected(ALREADY_ATTACHED)
    subject_raw = None if row[1] is None else str(row[1])
    return str(row[0]), subject_raw, uuid.UUID(str(row[3]))


async def attach_identity(ctx: CommandContext, contact_id: uuid.UUID, address: str) -> None:
    """Создать identity(kind='email') у лица — или отказать, если адрес занят.

    Адрес приводится к нижнему регистру — тем же правилом, что на разборе
    письма (03-03): exact match ingest'а обязан находить то, что записал триаж.
    Ключ сравнения — реализацией ``identity.canonicalize`` контура (один поиск
    на команду: helper зовётся ровно один раз и из ``triage.attach``, и из
    ``triage.new_client``); без реализации — ``exact``, ключ равен значению. Поиск —
    под общим замком ключей контура (WR-B01): пересчёт ``tenant.set_layer`` не смешает
    ключ этой строки с ключами новой реализации.
    """
    value = address.lower()
    canonicalize = await canonicalizer_for_write(ctx.uow)
    cursor = await ctx.uow.execute(
        _INSERT_IDENTITY_SQL,
        (
            str(uuid.uuid4()),
            str(ctx.actor.tenant),
            str(contact_id),
            value,
            stored_key(canonicalize, "email", value),
        ),
    )
    if await cursor.fetchone() is None:
        raise CommandRejected(ADDRESS_TAKEN)


async def resolve_item(
    ctx: CommandContext,
    mail_message_id: uuid.UUID,
    *,
    resolution: str,
    group_id: uuid.UUID,
    address: str,
) -> uuid.UUID:
    """Create-or-resolve строки очереди — решение записано и для шума.

    Открытая строка целевого письма закрывается; отсутствующая (письмо
    отсечено правилом при ingest, item'а не было) записывается сразу решённой:
    у КАЖДОГО принятого решения остаётся строка с resolved_action_id, по
    которой очередь читается как история решений, а не только как хвост
    нерешённого. Вторым шагом тем же решением закрываются открытые строки
    ОСТАЛЬНЫХ захваченных писем группы (порядок несущий: сначала целевое
    update-or-insert, потом остальные — иначе целевое, закрытое общим UPDATE,
    получило бы вторую resolved-строку от insert-ветки).
    """
    cursor = await ctx.uow.execute(
        _RESOLVE_ITEM_SQL, (resolution, int(ctx.action_id), str(mail_message_id))
    )
    row = await cursor.fetchone()
    if row is None:
        cursor = await ctx.uow.execute(
            _INSERT_RESOLVED_ITEM_SQL,
            (
                str(uuid.uuid4()),
                str(ctx.actor.tenant),
                str(mail_message_id),
                resolution,
                int(ctx.action_id),
            ),
        )
        row = await cursor.fetchone()
    if row is None:  # pragma: no cover - insert с returning всегда отдаёт строку
        raise RuntimeError("строка очереди не записалась")

    await ctx.uow.execute(
        _RESOLVE_GROUP_ITEMS_SQL,
        (resolution, int(ctx.action_id), str(group_id), address),
    )
    return uuid.UUID(str(row[0]))


@handles(TriageAttach)
async def triage_attach(command: TriageAttach, ctx: CommandContext) -> FeedFacts:
    """Identity у лица + группа письма в историю + resolve строки очереди.

    Существование клиента и лица проверяется отдельными SELECT, а не ловлей
    внешнего ключа — ``SubjectNotFound`` даёт тот же 404, что чтение карточки,
    и не различает «нет» и «не видно» (RLS фильтрует раньше ``where``).
    """
    # XOR лица: ровно один способ; должность без имени — тоже не выбор.
    if (command.contact_id is None) == (command.new_contact_full_name is None):
        raise CommandRejected(CONTACT_CHOICE)
    if command.contact_id is not None and command.new_contact_role_title is not None:
        raise CommandRejected(CONTACT_CHOICE)

    from_addr, subject_raw, group_id = await require_unattached_mail(ctx, command.mail_message_id)

    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    if command.contact_id is not None:
        cursor = await ctx.uow.execute(
            _CONTACT_SQL, (str(command.contact_id), str(command.client_id))
        )
        if await cursor.fetchone() is None:
            raise SubjectNotFound(f"лица {command.contact_id} нет или оно не видно")
        contact_id = uuid.UUID(str(command.contact_id))
    else:
        full_name = (
            "" if command.new_contact_full_name is None else command.new_contact_full_name
        ).strip()
        if not full_name:
            raise CommandRejected(EMPTY_CONTACT_NAME)
        contact_id = uuid.uuid4()
        await ctx.uow.execute(
            _INSERT_CONTACT_SQL,
            (
                str(contact_id),
                str(ctx.actor.tenant),
                str(command.client_id),
                full_name,
                command.new_contact_role_title,
            ),
        )

    await attach_identity(ctx, contact_id, from_addr)

    await record_attached_group(
        ctx.uow,
        tenant_id=uuid.UUID(str(ctx.actor.tenant)),
        mail_message_id=command.mail_message_id,
        client_id=uuid.UUID(str(command.client_id)),
        contact_id=contact_id,
        action_id=int(ctx.action_id),
        # Событие о новом взаимодействии называет актора ЭТОЙ транзакции, а не
        # «человека» литералом: с фазы 6 команду исполняет и агент, и тогда
        # предел глубины обязан увидеть агентское происхождение (AGENT-11).
        origin=EventOrigin.of(ctx.actor),
    )

    item_id = await resolve_item(
        ctx,
        command.mail_message_id,
        resolution="attached",
        group_id=group_id,
        address=from_addr,
    )

    # payload без текста письма: тело уже в interaction и в провенансе, третья
    # бессрочная копия ни на один вопрос не отвечает (правило client.add_note).
    return FeedFacts(
        title=f"{FEED_TITLE_PREFIX}: {subject_raw or '(без темы)'}",
        payload={
            "mail_message_id": str(command.mail_message_id),
            "group_id": str(group_id),
            "triage_item_id": str(item_id),
        },
    )
