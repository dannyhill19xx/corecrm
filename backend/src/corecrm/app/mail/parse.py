"""Разбор сырого письма в плоскую структуру: трединг, кодировки, external_key.

**Несущее свойство модуля: ``parse_mail`` тотальна над враждебными байтами.**
Заголовки и тело письма — данные из-за границы доверия (T-03-03-01): charset
может быть объявлен ложно, не объявлен вовсе, Message-ID может отсутствовать,
Subject может приехать битым RFC 2047. Функция обязана вернуть ``ParsedMail``
на любом таком входе — охраняется узлами ``tests/unit/test_mail_parse.py``
(cp1251 с объявлением и без, JWZ-правило, детерминизм fallback-ключа).

MIME разбирает stdlib ``email`` (03-RESEARCH § Don't Hand-Roll — свой парсер
не пишется), поверх него три собственных правила:

* **JWZ** (jwz.org/doc/threading.html): все ``<…>``-токены References плюс
  In-Reply-To, дописанный В КОНЕЦ, если его там ещё нет, — порядок несёт
  смысл, последняя ссылка — непосредственный родитель;
* **fallback-цепочка декодирования** (Pitfall 8): объявленный charset →
  utf-8 strict → cp1251 [ASSUMED A5]. Строгий utf-8 в середине обязателен:
  utf-8 с ``errors='replace'`` «успешно» прочитал бы cp1251-байты в mojibake
  и третий шаг не наступил бы никогда;
* **external_key** — стабильная идентичность письма для дедупа ресинка
  (подход imapsync FAQ.Duplicates): Message-ID без угловых скобок, а при его
  отсутствии — детерминированный ``sha256(date|from|to|subject|body[:1024])``.

Вход — ``bytes`` сырого письма. Откуда байты — модуль не знает: снаружи их
даст imap-tools (``msg.obj``), сид — собственный генератор ``.eml``; ни тот,
ни другой здесь не импортируются (контракт 2). Наружу отдаётся словарь
заголовков с именами в нижнем регистре — ровно то подмножество, которое
нужно ``noise.py`` (``match_rules``) и аудиту шума. HTML не рендерится
никогда: text/html — только fallback с грубым снятием тегов (stored XSS из
чужого письма — § Security Domain).
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from email import message_from_bytes, policy
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from typing import Final

__all__ = ["HEADER_SUBSET", "MSGID_RE", "ParsedMail", "parse_mail"]

#: ``<…>``-токен Message-ID/References/In-Reply-To (03-RESEARCH § Code Examples).
MSGID_RE: Final = re.compile(r"<[^<>]+>")

#: Заголовки, которые выходят наружу в ``ParsedMail.headers``: признаки шума
#: (весь состав DEFAULT_NOISE_RULES из noise.py) плюс конверт и трединг для
#: аудита. Подмножество, а не всё подряд: словарь хранится в
#: ``mail_message.headers`` для объяснимости вердикта, не как копия письма.
HEADER_SUBSET: Final = frozenset(
    {
        # признаки шума (noise.py, DEFAULT_NOISE_RULES)
        "auto-submitted",
        "precedence",
        "list-id",
        "list-unsubscribe",
        "x-auto-response-suppress",
        "x-autoreply",
        "x-autorespond",
        # конверт и трединг — аудит шума и триаж
        "message-id",
        "in-reply-to",
        "references",
        "subject",
        "from",
        "to",
        "cc",
        "reply-to",
        "date",
        "return-path",
    }
)

#: Грубое снятие тегов: содержимое script/style выбрасывается целиком,
#: остальные теги заменяются пробелом. Это НЕ рендер и не санитайзер HTML —
#: результат никогда не показывается как разметка, только как текст.
_SCRIPT_STYLE_RE: Final = re.compile(r"(?is)<(script|style)\b.*?</\1\s*>")
_TAG_RE: Final = re.compile(r"<[^>]*>")
_SPACE_RUN_RE: Final = re.compile(r"[ \t]+")

#: Сколько байт тела участвует в fallback-ключе. Константа входит в материал
#: дедупа: её смена меняет ключи писем без Message-ID и требует ресинка.
_FALLBACK_BODY_PREFIX: Final = 1024


@dataclass(frozen=True, slots=True)
class ParsedMail:
    """Плоский результат разбора: всё, что нужно ingest'у, сиду и шум-аудиту."""

    message_id: str | None
    references: tuple[str, ...]
    in_reply_to: str | None
    subject_raw: str
    from_addr: str
    from_display: str
    to_addrs: tuple[str, ...]
    date_hdr: datetime | None
    body_text: str
    headers: Mapping[str, str]
    external_key: str


def _decode(data: bytes, declared: str | None) -> str:
    """Fallback-цепочка Pitfall 8: объявленный charset → utf-8 strict → cp1251."""
    if declared:
        try:
            return data.decode(declared)
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


def _strip_tags(html_body: str) -> str:
    """Текст из HTML без рендера: script/style — вон, теги — пробелом, сущности — назад."""
    text = _SCRIPT_STYLE_RE.sub(" ", html_body)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _SPACE_RUN_RE.sub(" ", text).strip()


