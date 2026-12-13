"""Единственное место продукта, где ``imap_tools`` легален.

Контракт 2 ``import-linter`` запрещает ``imap_tools`` слоям ``app`` и
``domain`` поимённо (дополнение плана 03-05); контракт 1 держит слои стопкой.
Чистая логика почты живёт в ``app/mail``, протокол — здесь, и нигде больше.

**Форма владения ресурсом перенесена из ``adapters/worker_client.py``, и все
три её свойства здесь несущие:**

1. **Наружу отдаётся только контекст-менеджер.** Публичного «дай мне клиент»
   не существует: соединение, которое можно взять откуда угодно, — это
   соединение, которое можно не закрыть, а незакрытая IMAP-сессия держит
   maildir-лок ящика на стороне сервера.
2. **Клиент лежит в приватном ``__``-атрибуте.** Двойное подчёркивание — не
   стиль, а замок: ``session._mb`` подобрать легко,
   ``session._MailSession__mailbox`` уже нужно написать намеренно, и такое
   место видно на ревью.
3. **Транспортные отказы не покидают адаптер.** ``imaplib.IMAP4.abort`` и
   ``OSError`` (в него же входит ``socket.error`` — это алиас с Python 3)
   конвертируются в :class:`MailboxUnavailable`: вызывающий обязан отличать
   «переподключись с курсором из БД» от «сломалось», и тип исключения —
   единственный способ сделать это не по тексту. ``imaplib.IMAP4.error``
   БЕЗ ``abort`` не конвертируется намеренно: это протокольный отказ
   (несуществующая папка, кривая команда) — то есть ошибка конфигурации или
   кода, и маскировать её «переподключись» значило бы зациклить реконнект
   на дефекте, который реконнект не лечит.

   **Третье семейство — отказ ВХОДА** (план ``11-24``, ``D-11-05``).
   ``imap_tools.errors.MailboxLoginError`` (неверный логин или пароль, вход без
   шифрования запрещён сервером) переводится в :class:`MailboxLoginRefused`:
   это отказ конфигурации, его лечит администратор, а не реконнект, поэтому
   он НЕ подкласс :class:`MailboxUnavailable`. Одно исключение — по коду
   ответа RFC 5530: ``[UNAVAILABLE]`` значит «подсистема входа временно
   недоступна», это отказ того же рода, что недоступный сервер, и он уходит в
   :class:`MailboxUnavailable` (:func:`_login_refusal`). Любой отказ входа
   закрывает соединение ДО того, как исключение покинет адаптер. Текст обоих
   типов несёт имя класса причины и код ответа атомом
   (``[AUTHENTICATIONFAILED]``) — машинный код протокола разрешён, свободный
   текст сервера и пароль в текст не попадают.

**Reconnect-from-cursor — единственная стратегия восстановления** (Pitfall 3
исследования): курсор ``(mailbox, uidvalidity, last_uid)`` живёт в Postgres
(``app.mail_cursor``) и продвигается ПОСЛЕ фиксации письма, поэтому обрыв в
любом месте — IDLE умер молча, NAT съел сокет, сервер перезагрузился — лечится
одинаково: новое соединение и выборка ``UID last_uid+1:*``. Повторную
обработку гасит upsert по ``external_key`` (CHAN-02).

Четыре ловушки imap-tools, закрытые в этом файле (03-RESEARCH § Pitfalls):

* Pitfall 1 — ``UID N:*`` всегда возвращает письмо с максимальным UID, даже
  если он ниже старта: клиентский фильтр в :meth:`MailSession.fetch_after`.
* Pitfall 2 — ``fetch()`` по умолчанию ставит ``\\Seen`` в ЧУЖОМ ящике:
  ``mark_seen=False`` во всех выборках (T-03-06-05).
* Pitfall 3 — IDLE ограничен 29 минутами и рвётся молча: :data:`IDLE_TIMEOUT`
  ≤ 1740 c, любой транспортный отказ — :class:`MailboxUnavailable`.
* Pitfall 12 — APPEND без ``dt`` получает ``INTERNALDATE=now()``:
  ``dt`` в :meth:`MailSession.append` обязателен и позиции по умолчанию
  не имеет.
"""

from __future__ import annotations

import imaplib
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final

from imap_tools import A, MailBox, MailBoxStartTls, MailBoxUnencrypted
from imap_tools.errors import MailboxLoginError
from imap_tools.mailbox import BaseMailBox

