"""Разбор сырого письма: трединг-поля, кодировки, external_key (CHAN-02, CHAN-04).

Заголовки и тело письма — данные из-за границы доверия (threat model фазы,
T-03-03-01): кодировка может быть объявлена ложно, не объявлена вовсе,
Message-ID может отсутствовать, Subject может приехать в RFC 2047. Каждый
такой вход выписан отдельным узлом, потому что ломаются они по разным
причинам: JWZ-правило — логикой списка, cp1251 — цепочкой декодирования,
external_key — детерминизмом хэша.

Письма строятся stdlib ``email.message.EmailMessage`` прямо в узлах — без
файлов и без imap-tools: ``parse.py`` принимает БАЙТЫ и не знает, откуда они
(снаружи их даст imap-tools ``msg.obj``, сид — свой генератор ``.eml``).
Враждебные кодировочные входы собраны сырыми байтами, потому что
``EmailMessage`` сам не умеет соврать про charset.
"""

from __future__ import annotations

from email.message import EmailMessage

from corecrm.app.mail.parse import ParsedMail, parse_mail

DATE_HDR = "Wed, 12 Mar 2025 14:23:00 +0300"


def _raw(
    headers: dict[str, str],
    body: str = "Добрый день. Подтверждаем срок поставки.",
) -> bytes:
    """Корректное письмо: заголовки словарём, тело — text/plain utf-8."""
    msg = EmailMessage()
    base = {"From": "ivanov@client.ru", "To": "sales@corecrm.ru", "Date": DATE_HDR}
    for name, value in {**base, **headers}.items():
        msg[name] = value
    msg.set_content(body)
    return msg.as_bytes()


# ---------------------------------------------------------------------------
# Трединг: правило JWZ
# ---------------------------------------------------------------------------


def test_in_reply_to_is_appended_last_to_references() -> None:
    """References из 3 + чужой In-Reply-To → references из 4, In-Reply-To последним."""
    parsed = parse_mail(
        _raw(
            {
                "Message-ID": "<m4@x.ru>",
                "References": "<m1@x.ru> <m2@x.ru> <m3@x.ru>",
                "In-Reply-To": "<m0@x.ru>",
                "Subject": "Re: Тема",
            }
        )
    )
    assert parsed.references == ("<m1@x.ru>", "<m2@x.ru>", "<m3@x.ru>", "<m0@x.ru>")
    assert parsed.in_reply_to == "<m0@x.ru>"


def test_in_reply_to_already_in_references_is_not_duplicated() -> None:
    parsed = parse_mail(
        _raw(
            {
                "Message-ID": "<m4@x.ru>",
                "References": "<m1@x.ru> <m2@x.ru>",
                "In-Reply-To": "<m2@x.ru>",
                "Subject": "Re: Тема",
            }
        )
    )
    assert parsed.references == ("<m1@x.ru>", "<m2@x.ru>")


# ---------------------------------------------------------------------------
# external_key: Message-ID либо детерминированный sha256-fallback
# ---------------------------------------------------------------------------


def test_message_id_becomes_external_key_without_brackets() -> None:
    parsed = parse_mail(_raw({"Message-ID": "<stable@x.ru>", "Subject": "Тема"}))
    assert parsed.message_id == "<stable@x.ru>"
    assert parsed.external_key == "stable@x.ru"


def test_missing_message_id_falls_back_to_deterministic_sha256() -> None:
    """Без Message-ID ключ — sha256-производная, одинаковая от прогона к прогону."""
    raw = _raw({"Subject": "Тема"})
    first = parse_mail(raw)
    second = parse_mail(raw)
    assert first.message_id is None
    assert first.external_key == second.external_key  # детерминизм — основа дедупа
    assert len(first.external_key) == 64
    assert all(c in "0123456789abcdef" for c in first.external_key)
    # Другое содержимое — другой ключ: иначе дедуп склеивает разные письма.
    other = parse_mail(_raw({"Subject": "Совсем другая тема"}))
    assert other.external_key != first.external_key


# ---------------------------------------------------------------------------
# Кодировки: fallback-цепочка Pitfall 8
# ---------------------------------------------------------------------------


