"""``email.send`` — исходящее письмо как команда слоя команд (CHAN-03).

Аудит, идемпотентность и откат приезжают от шины бесплатно; след письма в
истории — контрактом CHAN-01 через ту же цепочку, которой ходят ingest и
Sent-скан (``app/mail/ingest.py``). Мессенджеры фазы 7 получат исходящее тем
же образцом.

**Порядок эффектов — Pattern 4 (03-RESEARCH), принят дословно:**

1. проверка клиента (SELECT — ``SubjectNotFound``);
2. конфиг ящика тенанта из ``app.mailbox``;
3. ``make_msgid`` → Message-ID (он же ``external_id``);
4. ``EmailMessage`` — заголовки ТОЛЬКО его API (T-03-10-01);
5. SMTP-передача — отказ SMTP = отказ команды, в БД не записано НИЧЕГО
   (T-03-10-02: «отправлено» в истории обязано означать «ушло»);
6. APPEND тех же байтов в Sent;
7. в транзакции команды — цепочка CHAN-01 (mail_message → interaction →
   history_event → outbox); commit делает шина.

**Почему commit ПОСЛЕ отправки, а отказ зеркала (шаг 6) не роняет команду.**
Краш между APPEND и commit самовосстанавливается: Sent-скан увидит письмо с
этим Message-ID и создаст interaction (upsert по ``external_key``). Обратный
порядок дал бы «записано, но не отправлено» без механизма починки. А после
шага 5 письмо УЖЕ у адресата — истина важнее зеркала ящика: отказ APPEND
логируется, но команда обязана дописать историю, иначе лента врёт умолчанием.
Поэтому шаг 6 накрыт широким перехватом намеренно: ЛЮБОЙ отказ зеркала —
транспортный или протокольный — не повод потерять след ушедшего письма.

**Внешние эффекты — через порт ``ctx.mail`` (механизм «порт в ctx»).**
Слою ``app`` адаптеры недоступны по контракту слоёв, а запись этого модуля в
исключения import-linter протащила бы SMTP-пакет в граф импортов ``app``
транзитивно (довод — докстрока ``corecrm.app.ports.MailGateway``). Порт кладёт
в контекст поверхность ``api``; шина его не трогает.

**Обратимость: ``COMPENSATABLE`` без зарегистрированной компенсации.**
Внешний эффект случился — письмо ушло, обратный дифф его не вернёт; это
ровно тот случай, которым enum объясняет своё значение «нужна компенсация».
Компенсации (письма-отзыва) в MVP нет, ``@compensates`` не объявлен — откат
честно отказывает текстом ``NOT_REVERSIBLE`` (``action_revert``: компенсируемая
команда без компенсации необратима). Письмо необратимо, и это записано здесь.

**Обработчик возвращает ``None`` — строки ленты от шины не будет, и это
решение, а не пропуск.** След письма в ленте — строка ``history_event``
c ``source_kind='interaction'``, которую пишет цепочка CHAN-01 (как у
входящих). Вторая строка «действие email.send» рядом с ней — то самое двоение
одного факта в главном виджете, от которого правило единственного писателя
и защищает; у отправленного письма факт один — само письмо.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Final, LiteralString
from uuid import UUID

from pydantic import Field, field_validator

from corecrm.app.bus import CommandContext, CommandRejected, SubjectNotFound, handles
from corecrm.app.commands.base import (
    Command,
    CommandMeta,
    FeedFacts,
    Reversibility,
    Subject,
    register,
)
from corecrm.app.identity_keys import canonicalizer_for, key_of
from corecrm.app.mail.ingest import SENT_FOLDER, EventOrigin, IdentityMatch, process_one
from corecrm.app.ports import MailUnavailable
from corecrm.domain.ids import ClientId
from corecrm.logging import get_logger

__all__ = [
    "CRM_ORIGIN_UID",
    "INVALID_ADDRESS",
    "MAILBOX_NOT_CONNECTED",
    "MAX_ADDR_LENGTH",
    "MAX_BODY_LENGTH",
    "MAX_SUBJECT_LENGTH",
    "REPLY_TARGET_UNKNOWN",
    "SMTP_REFUSED",
    "SendEmail",
    "send_email",
]

log = get_logger("corecrm.email.send")

#: Отказ, когда у тенанта нет включённого ящика. Подключение ящика — конфиг
#: тенанта (строка ``app.mailbox``), UI-мастера в фазе нет — locked decision.
MAILBOX_NOT_CONNECTED: Final = "Почтовый ящик не подключён"

#: Отказ SMTP. Один текст на транспорт и протокол: для человека оба означают
#: «письмо не ушло, в истории его нет» — детали в логе, не в ответе.
SMTP_REFUSED: Final = "Письмо не отправлено: почтовый сервер недоступен или отверг отправку"

#: Ответ в цепочку невозможен: у взаимодействия нет письма-провенанса — либо
#: взаимодействие не почтовое, либо оно не этого клиента, либо его нет вовсе.
#: Текст один на все причины: различие раскрыло бы существование чужой записи
#: (D-18, правило 4).
REPLY_TARGET_UNKNOWN: Final = "Ответить нечему: у этого взаимодействия нет письма"

#: Отказ валидации адреса. Свой текст, а не текст stdlib: сообщение парсера
#: цитирует ввод целиком и меняется между версиями Python.
INVALID_ADDRESS: Final = "Адрес получателя не похож на email"

#: Потолок адреса: 64 (local) + 1 (@) + 255 (domain) — RFC 3696 erratum 1690.
MAX_ADDR_LENGTH: Final = 320

#: Потолок темы. RFC 5322 ограничивает строку заголовка 998 символами до
#: фолдинга; 500 — с запасом ниже и на порядок больше деловой темы. Тема уезжает
#: в бессрочный ``action_log.params`` — потолок стережёт журнал, как
#: ``MAX_NOTE_LENGTH`` у заметки.
MAX_SUBJECT_LENGTH: Final = 500

#: Потолок тела — 10× заметки: письмо длиннее заметки бывает законно (цитаты,
#: реквизиты), но «вставил весь договор» так же раздувает бессрочный журнал.
MAX_BODY_LENGTH: Final = 100_000

#: UID провенанс-строки письма, записанного командой, а не IMAP-проходом:
#: настоящий UID известен только серверу ящика. Sent-скан, встретив то же
#: письмо, упрётся в конфликт по ``external_key`` и строку не тронет — ноль
#: остаётся объявленной меткой «родилось в CRM».
CRM_ORIGIN_UID: Final = 0

_CLIENT_SQL: Final[LiteralString] = (
    "select 1 from public.client where id = %s and archived_at is null"
)

# Первый включённый ящик тенанта (RLS сузит до своего тенанта). Порядок несущий:
# без него «какой ящик отправляет» зависело бы от плана запроса.
_MAILBOX_SQL: Final[LiteralString] = (
    "select id, imap_host, imap_port, imap_security, smtp_host, smtp_port,"
    " address, username, password_file"
    " from app.mailbox where enabled order by created_at, id limit 1"
)

# Лицо адресата — ТОЛЬКО среди контактов клиента команды: identity того же
# адреса у чужого клиента не делает письмо письмом тому лицу (совпадение
# ключа — привязка, а не догадка). Сравнение — по ключу точки
# ``identity.canonicalize`` (``match_key``, план ``12-13``); печать — ``value``.
_RECIPIENT_SQL: Final[LiteralString] = (
    "select i.contact_id"
    "  from public.identity as i"
    "  join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
    " where i.kind = 'email' and i.match_key = %s and c.client_id = %s"
    " limit 1"
)

# Провенанс письма отвечаемого взаимодействия — с проверкой, что оно этого же
# клиента (References чужого треда слили бы группы разных клиентов).
_REPLY_SOURCE_SQL: Final[LiteralString] = (
    "select m.message_id, m.references_ids"
    "  from app.mail_message as m"
    "  join public.interaction as i"
    "    on i.tenant_id = m.tenant_id and i.id = m.interaction_id"
    " where m.interaction_id = %s and i.client_id = %s"
    " order by m.created_at"
    " limit 1"
)


@register
class SendEmail(Command):
    """Отправить письмо клиенту с подключённого ящика тенанта."""

    client_id: ClientId
    to_addr: str = Field(
        min_length=3,
        max_length=MAX_ADDR_LENGTH,
        description="Адрес получателя. Один, без display-name.",
    )
    subject: str = Field(
        min_length=1,
        max_length=MAX_SUBJECT_LENGTH,
        description="Тема письма.",
    )
    body: str = Field(
        min_length=1,
        max_length=MAX_BODY_LENGTH,
        description="Текст письма. Попадает в историю клиента как наблюдение.",
    )
    in_reply_to_interaction_id: UUID | None = Field(
        default=None,
        description="Ответ в цепочку: References наследуются из письма этого взаимодействия.",
    )

    @field_validator("to_addr")
    @classmethod
    def _address_is_wellformed(cls, value: str) -> str:
        """Адрес разбирается stdlib-парсером, а не своим регэкспом.

        ``EmailStr`` pydantic не берётся: он тянет пакет ``email-validator``,
        которого в поставке нет, а план 03-10 пакетов не ставит (T-03-10-SC).
        ``Address(addr_spec=...)`` из ``email.headerregistry`` отвергает и
        мусор, и CR/LF — первый рубеж T-03-10-01; второй — сам ``EmailMessage``,
        который не принимает перевод строки ни в одном заголовке.
        """
        cleaned = value.strip()
        try:
            parsed = Address(addr_spec=cleaned)
        except (ValueError, IndexError) as invalid:
            raise ValueError(INVALID_ADDRESS) from invalid
        if not parsed.username or not parsed.domain:
            raise ValueError(INVALID_ADDRESS)
        return cleaned

    @field_validator("subject")
    @classmethod
    def _subject_is_one_line(cls, value: str) -> str:
        """Перевод строки в теме — заготовка CRLF-инъекции, а не тема."""
        if "\r" in value or "\n" in value:
            raise ValueError("Тема письма не может содержать перевод строки")
        return value

    class Meta(CommandMeta):
        name = "email.send"
        surfaces = frozenset({"api", "agent"})
        capability = "email:send"
        # Право сводится к capability целиком: пишет тот, кто видит карточку
        # (RLS) и держит `email:send` (выдано ревизией 0013).
        authorize = None
        # Компенсируемая БЕЗ компенсации ⇒ фактически необратима — см.
        # докстроку модуля: откат отказывает NOT_REVERSIBLE.
        reversibility = Reversibility.COMPENSATABLE
        subject = Subject("client", "client_id")
        idempotency = "required"


def _mailbox_password(path: str) -> str | None:
    """Пароль ящика из файла-секрета; нечитаемый файл — ``None`` (форма cli)."""
    try:
        return Path(path).read_text("utf-8").strip()
    except OSError:
        return None


@handles(SendEmail)
async def send_email(command: SendEmail, ctx: CommandContext) -> FeedFacts | None:
    """Pattern 4 дословно: SMTP → APPEND Sent → цепочка CHAN-01 → commit шиной.

    Возвращает ``None`` намеренно — довод в докстроке модуля: строка ленты
    письма уже написана цепочкой CHAN-01, вторая строка о том же факте — то
    двоение, от которого лента защищена единственным писателем.
    """
    if ctx.mail is None:
        # Дефект сборки поверхности, а не отказ пользователю: команда без
        # порта не имеет права делать вид, что почта «просто недоступна».
        raise RuntimeError(
            "email.send вызван без порта исходящей почты: поверхность обязана "
            "передать MailGateway в CommandBus(mail=...)"
        )

    # (1) Клиент существует и виден. Разница между «нет» и «не видно» наружу
    # не выходит — RLS фильтрует раньше where (форма client_add_note).
    cursor = await ctx.uow.execute(_CLIENT_SQL, (str(command.client_id),))
    if await cursor.fetchone() is None:
        raise SubjectNotFound(f"клиента {command.client_id} нет или он не виден")

    # (2) Конфиг ящика тенанта.
    cursor = await ctx.uow.execute(_MAILBOX_SQL)
    box = await cursor.fetchone()
    if box is None:
        raise CommandRejected(MAILBOX_NOT_CONNECTED)
    (
        mailbox_id,
        imap_host,
        imap_port,
        imap_security,
        smtp_host,
        smtp_port,
        address,
        username,
        password_file,
    ) = box

    to_addr = command.to_addr
    # Identity хранит адреса каноничным нижним регистром (разбор 03-03) —
    # выборка обязана спрашивать тем же регистром.
    to_norm = to_addr.lower()

    # Лицо адресата, если оно заведено у ЭТОГО клиента; письмо без лица —
    # всё ещё история клиента (contact_id остаётся пустым). Ключ адреса — от
    # реализации контура, ПОСЛЕ нижнего регистра; поиск один на команду.
    canonicalize = await canonicalizer_for(ctx.uow)
    key = key_of(canonicalize, "email", to_norm)
    recipient_contact: UUID | None = None
    if key is not None:
        cursor = await ctx.uow.execute(_RECIPIENT_SQL, (key, str(command.client_id)))
        row = await cursor.fetchone()
        recipient_contact = UUID(str(row[0])) if row is not None else None

    # Ответ в цепочку: References/In-Reply-To наследуются из провенанса
    # отвечаемого взаимодействия (правило JWZ: References родителя + его
    # Message-ID). Хранимые значения уже в форме `<...>` (MSGID_RE).
    references: list[str] = []
    in_reply_to: str | None = None
    if command.in_reply_to_interaction_id is not None:
        cursor = await ctx.uow.execute(
            _REPLY_SOURCE_SQL,
            (str(command.in_reply_to_interaction_id), str(command.client_id)),
        )
        parent = await cursor.fetchone()
        if parent is None:
            raise CommandRejected(REPLY_TARGET_UNKNOWN)
        parent_msgid = None if parent[0] is None else str(parent[0])
        references = [str(token) for token in (parent[1] or [])]
        if parent_msgid:
            in_reply_to = parent_msgid
            if parent_msgid not in references:
                references.append(parent_msgid)

    # (3) Message-ID — stdlib-генератором, доменом ящика (Don't Hand-Roll).
    domain_part = str(address).rpartition("@")[2] or None
    message_id = make_msgid(domain=domain_part)

    # (4) Письмо строится ТОЛЬКО API EmailMessage: заголовки не конкатенируются
    # нигде, перевод строки в значении заголовка — ValueError самой библиотеки
    # (T-03-10-01). Date ставится явно: письмо без Date некорректно по RFC 5322,
    # а цепочке CHAN-01 нечем было бы датировать occurred_at.
    occurred = datetime.now(UTC)
    message = EmailMessage()
    message["Message-ID"] = message_id
    message["Date"] = format_datetime(occurred)
    message["From"] = str(address)
    message["To"] = to_addr
    message["Subject"] = command.subject
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    if references:
        message["References"] = " ".join(references)
    message.set_content(command.body)
    raw = bytes(message)

    # (5) SMTP. Отказ = отказ команды: транзакция откатится вместе со строкой
    # действия, домен не тронут (T-03-10-02). Ретраев нет — довод в адаптере.
    try:
        await ctx.mail.submit(message, host=str(smtp_host), port=int(smtp_port))
    except MailUnavailable as refused:
        raise CommandRejected(SMTP_REFUSED) from refused

    # (6) Зеркало в Sent. Письмо УЖЕ ушло — любой отказ зеркала логируется и
    # не роняет команду (широкий перехват намеренный, довод в докстроке
    # модуля); Sent-скан письмо в ящик не вернёт, но история обязана его
    # получить на шаге (7). Содержимого письма и адресов в логе нет.
    password = _mailbox_password(str(password_file))
    if password is None:
        log.warning("email.sent_mirror.password_unreadable")
    else:
        try:
            await ctx.mail.append_sent(
                raw,
                host=str(imap_host),
                port=int(imap_port),
                security=str(imap_security),
                username=str(username),
                password=password,
                folder=SENT_FOLDER,
                dt=occurred,
            )
        except Exception as broken:
            log.warning("email.sent_mirror.failed", error=type(broken).__name__)

    # (7) Цепочка CHAN-01 — ``process_one`` ведёт в ту же ``record_mail``,
    # которой ходят ingest и Sent-скан: mail_message → interaction →
    # history_event → outbox, одна публичная функция на все три пути письма.
    # `bound` несёт клиента из команды: гадать по identity адресата нечего,
    # письмо адресовано ровно этому клиенту. Шумовые правила не применяются —
    # собственное исходящее не бывает автоответчиком самому себе.
    recorded = await process_one(
        ctx.uow,
        tenant_id=UUID(str(ctx.actor.tenant)),
        mailbox_id=UUID(str(mailbox_id)),
        folder=SENT_FOLDER,
        uid=CRM_ORIGIN_UID,
        raw=raw,
        internal_date=occurred,
        direction="out",
        rules=(),
        new_group_id=uuid.uuid4(),
        bound=IdentityMatch(contact_id=recipient_contact, client_id=UUID(str(command.client_id))),
        # Происхождение — актор ЭТОЙ команды: письмо, отправленное агентом
        # (фаза 6), порождает взаимодействие на его глубине, и предел каскада
        # обязан это увидеть. Литерал «система» здесь был бы дырой в AGENT-11.
        origin=EventOrigin.of(ctx.actor),
    )
    if recorded is None:
        # Свежий make_msgid столкнулся по external_key — это не повтор
        # (повторы гасит ключ идемпотентности ДО обработчика), а дефект.
        raise RuntimeError("свежий Message-ID уже занят в mail_message — дефект генерации")

    return None