def _first_text_part(msg: Message, subtype: str) -> str | None:
    """Первая не-вложенная текстовая часть заданного подтипа, декодированная.

    **Вложения письма отбрасываются СОЗНАТЕЛЬНО, и это объявленная граница
    продукта (D-11), а не упрощение разбора.** Строка
    ``part.get_content_disposition() == "attachment"`` ниже — единственное место
    во всём дереве, где вложение вообще упоминается, и фаза 8 её НЕ трогает:
    план ``08-03`` завёл ручную загрузку документа человеком и объявил
    автоматический приём вложений отложенным (``.planning/phases/08-documents/
    deferred-items.md``, запись ``D-08-06``).

    Довод продуктовый: автоприём втягивает политику «какое вложение считать
    документом клиента» — подписи, логотипы, счета-картинками, повторы одного
    договора в трёх письмах треда. Это отдельное решение, а не деталь
    загрузчика, и принимать его молча, одной строкой в приёмнике почты,
    означало бы завести классификатор без единого измерения (прямой риск
    ``PLAT-05`` и ``AGENT-22``).

    **Условие возврата названо:** правило отбора вложений станет проверяемым
    тем же золотым набором, которым фаза 8 меряет разбор, — то есть после того,
    как ручная загрузка и метрики ``D-04`` зелены.

    Заглушка допустима только явная: с зафиксированным ограничением и адресом
    (PROJECT.md § Integrations). Тихих заглушек нет.
    """
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            continue
        if part.get_content_subtype() != subtype:
            continue
        if part.get_content_disposition() == "attachment":
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue  # decode=True отдаёт bytes; всё прочее — не наша часть
        return _decode(payload, part.get_content_charset())
    return None


def _body_text(msg: Message) -> str:
    """text/plain берётся как есть; text/html — только fallback, только текстом."""
    plain = _first_text_part(msg, "plain")
    if plain is not None:
        return plain
    html_part = _first_text_part(msg, "html")
    if html_part is not None:
        return _strip_tags(html_part)
    return ""


def _header_str(msg: Message, name: str) -> str:
    """Значение первого заголовка с этим именем строкой; отсутствие — пустая строка."""
    value = msg.get(name)
    return "" if value is None else str(value)


def _headers_subset(msg: Message) -> dict[str, str]:
    """Имена — в нижний регистр, дубли — первым значением, состав — HEADER_SUBSET."""
    out: dict[str, str] = {}
    for name, value in msg.items():
        low = name.lower()
        if low in HEADER_SUBSET and low not in out:
            out[low] = str(value)
    return out


def parse_mail(raw: bytes) -> ParsedMail:
    """Разбор сырых байтов письма; тотальна над враждебным входом (docstring модуля)."""
    msg = message_from_bytes(raw, policy=policy.default)

    # --- трединг: правило JWZ --------------------------------------------
    msgid_tokens = MSGID_RE.findall(_header_str(msg, "message-id"))
    message_id = msgid_tokens[0] if msgid_tokens else None
    references = MSGID_RE.findall(_header_str(msg, "references"))
    irt_tokens = MSGID_RE.findall(_header_str(msg, "in-reply-to"))
    in_reply_to = irt_tokens[0] if irt_tokens else None
    if in_reply_to and in_reply_to not in references:
        references.append(in_reply_to)  # правило JWZ: непосредственный родитель — последним

    # --- конверт ----------------------------------------------------------
    subject_raw = _header_str(msg, "subject")  # policy.default уже снял RFC 2047
    from_pairs = getaddresses([_header_str(msg, "from")])
    from_display, from_addr_raw = from_pairs[0] if from_pairs else ("", "")
    from_addr = from_addr_raw.lower()  # каноничный регистр — под exact match identity
    to_values = [str(v) for v in (msg.get_all("to") or [])]
    to_addrs = tuple(addr.lower() for _display, addr in getaddresses(to_values) if addr)

    date_raw = _header_str(msg, "date")
    date_hdr: datetime | None = None
    if date_raw:
        try:
            date_hdr = parsedate_to_datetime(date_raw)
        except (TypeError, ValueError):
            date_hdr = None  # битая дата — не повод уронить разбор (тотальность)

    body_text = _body_text(msg)

    # --- external_key: стабильная идентичность для дедупа -----------------
    if message_id is not None:
        external_key = message_id.strip("<>")
    else:
        material = "|".join(
            (
                date_raw,
                from_addr,
                ",".join(to_addrs),
                subject_raw,
                body_text[:_FALLBACK_BODY_PREFIX],
            )
        )
        external_key = hashlib.sha256(material.encode("utf-8", errors="replace")).hexdigest()

    return ParsedMail(
        message_id=message_id,
        references=tuple(references),
        in_reply_to=in_reply_to,
        subject_raw=subject_raw,
        from_addr=from_addr,
        from_display=from_display,
        to_addrs=to_addrs,
        date_hdr=date_hdr,
        body_text=body_text,
        headers=_headers_subset(msg),
        external_key=external_key,
    )