def test_cp1251_with_declared_charset_survives() -> None:
    """Объявленный windows-1251 декодируется по объявлению — без mojibake."""
    body = "Привет, согласовано. Ждём договор.".encode("cp1251")
    raw = (
        b"From: ivanov@client.ru\r\n"
        b"To: sales@corecrm.ru\r\n"
        b"Subject: soglasovanie\r\n"
        b"Message-ID: <cp@x.ru>\r\n"
        b"Date: " + DATE_HDR.encode("ascii") + b"\r\n"
        b"Content-Type: text/plain; charset=windows-1251\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n"
        b"\r\n" + body
    )
    parsed = parse_mail(raw)
    assert "Привет, согласовано" in parsed.body_text
    assert "Ð" not in parsed.body_text  # след mojibake: cp1251, прочитанный как utf-8


def test_missing_charset_with_non_utf8_bytes_falls_back_to_cp1251() -> None:
    """Charset не объявлен, байты не-utf8 → срабатывает cp1251-fallback (A5)."""
    raw = (
        b"From: robot@legacy.ru\r\n"
        b"To: sales@corecrm.ru\r\n"
        b"Subject: bez charset\r\n"
        b"Message-ID: <legacy@x.ru>\r\n"
        b"\r\n" + "привет из легаси".encode("cp1251")
    )
    parsed = parse_mail(raw)
    assert "привет из легаси" in parsed.body_text


# ---------------------------------------------------------------------------
# multipart: text/plain берётся, text/html — fallback без рендера
# ---------------------------------------------------------------------------


def test_multipart_prefers_text_plain_over_html() -> None:
    msg = EmailMessage()
    msg["From"] = "ivanov@client.ru"
    msg["To"] = "sales@corecrm.ru"
    msg["Subject"] = "Тема"
    msg["Message-ID"] = "<alt@x.ru>"
    msg["Date"] = DATE_HDR
    msg.set_content("Плоский текст письма.")
    msg.add_alternative("<p>HTML-<b>версия</b></p>", subtype="html")
    parsed = parse_mail(msg.as_bytes())
    assert "Плоский текст письма." in parsed.body_text
    assert "<p>" not in parsed.body_text


def test_html_only_multipart_falls_back_with_tags_stripped() -> None:
    """text/plain нет вовсе → текст достаётся из HTML грубым снятием тегов."""
    msg = EmailMessage()
    msg["From"] = "ivanov@client.ru"
    msg["To"] = "sales@corecrm.ru"
    msg["Subject"] = "Тема"
    msg["Message-ID"] = "<htmlonly@x.ru>"
    msg["Date"] = DATE_HDR
    msg.set_content("<p>Привет, <b>мир</b> &amp; компания</p>", subtype="html")
    msg.add_attachment(b"%PDF-fake", maintype="application", subtype="pdf", filename="dogovor.pdf")
    parsed = parse_mail(msg.as_bytes())
    assert "Привет, мир & компания" in parsed.body_text
    assert "<" not in parsed.body_text  # тегов в тексте не осталось


# ---------------------------------------------------------------------------
# RFC 2047 и конверт
# ---------------------------------------------------------------------------


def test_rfc2047_subject_is_decoded() -> None:
    parsed = parse_mail(_raw({"Message-ID": "<q@x.ru>", "Subject": "=?utf-8?B?0KLQtdC80LA=?="}))
    assert parsed.subject_raw == "Тема"


def test_envelope_and_header_subset() -> None:
    """Адреса, дата и словарь заголовков — то, что нужно noise.py и аудиту."""
    msg = EmailMessage()
    msg["From"] = "Иванов Иван <Ivanov@Client.RU>"
    msg["To"] = "sales@corecrm.ru, Boss <boss@corecrm.ru>"
    msg["Subject"] = "Тема"
    msg["Message-ID"] = "<env@x.ru>"
    msg["Date"] = DATE_HDR
    msg["AUTO-SUBMITTED"] = "auto-replied"
    msg["X-Random-Nonsense"] = "42"
    msg.set_content("Тело.")
    parsed = parse_mail(msg.as_bytes())
    assert isinstance(parsed, ParsedMail)
    assert parsed.from_addr == "ivanov@client.ru"  # адрес канонизирован регистром
    assert parsed.from_display == "Иванов Иван"
    assert parsed.to_addrs == ("sales@corecrm.ru", "boss@corecrm.ru")
    assert parsed.date_hdr is not None
    assert parsed.date_hdr.tzinfo is not None  # aware, не наивная дата
    # Имена заголовков наружу — в нижнем регистре: то, чего ждёт noise.py.
    assert parsed.headers["auto-submitted"] == "auto-replied"
    # Наружу идёт подмножество, а не всё подряд: словарь — для шум-аудита.
    assert "x-random-nonsense" not in parsed.headers
