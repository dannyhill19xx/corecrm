"""Единственное место продукта, где ``aiosmtplib`` легален.

Контракт 2 ``import-linter`` запрещает ``aiosmtplib`` слоям ``app`` и
``domain`` поимённо (дополнение плана 03-05); контракт 1 держит слои стопкой.
Команда ``email.send`` живёт в ``app`` и получает этот модуль не импортом, а
портом :class:`corecrm.app.ports.MailGateway` через ``CommandContext.mail`` —
кладёт его туда поверхность ``api``, которой адаптеры законно доступны
(механизм «порт в ctx», решение плана 03-10; довод — докстрока порта).

**Свой тип отказа — по форме ``worker_client.WorkerUnavailable``:**
транспортные отказы aiosmtplib (таймаут, connection refused, обрыв) и отказы
протокола (5xx) не покидают адаптер «сырыми» — оба семейства конвертируются в
:class:`SmtpUnavailable`. Для команды они неразличимы по последствиям: письмо
НЕ ушло, команда обязана отказать целиком, записей нет (Pattern 4,
T-03-10-02). Текст исключения несёт имя класса причины и SMTP-код, но не
адреса и не содержимое письма — та же дисциплина, что у ``WorkerUnavailable``
и ``MailboxUnavailable``: тексту этого исключения ехать в лог (T-03-10-04).

**Ретраев внутри нет намеренно.** Отправка письма — побочный эффект без
идемпотентности на стороне получателя: ретрай после неоднозначного отказа
(таймаут ПОСЛЕ ``DATA``) — это второе письмо в чужом ящике. Команда либо
прошла, либо отказала целиком; повтор — решение человека новым вызовом.

**Зеркало в Sent живёт здесь же**, а не в отдельном модуле: у исходящего
письма два транспортных эффекта (SMTP-передача и APPEND копии в ящик), оба
принадлежат одной команде и одному порту — второй модуль дал бы два владельца
одного жизненного цикла. IMAP-протокол при этом не дублируется: APPEND идёт
через ``adapters/imap_client.py`` (imap-tools синхронный, поэтому —
``asyncio.to_thread``; stdlib-эквивалент ``anyio.to_thread`` из плана: сам
``anyio`` в зависимостях проекта не объявлен, а тянуть транзитивный пакет
напрямую — способ сломаться на минорном апгрейде starlette).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from email.message import EmailMessage
from typing import TYPE_CHECKING, Final

import aiosmtplib

from corecrm.adapters import imap_client
from corecrm.app.ports import MailGateway, MailUnavailable
from corecrm.logging import get_logger

__all__ = ["OUTGOING_MAIL", "SUBMIT_TIMEOUT", "OutgoingMail", "SmtpUnavailable", "submit"]

log = get_logger("corecrm.smtp")

#: Потолок всего SMTP-диалога, секунд.
#:
#: Число не «на всякий случай»: команда ``email.send`` держит SMTP-передачу
#: ВНУТРИ открытой транзакции БД (Pattern 4: commit только после отправки),
#: и всё время диалога транзакция держит свою строку ``action_log`` и
#: соединение пула. Диалог маленького письма внутри контура — доли секунды;
#: 30 с покрывают медленный внешний релей тенанта с TLS-рукопожатием и
#: greylisting-паузой, но не позволяют мёртвому серверу держать транзакцию
#: и HTTP-запрос вечно. Дефолт aiosmtplib (60 с) вдвое длиннее — для пути,
#: где висит транзакция, это слишком щедро.
SUBMIT_TIMEOUT: Final = 30.0


class SmtpUnavailable(MailUnavailable):
    """SMTP-сервер недоступен или отверг письмо: письмо НЕ передано.

    Наследует :class:`corecrm.app.ports.MailUnavailable` — порт-уровневый
    тип, который ловит обработчик команды (слою ``app`` адаптерные типы
    недоступны по контракту слоёв). Означает ровно «отправка не случилась»:
    команда обязана отказать целиком, ничего не записав (T-03-10-02).
    """


async def submit(message: EmailMessage, *, host: str, port: int) -> None:
    """Передать письмо SMTP-серверу. Один диалог, без ретраев.

    Отказ протокола логируется с кодом, но БЕЗ содержимого письма и БЕЗ
    адресов (T-03-10-04): код отказа — свойство диалога, адресат — данные
    клиента, им в логе делать нечего.
    """
    try:
        await aiosmtplib.send(message, hostname=host, port=port, timeout=SUBMIT_TIMEOUT)
    except aiosmtplib.SMTPResponseException as refused:
        # Протокольный отказ: сервер ответил кодом. 5xx — «не приму никогда»,
        # 4xx — «не приму сейчас»; для команды оба означают «письмо не ушло».
        log.warning("smtp.refused", code=refused.code, error=type(refused).__name__)
        raise SmtpUnavailable(f"SMTP отверг письмо: код {refused.code}") from refused
    except (aiosmtplib.SMTPException, OSError) as broken:
        # Транспортная физика: refused/timeout/обрыв. В тексте — только имя
        # класса: сообщения сетевых ошибок несут адреса и имена хостов.
        log.warning("smtp.unavailable", error=type(broken).__name__)
        raise SmtpUnavailable(f"SMTP недоступен: {type(broken).__name__}") from broken


def _append(config: imap_client.MailboxConfig, folder: str, raw: bytes, dt: datetime) -> None:
    """Синхронная половина зеркала: соединение, папка, APPEND, закрытие."""
    with imap_client.open_mailbox(config) as session:
        session.ensure_folder(folder)
        session.append(folder, raw, dt=dt)


class OutgoingMail:
    """Реализация порта :class:`~corecrm.app.ports.MailGateway`.

    Состояния не имеет: каждое письмо — свой SMTP-диалог и своя IMAP-сессия.
    Пул соединений не заводится намеренно: исходящее из CRM — событие
    человеческого темпа, а долгоживущее IMAP-соединение держит maildir-лок
    ящика (довод ``imap_client``, свойство 1).
    """

    async def submit(self, message: EmailMessage, *, host: str, port: int) -> None:
        await submit(message, host=host, port=port)

    async def append_sent(
        self,
        raw: bytes,
        *,
        host: str,
        port: int,
        security: str,
        username: str,
        password: str,
        folder: str,
        dt: datetime,
    ) -> None:
        """APPEND тех же байтов в папку исходящих — в отдельном потоке.

        imap-tools синхронный; поток — ``asyncio.to_thread`` (stdlib), чтобы
        не держать event loop процесса API на время IMAP-диалога. Отказы
        уезжают вызывающему как есть (``MailboxUnavailable`` или протокольная
        ошибка): решает, фатален ли отказ зеркала, команда — письмо к этому
        моменту УЖЕ ушло, и истина важнее зеркала ящика.
        """
        config = imap_client.MailboxConfig(
            host=host, port=port, security=security, username=username, password=password
        )
        await asyncio.to_thread(_append, config, folder, raw, dt)


#: Единственный экземпляр шлюза: его кладёт в ``CommandBus(mail=...)``
#: поверхность ``api`` (см. ``api/commands.py``).
OUTGOING_MAIL: Final = OutgoingMail()


if TYPE_CHECKING:
    # Проверка соответствия порту, выполняемая mypy, а не комментарием, —
    # та же форма, что у psycopg-соединения против UnitOfWork в uow.py.
    def _gateway_satisfies_the_port(gateway: OutgoingMail) -> MailGateway:
        return gateway
