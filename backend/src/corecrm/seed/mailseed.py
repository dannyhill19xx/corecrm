"""Почтовый сид: .eml из материала генератора и IMAP APPEND в Dovecot (план 03-07).

**Разделение то же, что между генератором и загрузчиком.** Содержание писем —
кто, кому, что и когда — порождает :func:`corecrm.seed.generator.mail_material`;
этот модуль превращает материал в байты .eml и кладёт их в ящик. Дайджест
набора письма не покрывает (они не строки БД — в базу их приведёт живой
ingest), поэтому детерминизм утверждается напрямую: два прогона генерации с
одним мастер-сидом дают побайтово идентичные письма
(``test_seed_mail_is_deterministic``).

**Случайности здесь нет вовсе.** Message-ID — ``uuid5`` от натурального ключа
письма (:func:`corecrm.seed.rng.id_for`), дата — из материала, APPEND — всегда
с ``dt=`` (иначе сервер ставит ``INTERNALDATE=now()`` и DATA-02 разъезжается
молча — Pitfall 12). AST-скан пакета ``corecrm.seed`` держит запрет ``uuid4``
и системных часов и на этом модуле.

**Идемпотентность — сверкой Message-ID, а не переливкой папки.** Перед APPEND
модуль читает заголовки уже лежащих писем и докладывает только отсутствующие.
Вариант «очистить и перезалить целиком» отвергнут записью: он стирал бы следы
живого ingest'а (флаги ``\\Seen`` после mark_seen) и превращал бы повторный сид
в сброс ящика. Цена выбранного пути честно названа: смена мастер-сида ДОКЛАДЫВАЕТ
письма нового набора к старым, а не заменяет их, — чистый контур при смене сида
получается пересозданием тома ``vmail``, и это осознанная граница, а не дыра.

Импорт ``imap_tools`` напрямую здесь легален (contract ledger плана 03-07):
``seed`` стоит в ``exhaustive_ignores`` контракта слоёв, а контракт 2 ограничивает
только ``corecrm.domain`` и ``corecrm.app`` — тем же образом ``loader`` уже
импортирует ``psycopg``.
"""

from __future__ import annotations

import imaplib
import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Final

from imap_tools import MailBoxUnencrypted
from imap_tools.errors import ImapToolsError

from corecrm.logging import get_logger
from corecrm.seed.generator import Dataset, MailLetter, mail_material
from corecrm.seed.rng import id_for

__all__ = [
    "MailSeedUnavailable",
    "SeedMail",
    "append_mail",
    "build_mail",
    "folder_counts",
    "message_id_for",
]

log = get_logger("corecrm.seed.mail")

#: Домен Message-ID сидовых писем. Отличен от доменов отправителей нарочно:
#: идентификатор письма — вещь ящика-приёмника, а не отправителя, и один домен
#: на все классы писем делает сидовые id узнаваемыми в любом дампе.
_MESSAGE_ID_DOMAIN: Final = "seed.local"

#: Угловые скобки Message-ID в заголовке — RFC 5322 § 3.6.4.
_MSGID_RE: Final = re.compile(r"<[^<>]+>")


class MailSeedUnavailable(RuntimeError):
    """Ящик недоступен по транспорту: письма класть НЕКУДА, и это не «ноль писем».

    Заведено вместе с глаголом ``corecrm mailseed`` (``D35``). Вызывающему нужен
    ровно один вопрос — «дошли до ящика или нет», — а семейство исключений под
    ним состоит из трёх несвязанных ветвей (``OSError`` сокета, ``imaplib``,
    ``imap_tools``), и вызывающий, ловящий их порознь, однажды поймает не все.
    Пропущенная ветвь здесь означает трассировку вместо исполнимого совета.

    **Текст несёт только имя класса причины** — та же дисциплина, что у
    :class:`~corecrm.adapters.imap_client.MailboxUnavailable`: в сообщениях
    транспортных ошибок бывают хосты и адреса, а тексту исключения ехать в лог.
    Координаты ящика называет вызывающий — они у него есть, это его конфиг.
    """


@contextmanager
def _reachable() -> Iterator[None]:
    """Транспортные отказы → :class:`MailSeedUnavailable`; остальное — как есть.

    Три ветви, и каждая наблюдаема: ``OSError`` — неизвестный хост и отказ в
    соединении; ``imaplib.IMAP4.error`` — сервер ответил и отверг; ``ImapToolsError``
    — команда протокола отвергнута (в том числе ``MailboxLoginError``, который
    от ``imaplib`` не наследуется вовсе).
    """
    try:
        yield
    except MailSeedUnavailable:
        raise
    except (OSError, imaplib.IMAP4.error, ImapToolsError) as broken:
        raise MailSeedUnavailable(type(broken).__name__) from broken


def message_id_for(key: str, *, master: int) -> str:
    """Message-ID письма сида — ЕДИНСТВЕННОЕ превращение ключа в идентификатор.

    ``uuid5`` от того же материала, что и всё остальное в сиде (:func:`id_for`):
    тот же мастер-сид — те же идентификаторы, ссылки References между письмами
    резолвятся этой же функцией и не могут разойтись с самими письмами.
    """
    return f"<{id_for('mail', key, master=master)}@{_MESSAGE_ID_DOMAIN}>"


@dataclass(frozen=True, slots=True)
class SeedMail:
    """Письмо сида, готовое к APPEND: байты, папка, дата, флаги."""

    key: str
    kind: str
    folder: str
    message_id: str
    sent_at: datetime
    flags: tuple[str, ...]
    raw: bytes


