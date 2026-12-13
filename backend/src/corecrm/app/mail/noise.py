"""Шумовая классификация письма: чистая функция над правилами-данными (CHAN-05).

**Несущих свойства два, и оба — границы, а не удобства:**

* **правила приходят аргументом.** Модуль не знает про БД: конфиг тенанта из
  ``app.noise_rule`` читает ingest (план 03-06) и передаёт сюда готовую
  последовательность. Дефолтный набор — ``DEFAULT_NOISE_RULES`` — константа
  этого модуля с первоисточником у каждого элемента; он же сидится в
  ``app.noise_rule`` при онбординге (план 03-07). Источник набора один —
  расхождение константы и сида было бы двумя наборами под одним именем;
* **набор ``match_kind`` закрыт и не содержит regex.** Пользовательское
  правило с регулярным выражением — это ReDoS от имени тенанта
  (T-03-03-02, 03-RESEARCH § Security Domain), поэтому видов сравнения ровно
  шесть — ``equals``, ``not_equals_or_absent``, ``in``, ``present``,
  ``contains_any``, ``prefix_any`` — и все они линейны по длине входа.
  Закрытость охраняется валидацией в ``NoiseRule.__post_init__`` и
  grep-гейтом «компиляция регулярных выражений в модуле отсутствует».

Имена заголовков сравниваются регистронезависимо (T-03-03-03): письмо с
``AUTO-SUBMITTED`` капсом — тот же автоответ, обход правила регистром был бы
тихим. Значения сравниваются тоже без регистра — токены заголовков
(``bulk``, ``OOF``) регистронезависимы по своим спецификациям.

Вердикт несёт id сработавшего правила: он ложится в
``mail_message.noise_rule_id`` и показывается в аудите шума строкой
«правило: {паттерн}» — шум объясним и переклассифицируем, а не молчалив.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "DEFAULT_NOISE_RULES",
    "MATCH_KINDS",
    "RULE_KINDS",
    "NoiseRule",
    "NoiseVerdict",
    "match_rules",
]

#: Закрытый набор видов сравнения. Regex не входит намеренно (ReDoS,
#: T-03-03-02): каждый вид — линейный проход по строке.
MATCH_KINDS: Final = frozenset(
    {"equals", "not_equals_or_absent", "in", "present", "contains_any", "prefix_any"}
)

#: Что правило проверяет: заголовок письма или адрес отправителя.
RULE_KINDS: Final = frozenset({"header", "from_address"})


@dataclass(frozen=True, slots=True)
class NoiseRule:
    """Одно правило конфига тенанта — строка ``app.noise_rule`` в памяти."""

    id: uuid.UUID
    rule_kind: str
    header_name: str | None
    match_kind: str
    value: str
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.rule_kind not in RULE_KINDS:
            raise ValueError(f"неизвестный rule_kind: {self.rule_kind!r}")
        if self.match_kind not in MATCH_KINDS:
            raise ValueError(f"неизвестный match_kind: {self.match_kind!r}")
        if self.rule_kind == "header" and not self.header_name:
            raise ValueError("правило вида 'header' обязано называть заголовок")


@dataclass(frozen=True, slots=True)
class NoiseVerdict:
    """Итог классификации: шум или нет, и КАКОЕ правило так решило."""

    is_noise: bool
    rule_id: uuid.UUID | None


def _tokens(value: str) -> tuple[str, ...]:
    """Список значений правила: через запятую, без пробелов, в нижнем регистре."""
    return tuple(t.strip().lower() for t in value.split(",") if t.strip())


def _rule_fires(rule: NoiseRule, headers: Mapping[str, str], sender: str) -> bool:
    if rule.rule_kind == "from_address":
        present = bool(sender)
        subject_value = sender
    else:
        raw = headers.get((rule.header_name or "").lower())
        present = raw is not None
        subject_value = (raw or "").strip().lower()

    kind = rule.match_kind
    if kind == "present":
        return present
    if kind == "equals":
        return present and subject_value == rule.value.strip().lower()
    if kind == "not_equals_or_absent":
        # Имя читается со стороны письма: НЕ шум, если значение равно
        # ожидаемому ИЛИ заголовка нет вовсе. Шум — только присутствующее
        # отличающееся значение (оговорка RFC 3834 про «no»).
        return present and subject_value != rule.value.strip().lower()
    if kind == "in":
        return present and subject_value in _tokens(rule.value)
    if kind == "contains_any":
        return present and any(t in subject_value for t in _tokens(rule.value))
    if kind == "prefix_any":
        return present and subject_value.startswith(_tokens(rule.value))
    raise AssertionError(f"match_kind вне закрытого набора: {kind!r}")


def match_rules(
    headers: Mapping[str, str],
    from_addr: str,
    rules: Sequence[NoiseRule],
) -> NoiseVerdict:
    """Первое сработавшее включённое правило решает; ни одного — не шум.

    ``headers`` — заголовки письма в любом регистре имён (сравнение
    регистронезависимо здесь, T-03-03-03); ``from_addr`` — адрес отправителя;
    ``rules`` — конфиг тенанта, прочитанный вызывающим. Порядок правил —
    порядок проверки: атрибуция детерминирована входом.
    """
    lowered = {name.lower(): value for name, value in headers.items()}
    sender = from_addr.strip().lower()
    for rule in rules:
        if not rule.enabled:
            continue
        if _rule_fires(rule, lowered, sender):
            return NoiseVerdict(is_noise=True, rule_id=rule.id)
    return NoiseVerdict(is_noise=False, rule_id=None)


#: Пространство имён детерминированных id дефолтных правил: план 03-07 сидит
#: этот же кортеж в ``app.noise_rule``, и одинаковые id на каждом прогоне —
#: часть детерминизма сида (DATA-02).
_DEFAULT_RULE_NS: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://noise-rule/defaults")


def _default(rule_kind: str, header_name: str, match_kind: str, value: str) -> NoiseRule:
    return NoiseRule(
        id=uuid.uuid5(_DEFAULT_RULE_NS, f"{rule_kind}|{header_name}|{match_kind}|{value}"),
        rule_kind=rule_kind,
        header_name=header_name or None,
        match_kind=match_kind,
        value=value,
        enabled=True,
    )


#: Дефолтный набор тенанта — дословно из 03-RESEARCH § Code Examples.
#: Каждый элемент — с первоисточником; folk-заголовки помечены допущением A2.
DEFAULT_NOISE_RULES: Final[tuple[NoiseRule, ...]] = (
    # RFC 3834: Auto-Submitted, любое присутствующее значение кроме «no».
    _default("header", "auto-submitted", "not_equals_or_absent", "no"),
    # RFC 3834 (оговорка о Precedence) + практика list-рассылок.
    _default("header", "precedence", "in", "bulk,list,junk"),
    # RFC 2919: List-Id ставят списки рассылки.
    _default("header", "list-id", "present", ""),
    # RFC 2369: List-Unsubscribe — маркер массовой рассылки.
    _default("header", "list-unsubscribe", "present", ""),
    # MS-OXCMAIL: X-Auto-Response-Suppress (All, DR, RN, NRN, OOF, AutoReply).
    _default("header", "x-auto-response-suppress", "contains_any", "All,OOF,AutoReply"),
    # folk-заголовки автоответчиков [ASSUMED A2, 03-RESEARCH].
    _default("header", "x-autoreply", "present", ""),
    # folk-заголовки автоответчиков [ASSUMED A2, 03-RESEARCH].
    _default("header", "x-autorespond", "present", ""),
    # Адресные роботы: CONTEXT.md (noreply@ и т.п.) + конвенция mailer-daemon.
    _default(
        "from_address",
        "",
        "prefix_any",
        "noreply@,no-reply@,mailer-daemon@,postmaster@,bounce",
    ),
)