__all__ = [
    "IDLE_TIMEOUT",
    "FolderStatus",
    "MailSession",
    "MailboxConfig",
    "MailboxLoginRefused",
    "MailboxUnavailable",
    "RawMail",
    "open_mailbox",
]

#: Сколько ждать внутри одного IDLE, секунд.
#:
#: RFC 2177 советует перевыдавать IDLE не реже, чем раз в 29 минут: сервер
#: имеет право закрыть простаивающую сессию, а NAT — забыть маппинг. Сам
#: imap-tools бросает ``ValueError`` при ``timeout > 29*60`` (проверено в
#: исходнике ``IdleManager``), поэтому потолок здесь 1740 c; выбрано 1500 c
#: (25 минут) — c запасом до потолка, как в примере 03-RESEARCH.
IDLE_TIMEOUT: Final = 1500

#: Таймаут сокета IMAP-соединения, секунд. Именованный, как в
#: ``worker_client.py``: без него мёртвый сервер означает вечно висящий
#: ingest, а не :class:`MailboxUnavailable` с реконнектом.
_SOCKET_TIMEOUT: Final = 60.0

#: Размер FETCH-порции. 50 писем на команду — компромисс из 03-RESEARCH:
#: меньше — медленно на первичном проходе, больше — пиковая память на
#: больших письмах.
_FETCH_BULK: Final = 50

#: ``UID`` и ``INTERNALDATE`` из ответа ``FETCH (INTERNALDATE)``.
_INTERNALDATE_RE: Final = re.compile(rb'UID (\d+).*?INTERNALDATE "([^"]+)"')

#: Разбор строки INTERNALDATE (RFC 3501: ``dd-Mon-yyyy hh:mm:ss +zzzz``,
#: день может быть с ведущим пробелом). Свой разбор, а не ``strptime``:
#: ``%b`` у ``strptime`` зависит от локали процесса, а имена месяцев в IMAP —
#: константы протокола.
_INTERNALDATE_PARTS_RE: Final = re.compile(
    r"\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d{2}):(\d{2}):(\d{2}) ([+-])(\d{2})(\d{2})"
)

_MONTHS: Final[Mapping[str, int]] = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}  # fmt: skip

#: Код ответа RFC 5530 в начале текста ответа сервера: ``[AUTHENTICATIONFAILED] …``.
#: Берётся только атом — первое слово в скобках; аргументы кода и свободный текст
#: сервера после скобки в исключение адаптера не идут (свойство 3 докстроки).
_RESPONSE_CODE_RE: Final = re.compile(r"\s*\[([A-Za-z][A-Za-z0-9-]*)[\] ]")

#: RFC 5530 § 3: ``UNAVAILABLE`` — «временный отказ подсистемы, которая нужна
#: для входа» (база учёток, сервер каталога). Учётные данные при этом могут
#: быть верны, и причина, велящая их править, была бы неправдой.
_LOGIN_TRANSIENT_CODE: Final = "UNAVAILABLE"


class MailboxUnavailable(RuntimeError):
    """Ящик недоступен по транспорту: переподключайся с курсором из БД.

    Конвертируются ровно два семейства исключений (докстрока модуля, свойство 3):

    * ``imaplib.IMAP4.abort`` — imaplib сам объявляет им «соединение потеряно,
      команду повторять бессмысленно»;
    * ``OSError`` — сюда входят ``socket.error``, ``socket.timeout``,
      ``ConnectionResetError`` и вся остальная сокетная физика.

    Текст исключения несёт только имя класса причины — та же дисциплина, что у
    ``WorkerUnavailable``: в сообщениях транспортных ошибок бывают адреса и
    имена хостов, а тексту этого исключения ехать в лог.

    С плана ``11-24`` сюда же приходит временный отказ ВХОДА с кодом RFC 5530
    ``[UNAVAILABLE]`` (:func:`_login_refusal`): подсистема входа сервера
    недоступна, и лечит это переподключение, а не правка пароля.
    """


