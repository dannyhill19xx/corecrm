"""Шумовая классификация письма: правила — данные, вердикт — с атрибуцией (CHAN-05).

Проверяемых утверждения три, и они разного сорта:

* **семантика дефолтного набора** — каждый заголовок-признак (Auto-Submitted,
  Precedence, List-Id, X-Auto-Response-Suppress, адресные префиксы) выписан
  своим узлом, потому что за каждым стоит свой первоисточник (RFC 3834,
  RFC 2919, RFC 2369, MS-OXCMAIL) и ломаются они по отдельности. Оговорка
  RFC 3834 «``Auto-Submitted: no`` — НЕ автоответ» — отдельный узел: без неё
  ``not_equals_or_absent`` вырождается в ``present`` и честные письма
  почтовых роботов-ретрансляторов улетают в шум;
* **форма функции** — правила приходят аргументом (конфиг тенанта читает
  ingest, не этот модуль), выключенное правило не срабатывает, вердикт несёт
  id сработавшего правила — для ``mail_message.noise_rule_id`` и строки
  «правило: {паттерн}» в аудите шума;
* **граница доверия** — имена заголовков сравниваются регистронезависимо
  (T-03-03-03: ``AUTO-SUBMITTED`` против ``auto-submitted`` — обход правил
  регистром был бы тихим, письмо «просто» прошло бы в историю).
"""

from __future__ import annotations

import uuid

import pytest

from corecrm.app.mail.noise import (
    DEFAULT_NOISE_RULES,
    NoiseRule,
    NoiseVerdict,
    match_rules,
)

#: Обычное деловое письмо: ни одного шумового признака.
ORDINARY_HEADERS = {
    "message-id": "<abc@example.ru>",
    "subject": "Срок поставки",
    "from": "Иванов <ivanov@client.ru>",
}
ORDINARY_FROM = "ivanov@client.ru"


def _default_rule(header_name: str) -> NoiseRule:
    """Правило дефолтного набора по имени заголовка — для сверки атрибуции."""
    return next(r for r in DEFAULT_NOISE_RULES if r.header_name == header_name)


# ---------------------------------------------------------------------------
# Семантика дефолтного набора: по узлу на первоисточник
# ---------------------------------------------------------------------------


def test_auto_submitted_auto_replied_is_noise() -> None:
    """RFC 3834: auto-replied — автоответ."""
    verdict = match_rules({"auto-submitted": "auto-replied"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict.is_noise


def test_auto_submitted_no_is_not_noise() -> None:
    """Оговорка RFC 3834: «Auto-Submitted: no» — явно ручное письмо."""
    verdict = match_rules({"auto-submitted": "no"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert not verdict.is_noise


def test_precedence_bulk_is_noise() -> None:
    verdict = match_rules({"precedence": "bulk"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict.is_noise


def test_precedence_first_class_is_not_noise() -> None:
    """`in` — закрытый список значений, а не «заголовок присутствует»."""
    verdict = match_rules({"precedence": "first-class"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert not verdict.is_noise


def test_list_id_present_is_noise() -> None:
    """RFC 2919: List-Id ставят рассылки — само присутствие есть признак."""
    verdict = match_rules({"list-id": "<news.example.ru>"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict.is_noise


def test_x_auto_response_suppress_oof_is_noise() -> None:
    """MS-OXCMAIL: OOF в X-Auto-Response-Suppress — экосистема Exchange."""
    verdict = match_rules({"x-auto-response-suppress": "OOF"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict.is_noise


@pytest.mark.parametrize(
    "from_addr",
    ["noreply@x.ru", "no-reply@x.ru", "mailer-daemon@x.ru"],
)
def test_robot_sender_prefix_is_noise(from_addr: str) -> None:
    verdict = match_rules(dict(ORDINARY_HEADERS), from_addr, DEFAULT_NOISE_RULES)
    assert verdict.is_noise


def test_ordinary_mail_is_not_noise() -> None:
    verdict = match_rules(dict(ORDINARY_HEADERS), ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict == NoiseVerdict(is_noise=False, rule_id=None)


# ---------------------------------------------------------------------------
# Форма функции: правила — данные
# ---------------------------------------------------------------------------


def test_disabled_rule_does_not_fire() -> None:
    """enabled=False — правило существует в конфиге, но не действует."""
    disabled = NoiseRule(
        id=uuid.uuid4(),
        rule_kind="header",
        header_name="list-id",
        match_kind="present",
        value="",
        enabled=False,
    )
    verdict = match_rules({"list-id": "<news.example.ru>"}, ORDINARY_FROM, (disabled,))
    assert not verdict.is_noise
    assert verdict.rule_id is None


def test_verdict_carries_fired_rule_id() -> None:
    """noise_rule_id и строка «правило: {паттерн}» в UI требуют атрибуции."""
    verdict = match_rules({"list-id": "<news.example.ru>"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict.rule_id == _default_rule("list-id").id


# ---------------------------------------------------------------------------
# Граница доверия: регистр имени заголовка (T-03-03-03)
# ---------------------------------------------------------------------------


def test_header_names_match_case_insensitively() -> None:
    """AUTO-SUBMITTED капсом — тот же автоответ, обход регистром не проходит."""
    verdict = match_rules({"AUTO-SUBMITTED": "auto-replied"}, ORDINARY_FROM, DEFAULT_NOISE_RULES)
    assert verdict.is_noise