def _render(letter: MailLetter, *, master: int) -> SeedMail:
    """Байты .eml из материала. Всё детерминировано входом.

    ``EmailMessage`` со стандартной политикой: кириллические display-name
    кодируются RFC 2047, тело — объявленным charset'ом (``windows-1251`` у
    cp1251-кейса даёт ``Content-Type: text/plain; charset="windows-1251"`` и
    8bit-тело — Pitfall 8 наблюдаем на живом парсере).
    """
    message = EmailMessage()
    message["Message-ID"] = message_id_for(letter.key, master=master)
    local_part, _, domain = letter.from_addr.rpartition("@")
    message["From"] = Address(display_name=letter.from_name, username=local_part, domain=domain)
    message["To"] = letter.to_addr
    message["Subject"] = letter.subject
    message["Date"] = format_datetime(letter.sent_at)
    if letter.in_reply_to is not None:
        message["In-Reply-To"] = message_id_for(letter.in_reply_to, master=master)
    if letter.references:
        message["References"] = " ".join(
            message_id_for(reference, master=master) for reference in letter.references
        )
    for name, value in letter.headers:
        message[name] = value
    message.set_content(letter.body, charset=letter.charset)
    return SeedMail(
        key=letter.key,
        kind=letter.kind,
        folder=letter.folder,
        message_id=str(message["Message-ID"]),
        sent_at=letter.sent_at,
        flags=letter.flags,
        raw=bytes(message),
    )


def build_mail(dataset: Dataset) -> tuple[SeedMail, ...]:
    """Все письма сида для набора — материал генератора, отрендеренный в .eml."""
    return tuple(_render(letter, master=dataset.master_seed) for letter in mail_material(dataset))


def _existing_message_ids(mailbox: MailBoxUnencrypted, folder: str) -> set[str]:
    """Message-ID писем, уже лежащих в папке, — одной выборкой заголовков.

    ``mark_seen=False`` несущий: сверка идемпотентности не имеет права метить
    чужие письма прочитанными (тот же довод, что у ingest-адаптера).
    """
    mailbox.folder.set(folder)
    found: set[str] = set()
    for message in mailbox.fetch(headers_only=True, mark_seen=False, bulk=True):
        for value in message.obj.get_all("Message-ID") or []:
            found.update(_MSGID_RE.findall(str(value)))
    return found


def append_mail(
    mails: Sequence[SeedMail],
    *,
    host: str,
    port: int,
    username: str,
    password: str,
) -> dict[str, int]:
    """APPEND писем в ящик; повторный вызов не докладывает ни одного дубля.

    Возвращает число ДОЛОЖЕННЫХ писем по папкам: ноль во всех папках — это
    ответ «всё уже на месте», и вызывающий может сказать об этом вслух.
    ``dt=`` обязателен у каждого APPEND (INTERNALDATE — Pitfall 12); папка
    создаётся при отсутствии (у свежего maildir'а есть только INBOX).

    **Недоступный ящик приезжает :class:`MailSeedUnavailable`, а не сокетным
    исключением** (``D35``): у вызывающего на этот случай есть исполнимый совет,
    и ради него он обязан отличить «ящика нет» от «письма уже там». Обрыв на
    середине потерей не является — сверка Message-ID делает повторный вызов
    доливкой недостающего, а не переливкой папки.
    """
    folders: dict[str, list[SeedMail]] = {}
    for mail in mails:
        folders.setdefault(mail.folder, []).append(mail)

    appended: dict[str, int] = {}
    with _reachable(), MailBoxUnencrypted(host, port).login(username, password) as mailbox:
        for folder, batch in folders.items():
            if not mailbox.folder.exists(folder):
                mailbox.folder.create(folder)
            existing = _existing_message_ids(mailbox, folder)
            count = 0
            for mail in batch:
                if mail.message_id in existing:
                    continue
                mailbox.append(mail.raw, folder, dt=mail.sent_at, flag_set=_flags(mail.flags))
                count += 1
            appended[folder] = count
            log.info(
                "seed.mail.appended",
                folder=folder,
                appended=count,
                already_present=len(batch) - count,
            )
    return appended


def folder_counts(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    folders: Iterable[str],
) -> dict[str, int]:
    """MESSAGES по папкам ящика. Несуществующая папка — ``0``, а не отсутствие ключа.

    Существует ради вопроса, который `D35` назвал неразрешимым: отличить «ingest
    не работает» от «ящик пуст». Ответ на него — ЧИСЛО в ящике рядом с числом в
    наборе, и оба обязан назвать один голос, иначе человек сравнивает вывод
    одной команды с чтением кода другой.

    Ноль вместо пропуска намеренно: отсутствующая ``Sent`` у свежего maildir'а —
    это «писем нет», а не «папку не спросили», и пропуск ключа читался бы вторым
    способом ровно тогда, когда разница важна.
    """
    counted: dict[str, int] = {}
    with _reachable(), MailBoxUnencrypted(host, port).login(username, password) as mailbox:
        for folder in folders:
            if not mailbox.folder.exists(folder):
                counted[folder] = 0
                continue
            counted[folder] = int(mailbox.folder.status(folder)["MESSAGES"])
    return counted


def _flags(flags: tuple[str, ...]) -> list[str] | None:
    """``flag_set`` для imap-tools: пустой список заменяется ``None``.

    Пустой ``flag_set=[]`` и ``None`` для APPEND эквивалентны, но ``None``
    не заставляет сервер разбирать пустой список флагов.
    """
    return list(flags) if flags else None