class MailboxLoginRefused(RuntimeError):
    """Сервер ОТВЕРГ вход в ящик: логин, пароль или режим шифрования — дело конфигурации.

    Третье семейство отказов адаптера (докстрока модуля, свойство 3). Не
    подкласс :class:`MailboxUnavailable` намеренно: переподключение отказ
    конфигурации не лечит, и маскировать его «переподключись» значило бы
    зациклить реконнект на дефекте, который реконнект не лечит, — тот же довод,
    что у протокольного отказа. Лечит его администратор файлом пароля; вызывающий
    читает пароль заново на каждом проходе, и первый проход после исправления
    входит.

    Текст — имя класса причины и код ответа RFC 5530 атомом, если сервер его дал.
    Пароля и свободного текста сервера в тексте нет: тексту ехать в лог.
    """


def _response_code(data: object) -> str | None:
    """Атом кода RFC 5530 из ответа сервера — или ``None``, если кода нет.

    ``data`` — второй элемент результата команды ``imaplib``: список строк ответа,
    обычно байтовых. Нечитаемый байт не повод для исключения в ветке отказа:
    отказ разбора здесь подменил бы настоящую причину.
    """
    lines = data if isinstance(data, list | tuple) else [data]
    for line in lines:
        if isinstance(line, bytes):
            text = line.decode("ascii", "replace")
        elif isinstance(line, str):
            text = line
        else:
            continue
        found = _RESPONSE_CODE_RE.match(text)
        if found is not None:
            return found.group(1).upper()
    return None


def _login_refusal(error: MailboxLoginError) -> MailboxUnavailable | MailboxLoginRefused:
    """Отказ входа ``imap-tools`` → тип адаптера, по коду ответа RFC 5530.

    ``[UNAVAILABLE]`` — временный отказ подсистемы входа — даёт
    :class:`MailboxUnavailable`: он того же рода, что недоступный сервер, и идёт
    у вызывающего транспортной веткой с переподключением. Всё прочее
    (``[AUTHENTICATIONFAILED]``, ``[PRIVACYREQUIRED]``, ответ без кода) даёт
    :class:`MailboxLoginRefused`. Так временный отказ не получает причину,
    которая велит администратору править учётные данные (план ``11-24``,
    решение 3).

    Текст — имя класса причины и код атомом. Ответ сервера лежит в
    ``error.command_result[1]``, и ``str(error)`` его печатает, поэтому текст
    исключения адаптера собирается заново, а не берётся у ``error``.
    """
    result = error.command_result
    code = _response_code(result[1] if len(result) > 1 else None)
    cause = type(error).__name__
    atom = "" if code is None else f" [{code}]"
    if code == _LOGIN_TRANSIENT_CODE:
        return MailboxUnavailable(f"вход в ящик временно невозможен: {cause}{atom}")
    return MailboxLoginRefused(f"сервер отверг вход в ящик: {cause}{atom}")


@dataclass(frozen=True, slots=True)
class MailboxConfig:
    """Координаты одного ящика — строка ``app.mailbox``, уже прочитанная.

    Пароль приходит ЗНАЧЕНИЕМ: чтение ``password_file`` — дело вызывающего
    (у него есть путь из ``app.mailbox_list()``), адаптер про файлы секретов
    не знает.
    """

    host: str
    port: int
    security: str  # 'unencrypted' | 'ssl' | 'starttls' — CHECK-констрейнт 0013
    username: str
    password: str


@dataclass(frozen=True, slots=True)
class FolderStatus:
    """STATUS папки: то, что нужно сверке курсора, и ничего больше."""

    uidvalidity: int
    uidnext: int


@dataclass(frozen=True, slots=True)
class RawMail:
    """Одно письмо, как его отдал сервер: байты, UID, INTERNALDATE, флаги.

    ``raw`` — ре-сериализация ``email.message_from_bytes`` (imap-tools не
    хранит исходные байты). Это детерминированное преобразование: оба прохода
    ingest'а видят одинаковые байты, поэтому fallback-``external_key``
    (sha256 полей разбора) стабилен между проходами — CHAN-02 держится.
    """

    uid: int
    raw: bytes
    internal_date: datetime | None
    flags: tuple[str, ...]


@contextmanager
def _converted() -> Iterator[None]:
    """Транспортные отказы → :class:`MailboxUnavailable`; остальное — как есть."""
    try:
        yield
    except MailboxUnavailable:
        raise
    except imaplib.IMAP4.abort as broken:
        raise MailboxUnavailable(f"IMAP-сессия оборвана: {type(broken).__name__}") from broken
    except OSError as broken:
        raise MailboxUnavailable(f"IMAP-сокет отказал: {type(broken).__name__}") from broken


