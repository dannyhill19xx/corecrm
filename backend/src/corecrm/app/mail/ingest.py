"""Контракт CHAN-01: письмо → провенанс → взаимодействие → спаны индекса → лента → outbox.

**Спаны — вход индекса ASK, и пишутся они здесь же** (закрыто планом 03-14 как
недостающее звено CHAN-01): контракт объявляет «событие истории — он же вход в
индекс», а вход у
индексатора один — ``public.content_span`` активной версии (``corpus_for``
воркера читает ровно её). Чанкер один на всё дерево (``corecrm.app.chunking``,
D-11), и оба его потребителя названы в его докстроке заранее: загрузчик сида
(фаза 2) и этот приёмник почты (фаза 3).

**Несущий инвариант — публичная функция цепочки ровно одна:**
:func:`record_mail`. Её зовут все три пути письма в CRM — ingest входящих,
Sent-скан и команда ``email.send`` (план 03-10), — и потому мессенджеры фазы 7
лягут в тот же контракт без миграции: их провенанс-таблица другая, а цепочка
``interaction → history_event → outbox`` та же. Охраняет инвариант
``tests/unit/test_mail_contract.py`` — fake-UoW читает последовательность
записей, БД не участвует.

**Вся цепочка идёт в ОДНОЙ транзакции вызывающего** (Pattern 1, 03-RESEARCH):
письмо либо стало историей целиком — с лентой и событием индексации, — либо не
стало вовсе. Половинных состояний не существует по построению, и ровно поэтому
курсор ingest'а (``app.mail_cursor``) продвигается снаружи, ПОСЛЕ commit'а.

**Идемпотентность — ограничениями, не проверками** (CHAN-02):

* ``app.mail_message`` — уникальный ``(tenant_id, external_key)``: ресинк по
  смене UIDVALIDITY перечитывает всё, а вторая строка того же письма не
  появляется;
* ``public.interaction`` — частичный уникальный индекс
  ``interaction_tenant_channel_external_uq``; предикат в conflict target
  ОБЯЗАТЕЛЕН (Pitfall 5): без ``WHERE external_id IS NOT NULL`` PostgreSQL не
  находит арбитра-индекс и падает. Конфликт означает «письмо уже учтено»
  (например, отправлено командой ``email.send``, а сейчас пришло Sent-сканом)
  — цепочка останавливается без ленты и outbox, но провенанс связывается с
  существующим взаимодействием.

Слой ``app``: БД — только через порт ``UnitOfWork``; ни драйвера БД, ни
IMAP-библиотеки здесь нет и им сюда нельзя — запрет держит контракт 2
import-linter, а не только формулировка (греп-гейт плана по именам пакетов
обязан давать ноль, поэтому и docstring их не называет). Протокол живёт в
``adapters/imap_client.py``, письма приходят уже байтами, а разбирает их
чистый ``parse.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.chunking import chunk_record
from corecrm.app.identity_keys import canonicalizer_for, key_of
from corecrm.app.mail.noise import NoiseRule, match_rules
from corecrm.app.mail.parse import ParsedMail, parse_mail
from corecrm.app.mail.subjects import normalize_subject
from corecrm.app.mail_threading import (
    MAX_REFERENCES,
    SUBJECT_FALLBACK_WINDOW,
    KnownThreads,
    resolve_group,
)
from corecrm.app.outbox import publish
from corecrm.app.ports import UnitOfWork
from corecrm.domain.actor import Actor, ActorKind
from corecrm.domain.ids import TenantId

__all__ = [
    "BODY_PREVIEW_CHARS",
    "CHANNEL_ORIGIN",
    "INTERACTION_CREATED",
    "MAX_BODY_CHARS",
    "PAYLOAD_ACTOR_KIND",
    "PAYLOAD_DEPTH",
    "Classification",
    "EventOrigin",
    "IdentityLookup",
    "IdentityMatch",
    "RecordedMail",
    "classify",
    "match_address",
    "process_one",
    "record_attached_group",
    "record_mail",
]

#: Потолок ``body_text`` в провенансе, символов (T-03-06-02). Тело письма —
#: данные из-за границы доверия: без потолка одно письмо-гигант раздувает
#: бессрочную таблицу и индекс ASK. 1 000 000 символов — на порядок больше
#: любого делового письма и на порядки меньше того, что способен прислать враг.
MAX_BODY_CHARS: Final = 1_000_000

#: Превью тела в строке ленты, символов. Лента — виджет, а не архив: полный
#: текст живёт в ``interaction.body`` и в провенансе, странице истории хватает
#: первых строк.
BODY_PREVIEW_CHARS: Final = 400

#: Событие outbox о новом взаимодействии. Его же фильтрует консюмер индексации
#: (план 03-08) — дофазовые события с subject=имя команды он игнорирует. С
#: плана 05-09 то же событие вычитывает второй durable-консюмер (``agent``):
#: одно сообщение получают ОБА, и расширение payload ниже сделано так, чтобы
#: первого не задеть — он читает ``client_id`` и игнорирует остальное.
INTERACTION_CREATED: Final = "interaction.created"

#: Поле payload: КТО породил взаимодействие. Значения — те же три, что у
#: :data:`~corecrm.domain.actor.ActorKind`, и это не совпадение: происхождение
#: события — свойство актора транзакции, а не отдельный словарь.
PAYLOAD_ACTOR_KIND: Final = "actor_kind"

#: Поле payload: на каком уровне каскада стоит породившее действие. Режет
#: каскад консюмер агента (``AGENT-11``, предел 2) — здесь поле только
#: объявляется и заполняется.
PAYLOAD_DEPTH: Final = "depth"


@dataclass(frozen=True, slots=True)
class EventOrigin:
    """Происхождение взаимодействия: кто его породил и на какой глубине.

    **Почему параметр, а не литерал в месте публикации.** Обе функции цепочки
    достижимы не только из ingest-цикла: ``record_mail`` зовёт ещё и команда
    ``email.send``, ``record_attached_group`` — обе команды триажа, и актором
    их транзакции с фазы 6 может быть АГЕНТ. Литерал ``"system"``/``"human"``
    в издателе означал бы, что событие, порождённое действием агента,
    представляется системным, — и предел глубины (``AGENT-11``) молча
    перестал бы резать ровно тот каскад, ради которого заведён (T-05-09-01).

    **Почему счётчик, а не запрет «агент не триггерит агента».** Роадмап
    называет ПРЕДЕЛ: агент, привязавший письмо, законно порождает
    взаимодействие, разбор которого — уже полезная работа. Запрет отменил бы
    её целиком; предел режет каскад и оставляет один уровень.
    """

    actor_kind: ActorKind = "system"
    depth: int = 0

    @classmethod
    def of(cls, actor: Actor) -> EventOrigin:
        """Происхождение = актор ТОЙ транзакции, в которой публикуется событие."""
        return cls(actor_kind=actor.kind, depth=actor.depth)


#: Приём письма каналом: инициатора у него нет — письмо принёс контур сам.
#: Умолчание, а не аргумент вызова, потому что ingest-цикл актора не имеет и
#: выдумывать его ради параметра значило бы завести четвёртый вид актора.
CHANNEL_ORIGIN: Final = EventOrigin()


@dataclass(frozen=True, slots=True)
class IdentityMatch:
    """Привязка письма к клиенту (и лицу, когда оно известно).

    ``client_id`` здесь всегда есть: контакт без клиента не даёт письму
    истории (history_event.client_id NOT NULL), поэтому выборка обязана
    требовать ``client_id IS NOT NULL`` — совпадение без клиента это триаж.

    ``contact_id`` бывает пуст, и это НЕ ослабление exact-match дисциплины
    ingest'а: выборка по identity по-прежнему отдаёт оба поля. Пустое лицо
    приносит единственный путь — команда ``email.send`` (план 03-10), где
    клиент назван человеком аргументом команды, а лицо известно только если
    у адресата есть identity. Письмо клиенту без заведённого лица обязано
    стать историей этого клиента, а не строкой триажа.
    """

    contact_id: UUID | None
    client_id: UUID


#: Синхронная выборка identity по адресу. Callable, а не запрос внутри:
#: classify — чистая функция, и unit-узлы дают ей словарь; ingest даёт
#: результат одного SELECT, выполненного process_one ДО классификации.
IdentityLookup = Callable[[str], IdentityMatch | None]


@dataclass(frozen=True, slots=True)
class Classification:
    """Исход классификации письма: куда оно идёт и почему."""

    label: str  # 'history' | 'noise' | 'triage' — CHECK-констрейнт 0013
    noise_rule_id: UUID | None
    contact_id: UUID | None
    client_id: UUID | None


@dataclass(frozen=True, slots=True)
class RecordedMail:
    """Что записалось: провенанс, взаимодействие (если было), группа треда."""

    mail_message_id: UUID
    interaction_id: UUID | None
    group_id: UUID
    classification: str


def match_address(parsed: ParsedMail, direction: str) -> str:
    """Адрес, по которому письмо привязывается к личности. Определение одно.

    Входящее — отправитель; исходящее (Sent-скан, ``email.send``) — ПЕРВЫЙ
    получатель: отправитель исходящего — сам ящик CRM, и привязка по нему
    вешала бы всю переписку на нас самих. Адреса приведены к нижнему регистру
    на разборе (03-03); ключ сравнения из адреса вычисляет реализация
    ``identity.canonicalize`` контура (план ``12-13``), без неё — сам адрес.
    """
    if direction == "out":
        return parsed.to_addrs[0] if parsed.to_addrs else ""
    return parsed.from_addr


def classify(
    parsed: ParsedMail,
    *,
    direction: str,
    identity_lookup: IdentityLookup,
    rules: Sequence[NoiseRule],
) -> Classification:
    """history / noise / triage — в этом порядке приоритета.

    Шум решается ПЕРВЫМ и до identity-выборки: автоответчик известного клиента
    — всё ещё автоответчик (CHAN-05), а выборка на каждое спам-письмо — лишний
    запрос на самом горячем пути. Правила приходят аргументом — их читает из
    ``app.noise_rule`` вызывающий (контракт 03-03: noise.py про БД не знает).
    """
    verdict = match_rules(parsed.headers, parsed.from_addr, rules)
    if verdict.is_noise:
        return Classification(
            label="noise", noise_rule_id=verdict.rule_id, contact_id=None, client_id=None
        )
    found = identity_lookup(match_address(parsed, direction))
    if found is not None:
        return Classification(
            label="history",
            noise_rule_id=None,
            contact_id=found.contact_id,
            client_id=found.client_id,
        )
    return Classification(label="triage", noise_rule_id=None, contact_id=None, client_id=None)


_INSERT_MAIL_SQL: Final[LiteralString] = (
    "insert into app.mail_message"
    " (id, tenant_id, mailbox_id, folder, uid, external_key, message_id, in_reply_to,"
    "  references_ids, subject_raw, subject_norm, from_addr, to_addrs, date_hdr,"
    "  internal_date, body_text, headers, classification, noise_rule_id, group_id)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,"
    "  %s, %s, %s)"
    " ON CONFLICT (tenant_id, external_key) DO NOTHING"
    " returning id"
)

# Pitfall 5: частичный индекс interaction_tenant_channel_external_uq требует
# предиката в conflict target — WHERE external_id IS NOT NULL обязателен.
_INSERT_INTERACTION_SQL: Final[LiteralString] = (
    "insert into public.interaction"
    " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
    "  subject, body, record_class, external_id)"
    " values (%s, %s, %s, %s, 'email', %s, %s, %s, %s, 'observed', %s)"
    " ON CONFLICT (tenant_id, channel, external_id) WHERE external_id IS NOT NULL DO NOTHING"
    " returning id"
)

_EXISTING_INTERACTION_SQL: Final[LiteralString] = (
    "select id from public.interaction where channel = 'email' and external_id = %s"
)

_LINK_INTERACTION_SQL: Final[LiteralString] = (
    "update app.mail_message set interaction_id = %s where id = %s"
)

# Частичный уникальный индекс triage_item_open_uq — предикат обязателен по той
# же причине, что у interaction (Pitfall 5).
_INSERT_TRIAGE_SQL: Final[LiteralString] = (
    "insert into app.triage_item (id, tenant_id, mail_message_id, status)"
    " values (%s, %s, %s, 'open')"
    " ON CONFLICT (tenant_id, mail_message_id) WHERE status = 'open' DO NOTHING"
)

# Спаны активной версии нарезки — вход индекса ASK (CHAN-01: «событие истории
# — он же вход в индекс»). Форма колонок — та же, что у писателя сида
# (seed/loader.py::_ACTIVE_SPAN_INSERT): чанкер ОДИН (corecrm.app.chunking,
# D-11), и второй формы вставки его результата быть не должно. Оба докстринга
# дерева называют приёмник почты вторым писателем этой таблицы заранее
# (chunking.py: «звать его будут двое», loader.py: «писателем … станет приёмник
# почты») — эта вставка исполняет записанное решение, а не заводит новое.
# Идемпотентность держится выше по цепочке: конфликт mail_message/interaction
# останавливает record_mail ДО спанов, поэтому детерминированный ключ спана
# (uuid5 от source_id|ord|version) в повторный INSERT не приезжает.
_INSERT_SPAN_SQL: Final[LiteralString] = (
    "insert into public.content_span"
    " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
    "  record_class, char_from, char_to, quote, text, created_at)"
    " values (%s, %s, 'email', %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s)"
)

# Имя лица для augmentation спана («тема · дата словами · отправитель ·
# направление», D-03) — тем же источником, что у писателя сида: contact.full_name.
_CONTACT_NAME_SQL: Final[LiteralString] = "select full_name from public.contact where id = %s"

# Тот же состав колонок, что у _FEED_SQL шины (bus.py::_write_feed), плюс два
# отличия письма: occurred_at — из письма, а не now(); group_id — тред (CHAN-04).
#
# ТРЕТЬИМ отличием был `source_id`: шина его не писала вовсе, и сказано это было
# здесь же — «у шины source_kind её не имеет». План 08-07 закрыл D-08-08, и
# утверждение стало неверным дважды: колонка у шины есть, и адрес по ней едет.
# Правится тем же коммитом, потому что само оно не покраснело бы ничем.
# actor_kind='system': письмо записал контур, не человек; actor_id и action_id
# пусты — действия в журнале за наблюдённым фактом нет.
_INSERT_FEED_SQL: Final[LiteralString] = (
    "insert into public.history_event"
    " (id, tenant_id, client_id, occurred_at, source_kind, source_id, action_id,"
    "  actor_kind, actor_id, record_class, title, body, tool, payload, group_id)"
    " values (%s, %s, %s, %s, 'interaction', %s, null, 'system', null, 'observed',"
    "  %s, %s, null, %s::jsonb, %s)"
)

# Слияние тредов (JWZ, мост-письмо): group_id обновляем у ДВУХ таблиц, где
# колонка существует, — провенанса и ленты. У public.interaction собственного
# group_id нет (ревизия 0003, и 0013 его не добавляла): тред взаимодействия
# читается через его строку ленты. Обновляемость ленты ровно по этой колонке —
# осознанное ослабление 03-02 (Pitfall 4).
_MERGE_MAIL_SQL: Final[LiteralString] = (
    "update app.mail_message set group_id = %s where group_id = any(%s)"
)
_MERGE_FEED_SQL: Final[LiteralString] = (
    "update public.history_event set group_id = %s where group_id = any(%s)"
)


async def _contact_name(uow: UnitOfWork, contact_id: UUID | None) -> str | None:
    """Имя лица для augmentation спана — или ``None``, когда лица нет.

    Тот же источник, что у писателя сида (``nullif(btrim(full_name), '')`` в
    ``_ACTIVE_INTERACTIONS``): augmentation обязана быть одной формы на оба
    пути записи, иначе BM25 видел бы два разных «отправителя» одного человека.
    """
    if contact_id is None:
        return None
    cursor = await uow.execute(_CONTACT_NAME_SQL, (str(contact_id),))
    row = await cursor.fetchone()
    name = "" if row is None else str(row[0] or "").strip()
    return name or None


async def _write_spans(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    interaction_id: UUID,
    client_id: UUID,
    occurred: datetime,
    subject: str | None,
    body: str,
    sender: str | None,
    direction: str,
) -> None:
    """Спаны активной версии для нового взаимодействия — вход индекса ASK.

    Зовётся ТОЛЬКО после успешного INSERT взаимодействия (не на конфликте):
    цепочка первого учёта уже записала спаны, и повторная вставка упёрлась бы
    в детерминированный первичный ключ. Пустое чистое тело даёт ноль спанов —
    это то самое состояние «письмо, чьё чистое тело пусто» из WR-04, и оно
    честно отличимо от пустого архива на поверхности ASK.
    """
    for span in chunk_record(
        source_id=interaction_id,
        raw_body=body,
        occurred_at=occurred,
        subject=subject,
        sender=sender,
        direction=direction,
    ):
        await uow.execute(
            _INSERT_SPAN_SQL,
            (
                str(span.id),
                str(tenant_id),
                str(interaction_id),
                span.ord,
                span.chunker_version,
                str(client_id),
                span.char_from,
                span.char_to,
                span.quote,
                span.text,
                occurred,
            ),
        )


def _preview(body: str) -> str:
    """Превью тела для строки ленты: первые строки, без хвоста."""
    return body[:BODY_PREVIEW_CHARS]


def _title(subject_raw: str | None) -> str:
    """Заголовок строки ленты. title NOT NULL — пустая тема называется вслух."""
    return subject_raw or "(без темы)"


async def record_mail(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    mailbox_id: UUID,
    folder: str,
    uid: int,
    parsed: ParsedMail,
    internal_date: datetime | None,
    direction: str,
    rules: Sequence[NoiseRule],
    known: KnownThreads,
    new_group_id: UUID,
    identity_lookup: IdentityLookup,
    origin: EventOrigin = CHANNEL_ORIGIN,
) -> RecordedMail | None:
    """Цепочка Pattern 1 в одной транзакции вызывающего. Функция — одна.

    Возвращает ``None``, если письмо уже записано (конфликт по
    ``external_key``): ресинк и повторный проход приходят сюда же и уходят
    ни с чем — это и есть CHAN-02. ``new_group_id`` — кандидат id новой
    группы; генерирует его вызывающий (ingest — uuid4, сид — uuid5), сам
    модуль идентификаторов групп не производит (контракт 03-04).

    ``origin`` — происхождение взаимодействия для события ``interaction.created``
    (см. :class:`EventOrigin`). Умолчание — приём канала; команда ``email.send``
    передаёт актора СВОЕЙ транзакции, потому что письмо, отправленное агентом,
    порождает взаимодействие на его глубине, а не на нулевой.
    """
    classification = classify(
        parsed, direction=direction, identity_lookup=identity_lookup, rules=rules
    )
    occurred = parsed.date_hdr or internal_date
    if occurred is None:
        # Date-заголовка нет и INTERNALDATE не приехал — это не письмо, а
        # аномалия протокола: молча датировать «сейчас» значило бы сломать
        # детерминизм контура и спрятать дефект адаптера.
        raise ValueError("письму нечем датироваться: нет ни Date-заголовка, ни INTERNALDATE")
    subject_norm = normalize_subject(parsed.subject_raw)
    verdict = resolve_group(
        references=parsed.references,
        subject_norm=subject_norm,
        client_id=classification.client_id,
        occurred_at=occurred,
        known=known,
        new_group_id=new_group_id,
    )

    mail_message_id = uuid.uuid4()
    cursor = await uow.execute(
        _INSERT_MAIL_SQL,
        (
            str(mail_message_id),
            str(tenant_id),
            str(mailbox_id),
            folder,
            uid,
            parsed.external_key,
            parsed.message_id,
            parsed.in_reply_to,
            list(parsed.references),
            parsed.subject_raw,
            subject_norm,
            parsed.from_addr,
            list(parsed.to_addrs),
            parsed.date_hdr,
            internal_date,
            # T-03-06-02: тело врага усечено потолком; заголовки уже сужены до
            # HEADER_SUBSET на разборе (T-03-06-03, константа в parse.py).
            parsed.body_text[:MAX_BODY_CHARS],
            json.dumps(dict(parsed.headers), ensure_ascii=False),
            classification.label,
            str(classification.noise_rule_id) if classification.noise_rule_id else None,
            str(verdict.group_id),
        ),
    )
    if await cursor.fetchone() is None:
        # Письмо уже записано прежним проходом — вся цепочка уже случилась
        # тогда; вторая попытка не пишет НИЧЕГО (CHAN-02).
        return None

    # Мост-слияние применяется к каждому ЗАПИСАННОМУ письму, включая шум и
    # триаж: знание «эти группы — один тред» реально независимо от того, куда
    # письмо классифицировано.
    if verdict.merge_from:
        losers = [str(group) for group in verdict.merge_from]
        await uow.execute(_MERGE_MAIL_SQL, (str(verdict.group_id), losers))
        await uow.execute(_MERGE_FEED_SQL, (str(verdict.group_id), losers))

    if classification.label == "noise":
        # Провенанс сохранён (переклассифицируем в триаже), история чиста.
        return RecordedMail(mail_message_id, None, verdict.group_id, "noise")

    if classification.label == "triage":
        await uow.execute(
            _INSERT_TRIAGE_SQL, (str(uuid.uuid4()), str(tenant_id), str(mail_message_id))
        )
        return RecordedMail(mail_message_id, None, verdict.group_id, "triage")

    interaction_id = uuid.uuid4()
    body = parsed.body_text[:MAX_BODY_CHARS]
    cursor = await uow.execute(
        _INSERT_INTERACTION_SQL,
        (
            str(interaction_id),
            str(tenant_id),
            str(classification.client_id),
            # Лицо бывает неизвестно (email.send адресату без identity):
            # NULL, а не строка "None", — колонка nullable по 0003.
            str(classification.contact_id) if classification.contact_id else None,
            direction,
            occurred,
            parsed.subject_raw,
            body,
            parsed.external_key,
        ),
    )
    if await cursor.fetchone() is None:
        # Взаимодействие уже учтено (email.send записал его в своей команде,
        # сейчас то же письмо пришло Sent-сканом): ленты и события НЕ будет —
        # они были при первом учёте. Провенанс связывается со существующей
        # строкой — след письма без ссылки неполон.
        cursor = await uow.execute(_EXISTING_INTERACTION_SQL, (parsed.external_key,))
        row = await cursor.fetchone()
        existing = UUID(str(row[0])) if row is not None else None
        if existing is not None:
            await uow.execute(_LINK_INTERACTION_SQL, (str(existing), str(mail_message_id)))
        return RecordedMail(mail_message_id, existing, verdict.group_id, "history")

    await uow.execute(_LINK_INTERACTION_SQL, (str(interaction_id), str(mail_message_id)))

    # Вход индекса ASK: спаны активной версии в ТОЙ ЖЕ транзакции, что
    # взаимодействие. Событие outbox ниже доводит клиента до пересборки store
    # (03-08/03-11), а пересборка читает ровно эти строки (corpus_for воркера)
    # — без них «письмо за минуты доезжает до ASK» не имело бы носителя.
    await _write_spans(
        uow,
        tenant_id=tenant_id,
        interaction_id=interaction_id,
        # classify отдаёт label='history' только с клиентом (IdentityMatch.client_id
        # обязателен); тип Classification этого не кодирует — сужение здесь.
        client_id=classification.client_id,  # type: ignore[arg-type]
        occurred=occurred,
        subject=parsed.subject_raw,
        body=body,
        sender=await _contact_name(uow, classification.contact_id),
        direction=direction,
    )

    await uow.execute(
        _INSERT_FEED_SQL,
        (
            str(uuid.uuid4()),
            str(tenant_id),
            str(classification.client_id),
            occurred,
            str(interaction_id),
            _title(parsed.subject_raw),
            _preview(parsed.body_text),
            json.dumps(
                {
                    "channel": "email",
                    "direction": direction,
                    "from_addr": parsed.from_addr,
                    "message_id": parsed.message_id,
                },
                ensure_ascii=False,
            ),
            str(verdict.group_id),
        ),
    )

    # Outbox — строго существующей функцией: она и есть контракт «событие в
    # той же транзакции, что изменение» (докстрока app/outbox.py).
    await publish(
        uow,
        tenant=TenantId(tenant_id),
        subject=INTERACTION_CREATED,
        payload={
            "interaction_id": str(interaction_id),
            "client_id": str(classification.client_id),
            "action_id": None,
            # Актор и глубина — вход предела каскада (AGENT-11). Читает их
            # консюмер агента; консюмер индексации берёт только client_id и
            # расширением не задет (узел test_agent_trigger.py).
            PAYLOAD_ACTOR_KIND: origin.actor_kind,
            PAYLOAD_DEPTH: origin.depth,
        },
    )
    return RecordedMail(mail_message_id, interaction_id, verdict.group_id, "history")


# ---------------------------------------------------------------------------
# record_attached_group: триаж-решение делает записанное письмо историей
# ---------------------------------------------------------------------------

#: Папка исходящих. То же правило, что в ``cli._ingest_folder``: направление
#: письма выводится из папки, потому что собственной колонки direction у
#: ``app.mail_message`` нет — до привязки письмо взаимодействия не имеет.
SENT_FOLDER: Final = "Sent"

_GROUP_TARGET_SQL: Final[LiteralString] = (
    "select group_id, from_addr from app.mail_message where id = %s"
)

# Захватываются письма ТОГО ЖЕ отправителя-адреса: identity создаётся у одного
# адреса, и чужие письма группы (исторический сосед по цепочке) человеку не
# приписываются. classification IN ('triage','noise') — уже привязанные
# ('history') не трогаются: их цепочка случилась при первом учёте.
_GROUP_MEMBERS_SQL: Final[LiteralString] = (
    "select id, folder, subject_raw, body_text, external_key, from_addr, message_id,"
    "       coalesce(date_hdr, internal_date) as occurred, group_id"
    "  from app.mail_message"
    " where group_id = %s and from_addr = %s"
    "   and classification in ('triage','noise')"
    " order by coalesce(date_hdr, internal_date), id"
)

_PROMOTE_MAIL_SQL: Final[LiteralString] = (
    "update app.mail_message set classification = 'history', interaction_id = %s where id = %s"
)

# Тот же состав колонок, что у _INSERT_FEED_SQL, с одним отличием: action_id —
# параметр, а не null. Письмо стало историей РЕШЕНИЕМ человека, и строка ленты
# несёт номер этого действия: по нему видно, почему письмо здесь, и им же
# лента нового клиента собирается одной единицей отката. actor_kind остаётся
# 'system': письмо записал контур, отправителя актором решение не делает.
_ATTACH_FEED_SQL: Final[LiteralString] = (
    "insert into public.history_event"
    " (id, tenant_id, client_id, occurred_at, source_kind, source_id, action_id,"
    "  actor_kind, actor_id, record_class, title, body, tool, payload, group_id)"
    " values (%s, %s, %s, %s, 'interaction', %s, %s, 'system', null, 'observed',"
    "  %s, %s, null, %s::jsonb, %s)"
)


async def record_attached_group(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    mail_message_id: UUID,
    client_id: UUID,
    contact_id: UUID,
    action_id: int,
    origin: EventOrigin,
) -> list[UUID]:
    """Группа письма становится историей клиента — тем же контрактом CHAN-01.

    Вторая (и последняя) публичная функция цепочки: :func:`record_mail` пишет
    письмо, которого ещё не было, эта — превращает в историю УЖЕ записанные
    письма (триаж и шум), когда человек привязал их командой ``triage.attach``
    или ``triage.new_client`` (план 03-09). Состав хвоста тот же — interaction
    → history_event → outbox, — те же ON CONFLICT-предикаты (Pitfall 5), та же
    транзакция вызывающего: привязка либо случилась целиком, либо не случилась.

    Захват всей группы — несущая часть решения: привязка одного письма из
    цепочки, оставившая остальные в очереди, дала бы разорванный тред в ленте
    (UI-SPEC: «письмо (и вся его цепочка) становится историей клиента»).
    Захват noise-членов группы не нарушает критерий 5 фазы: критерий запрещает
    АВТОМАТИЧЕСКОЕ попадание шума в историю, а сюда группа приходит явным
    человеческим решением.
    """
    cursor = await uow.execute(_GROUP_TARGET_SQL, (str(mail_message_id),))
    target = await cursor.fetchone()
    if target is None:
        # Вызывающая команда проверяет письмо ДО вызова; исчезнуть между её
        # SELECT и этим оно не может (одна транзакция) — это дефект, не отказ.
        raise LookupError("письмо группы не найдено в транзакции привязки")
    group_id, address = UUID(str(target[0])), str(target[1])

    cursor = await uow.execute(_GROUP_MEMBERS_SQL, (str(group_id), address))
    members = await cursor.fetchall()

    # Имя лица — один SELECT на группу: augmentation спанов одна на всех членов.
    sender = await _contact_name(uow, contact_id)

    recorded: list[UUID] = []
    for member in members or []:
        (
            member_id,
            folder,
            subject_raw,
            body_text,
            external_key,
            from_addr,
            message_id,
            occurred,
            member_group,
        ) = member
        if occurred is None:
            # Та же аномалия, что у record_mail: письмо без единой даты не
            # записывается — а записанное без даты означает дефект ingest'а.
            raise ValueError("письму группы нечем датироваться: нет ни Date, ни INTERNALDATE")
        direction = "out" if str(folder) == SENT_FOLDER else "in"
        subject = None if subject_raw is None else str(subject_raw)
        body = ("" if body_text is None else str(body_text))[:MAX_BODY_CHARS]

        interaction_id = uuid.uuid4()
        cursor = await uow.execute(
            _INSERT_INTERACTION_SQL,
            (
                str(interaction_id),
                str(tenant_id),
                str(client_id),
                str(contact_id),
                direction,
                occurred,
                subject,
                body,
                str(external_key),
            ),
        )
        if await cursor.fetchone() is None:
            # Взаимодействие уже учтено (email.send записал его своей командой):
            # ленты и события НЕ будет — они были при первом учёте. Провенанс
            # связывается с существующей строкой, класс письма выправляется.
            cursor = await uow.execute(_EXISTING_INTERACTION_SQL, (str(external_key),))
            row = await cursor.fetchone()
            existing = str(row[0]) if row is not None else None
            await uow.execute(_PROMOTE_MAIL_SQL, (existing, str(member_id)))
            continue

        await uow.execute(_PROMOTE_MAIL_SQL, (str(interaction_id), str(member_id)))

        # Тот же вход индекса, что у record_mail: письмо, ставшее историей
        # решением человека, обязано доехать до корпуса ASK тем же способом.
        await _write_spans(
            uow,
            tenant_id=tenant_id,
            interaction_id=interaction_id,
            client_id=client_id,
            occurred=occurred,
            subject=subject,
            body=body,
            sender=sender,
            direction=direction,
        )

        await uow.execute(
            _ATTACH_FEED_SQL,
            (
                str(uuid.uuid4()),
                str(tenant_id),
                str(client_id),
                occurred,
                str(interaction_id),
                action_id,
                _title(subject),
                _preview("" if body_text is None else str(body_text)),
                json.dumps(
                    {
                        "channel": "email",
                        "direction": direction,
                        "from_addr": str(from_addr),
                        "message_id": None if message_id is None else str(message_id),
                    },
                    ensure_ascii=False,
                ),
                str(member_group),
            ),
        )
        await publish(
            uow,
            tenant=TenantId(tenant_id),
            subject=INTERACTION_CREATED,
            payload={
                "interaction_id": str(interaction_id),
                "client_id": str(client_id),
                "action_id": action_id,
                # То же, что у record_mail: происхождение приезжает от актора
                # команды триажа, а не литералом «человек» — с фазы 6 эту
                # команду может исполнить агент.
                PAYLOAD_ACTOR_KIND: origin.actor_kind,
                PAYLOAD_DEPTH: origin.depth,
            },
        )
        recorded.append(interaction_id)
    return recorded


# ---------------------------------------------------------------------------
# process_one: разбор + выборки известного, затем record_mail
# ---------------------------------------------------------------------------

#: Лицо и клиент по адресу письма. Сравнение — по ключу точки
#: ``identity.canonicalize`` (``match_key``, план ``12-13``); печать — ``value``.
#: Проба — ключ адреса, вычисленный реализацией контура
#: (:func:`~corecrm.app.identity_keys.canonicalizer_for`) ПОСЛЕ нижнего регистра
#: разбора; без реализации ключ равен значению, и сравнение то же, что до точки.
_IDENTITY_SQL: Final[LiteralString] = (
    "select i.contact_id, c.client_id"
    "  from public.identity as i"
    "  join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
    " where i.kind = 'email' and i.match_key = %s and c.client_id is not null"
    " limit 1"
)

_KNOWN_GROUPS_SQL: Final[LiteralString] = (
    "select message_id, group_id from app.mail_message where message_id = any(%s)"
)

# Самое свежее письмо клиента с той же нормализованной темой в окне: тред
# читается через провенанс (mail_message → interaction → client), потому что
# client_id письма живёт на interaction, а group_id — на mail_message.
_KNOWN_SUBJECT_SQL: Final[LiteralString] = (
    "select m.group_id"
    "  from app.mail_message as m"
    "  join public.interaction as i"
    "    on i.tenant_id = m.tenant_id and i.id = m.interaction_id"
    " where i.client_id = %s and m.subject_norm = %s"
    "   and coalesce(m.date_hdr, m.internal_date) >= %s"
    " order by coalesce(m.date_hdr, m.internal_date) desc"
    " limit 1"
)


@dataclass(frozen=True)
class _KnownSnapshot:
    """Снимок известных тредов, снятый ДО ``resolve_group``.

    ``resolve_group`` — чистая синхронная функция, а порт БД асинхронный,
    поэтому выборки выполняются заранее: карта групп по всем references
    письма одним запросом и один subject-fallback по уже известному ключу.
    ``group_by_subject`` сверяет аргументы с ключом снимка — расхождение
    означало бы, что resolve_group спросил не то, что мы предвыбрали, и
    честный ответ на такой вопрос — «неизвестно», а не устаревший снимок.
    """

    by_message_id: Mapping[str, UUID]
    subject_key: tuple[UUID, str, datetime] | None
    subject_group: UUID | None

    def group_by_message_id(self, message_id: str) -> UUID | None:
        return self.by_message_id.get(message_id)

    def group_by_subject(self, client_id: UUID, subject_norm: str, since: datetime) -> UUID | None:
        if self.subject_key == (client_id, subject_norm, since):
            return self.subject_group
        return None


async def _load_known(
    uow: UnitOfWork,
    *,
    references: Sequence[str],
    client_id: UUID | None,
    subject_norm: str,
    occurred_at: datetime | None,
) -> _KnownSnapshot:
    """Две выборки контракта ``KnownThreads`` — под RLS транзакции письма."""
    by_message_id: dict[str, UUID] = {}
    tail = list(references[-MAX_REFERENCES:])
    if tail:
        cursor = await uow.execute(_KNOWN_GROUPS_SQL, (tail,))
        rows = await cursor.fetchall()
        by_message_id = {str(row[0]): UUID(str(row[1])) for row in rows or []}

    subject_key: tuple[UUID, str, datetime] | None = None
    subject_group: UUID | None = None
    if client_id is not None and subject_norm and occurred_at is not None:
        since = occurred_at - SUBJECT_FALLBACK_WINDOW
        subject_key = (client_id, subject_norm, since)
        cursor = await uow.execute(_KNOWN_SUBJECT_SQL, (str(client_id), subject_norm, since))
        row = await cursor.fetchone()
        subject_group = UUID(str(row[0])) if row is not None else None

    return _KnownSnapshot(
        by_message_id=by_message_id, subject_key=subject_key, subject_group=subject_group
    )


async def process_one(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    mailbox_id: UUID,
    folder: str,
    uid: int,
    raw: bytes,
    internal_date: datetime | None,
    direction: str,
    rules: Sequence[NoiseRule],
    new_group_id: UUID,
    bound: IdentityMatch | None = None,
    origin: EventOrigin = CHANNEL_ORIGIN,
) -> RecordedMail | None:
    """Одно письмо целиком: parse → identity → known → record_mail.

    Вызывается ingest-циклом на КАЖДОЕ письмо в его собственной транзакции;
    курсор продвигает вызывающий, после commit'а этой транзакции (Pattern 2).

    ``bound`` — привязка, известная вызывающему ДО разбора: команда
    ``email.send`` (план 03-10) получает клиента аргументом от человека, и
    гадать по identity адресата ей не о чем — письмо становится историей
    ровно того клиента, которому его отправили. Ingest и Sent-скан ``bound``
    не передают: их привязка — только совпадение ключа идентичности
    (``match_key`` точки ``identity.canonicalize``; печать — ``value``; без
    реализации контура ключ равен значению — точное совпадение, locked
    decision «over-merge дороже under-merge»).
    """
    parsed = parse_mail(raw)
    address = match_address(parsed, direction)

    found: IdentityMatch | None = bound
    if found is None and address:
        # Реализация контура — один раз на письмо (у письма своя транзакция);
        # привязка ``bound`` (``email.send``) поиска не делает вовсе.
        canonicalize = await canonicalizer_for(uow)
        key = key_of(canonicalize, "email", address)
        if key is not None:
            cursor = await uow.execute(_IDENTITY_SQL, (key,))
            row = await cursor.fetchone()
            if row is not None:
                found = IdentityMatch(contact_id=UUID(str(row[0])), client_id=UUID(str(row[1])))

    # occurred=None не датирует письмо здесь: record_mail откажет громко (см.
    # его докстроку), а subject-fallback без даты просто не предвыбирается.
    occurred = parsed.date_hdr or internal_date
    subject_norm = normalize_subject(parsed.subject_raw)
    known = await _load_known(
        uow,
        references=parsed.references,
        client_id=found.client_id if found is not None else None,
        subject_norm=subject_norm,
        occurred_at=occurred,
    )

    def _prefetched(asked: str) -> IdentityMatch | None:
        return found if asked == address else None

    return await record_mail(
        uow,
        tenant_id=tenant_id,
        mailbox_id=mailbox_id,
        folder=folder,
        uid=uid,
        parsed=parsed,
        internal_date=internal_date,
        direction=direction,
        rules=rules,
        known=known,
        new_group_id=new_group_id,
        identity_lookup=_prefetched,
        origin=origin,
    )