def _parse_internaldate(raw: str) -> datetime | None:
    """INTERNALDATE строкой → aware datetime; нечитаемое — None, не исключение."""
    found = _INTERNALDATE_PARTS_RE.match(raw)
    if found is None:
        return None
    day, mon, year, hh, mm, ss, sign, tzh, tzm = found.groups()
    month = _MONTHS.get(mon)
    if month is None:
        return None
    offset = timedelta(hours=int(tzh), minutes=int(tzm))
    if sign == "-":
        offset = -offset
    return datetime(
        int(year), month, int(day), int(hh), int(mm), int(ss),
        tzinfo=timezone(offset),
    )  # fmt: skip


class MailSession:
    """Открытая IMAP-сессия. Наружу — четыре операции ingest'а, не клиент."""

    __slots__ = ("__mailbox",)

    def __init__(self, mailbox: BaseMailBox) -> None:
        self.__mailbox = mailbox

    def has_folder(self, folder: str) -> bool:
        """Есть ли папка у ящика.

        Отсутствие ``Sent`` у свежего ящика — состояние, а не отказ: STATUS по
        несуществующей папке — протокольная ошибка (она НЕ конвертируется в
        :class:`MailboxUnavailable`, см. докстроку модуля), поэтому вызывающий
        обязан спросить заранее и объявить отсутствие логом, а не исключением.
        """
        with _converted():
            return bool(self.__mailbox.folder.exists(folder))

    def ensure_folder(self, folder: str) -> None:
        """Создать папку, если её нет: у свежего maildir'а есть только INBOX.

        Нужна командe ``email.send`` (план 03-10): первый исходящий из CRM
        кладётся в ``Sent`` ящика, которым могли ещё ни разу не пользоваться,
        а APPEND в несуществующую папку — протокольная ошибка (сервер отвечает
        ``NO [TRYCREATE]``, RFC 9051 § 6.3.12), которую этот адаптер намеренно
        не маскирует. Создание идемпотентно: существующая папка не трогается.
        """
        with _converted():
            if not self.__mailbox.folder.exists(folder):
                self.__mailbox.folder.create(folder)

    def status(self, folder: str) -> FolderStatus:
        """STATUS папки — сверка UIDVALIDITY перед выборкой (CHAN-02)."""
        with _converted():
            status = self.__mailbox.folder.status(folder)
        return FolderStatus(uidvalidity=int(status["UIDVALIDITY"]), uidnext=int(status["UIDNEXT"]))

    def fetch_after(self, folder: str, last_uid: int) -> Iterator[RawMail]:
        """Письма папки с UID строго больше курсора, по порядку UID.

        ``mark_seen=False`` — несущее (Pitfall 2, T-03-06-05): дефолт imap-tools
        ставит ``\\Seen``, то есть воркер CRM молча метал бы письма ЧУЖОГО
        ящика прочитанными. Проверяется узлом ``test_ingest_does_not_mark_seen``.
        """
        with _converted():
            self.__mailbox.folder.set(folder)
            internal_dates = self.__internal_dates(last_uid)
            fetched = self.__mailbox.fetch(
                A(uid=f"{last_uid + 1}:*"), mark_seen=False, bulk=_FETCH_BULK
            )
            for message in fetched:
                uid = int(message.uid or 0)
                # Pitfall 1: `UID N:*` обязан вернуть максимум диапазона, даже
                # если он НИЖЕ старта (семантика `*` в RFC 9051) — без этого
                # фильтра последнее письмо «обрабатывалось» бы каждый цикл.
                if int(uid) > last_uid:
                    yield RawMail(
                        uid=uid,
                        raw=bytes(message.obj),
                        internal_date=internal_dates.get(uid),
                        flags=tuple(message.flags),
                    )

    def idle_wait(self, timeout: float = IDLE_TIMEOUT, *, folder: str = "INBOX") -> bool:
        """Ждать событий папки до ``timeout``; True — что-то пришло.

        IDLE наблюдает ВЫБРАННУЮ папку, поэтому папка ставится здесь же, а не
        предполагается у вызывающего. Обрыв во время ожидания — самый частый
        путь Pitfall 3 — приезжает :class:`MailboxUnavailable`, и вызывающий
        переподключается с курсором из БД.
        """
        if timeout > 29 * 60:
            raise ValueError("IDLE больше 29 минут запрещён RFC 2177 — см. IDLE_TIMEOUT")
        with _converted():
            self.__mailbox.folder.set(folder)
            events = self.__mailbox.idle.wait(timeout=timeout)
        return bool(events)

    def append(
        self,
        folder: str,
        raw: bytes,
        *,
        dt: datetime,
        flags: Iterable[str] = (),
    ) -> None:
        """APPEND письма с ЯВНЫМ INTERNALDATE.

        ``dt`` обязателен и умолчания не имеет (Pitfall 12): без него сервер
        ставит ``INTERNALDATE=now()``, и детерминированный контур (DATA-02)
        разъезжается молча — сид, который зовёт этот метод, обязан передать
        дату из своего генератора.
        """
        with _converted():
            self.__mailbox.append(raw, folder, dt=dt, flag_set=list(flags))

    def __internal_dates(self, last_uid: int) -> dict[int, datetime]:
        """UID → INTERNALDATE одной командой на проход.

        imap-tools не запрашивает INTERNALDATE в своём FETCH (проверено в
        сигнатуре ``BaseMailBox.fetch``: ``message_parts`` фиксирован), а
        ``occurred_at`` письма без Date-заголовка берётся именно отсюда
        (Pitfall 12). Одна дополнительная read-only команда, разбор — двумя
        регэкспами по константам протокола.
        """
        typ, data = self.__mailbox.client.uid("fetch", f"{last_uid + 1}:*", "(INTERNALDATE)")
        if typ != "OK":
            raise MailboxUnavailable(f"FETCH INTERNALDATE отвергнут: {typ}")
        out: dict[int, datetime] = {}
        for item in data or []:
            if not isinstance(item, bytes):
                continue
            found = _INTERNALDATE_RE.search(item)
            if found is None:
                continue
            moment = _parse_internaldate(found.group(2).decode("ascii", "replace"))
            if moment is not None:
                out[int(found.group(1))] = moment
        return out


def _connect(config: MailboxConfig) -> BaseMailBox:
    """Класс соединения по режиму ``imap_security`` конфига ящика.

    Pitfall 11: ``MailBox`` по умолчанию — SSL на 993, и на не-TLS порту он
    виснет; поэтому режим — явная ветка, а не «умолчание сойдёт».
    """
    if config.security == "unencrypted":
        return MailBoxUnencrypted(config.host, config.port, timeout=_SOCKET_TIMEOUT)
    if config.security == "ssl":
        return MailBox(config.host, config.port, timeout=_SOCKET_TIMEOUT)
    if config.security == "starttls":
        return MailBoxStartTls(config.host, config.port, timeout=_SOCKET_TIMEOUT)
    raise ValueError(
        f"неизвестный режим imap_security: {config.security!r} — "
        "CHECK-констрейнт app.mailbox допускает unencrypted|ssl|starttls"
    )


@contextmanager
def open_mailbox(config: MailboxConfig) -> Iterator[MailSession]:
    """Единственный вход: соединиться, войти, отдать сессию, закрыть на любом выходе.

    Соединение и вход — два шага (план ``11-24``). Одним выражением отказ входа
    выходил неконвертированным, а сокет, открытый ``_connect``, не закрывал
    никто: каждый проход по ящику с неверным паролем оставлял бы соединение.
    Теперь ЛЮБОЙ отказ входа — неверный пароль, обрыв на входе, отказ выбора
    ``INBOX`` — закрывает соединение до того, как исключение покинет адаптер.
    Отказ входа ``imap-tools`` уходит через :func:`_login_refusal`, транспортный —
    в :class:`MailboxUnavailable` через ``_converted``, прочее — как есть.
    """
    with _converted():
        mailbox = _connect(config)
    try:
        with _converted():
            mailbox.login(config.username, config.password, initial_folder="INBOX")
    except BaseException as refused:
        # Закрыть, а не разлогинить: сессия не вошла, LOGOUT ей не положен, а
        # отказ закрытия мёртвого сокета не должен подменить причину отказа.
        with suppress(OSError):
            mailbox.client.shutdown()
        if isinstance(refused, MailboxLoginError):
            raise _login_refusal(refused) from refused
        raise
    try:
        yield MailSession(mailbox)
    finally:
        # Мёртвый сокет на logout — не событие: сессия и так закрывается,
        # а падение в finally затёрло бы настоящую причину выхода.
        with suppress(imaplib.IMAP4.error, OSError):
            mailbox.logout()
