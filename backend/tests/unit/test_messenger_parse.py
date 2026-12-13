"""Разбор апдейта платформы: чистая функция над недоверенным вводом (CHAN-06).

Апдейт — данные из-за границы доверия (T-07-05-01, T-07-05-03): поле может
отсутствовать, приехать чужого типа или быть враждебно длинным. Каждый такой
вход выписан отдельным узлом, потому что ломаются они по разным причинам:
служебный апдейт — формой, битый — типом поля, длинный — потолком.

**Апдейты записаны файлами** (``tests/fixtures/telegram_updates/``), а не
собраны в узле: форма апдейта — чужой контракт, и узел, строящий её сам,
проверяет собственное представление о платформе, а не платформу. Сети здесь нет
и быть не может: ``parse_update`` не знает, откуда приехал словарь (снаружи его
даст ``adapters/telegram_client.py``, сид — свой генератор).

**Единицы потолка — предмет отдельного узла.** Платформа считает длину
сообщения в кодовых единицах UTF-16, Python ``len()`` — в кодовых точках, и на
эмодзи эти числа расходятся вдвое. Узел на эмодзи существует ровно затем, чтобы
различить две реализации потолка: на кодовых точках он был бы зелен при обеих,
то есть не доказывал бы ничего (случай №3 каталога EXECUTOR-BRIEF).
"""

from __future__ import annotations

import json
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from corecrm.app.messenger.parse import (
    MAX_BODY_CHARS,
    MalformedUpdate,
    ParsedMessage,
    body_units,
    parse_update,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "telegram_updates"

#: Момент разбора. Задан константой, а не ``datetime.now``: разбор обязан быть
#: воспроизводимым, а верхняя граница даты — проверяемой в точке.
NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)


def _update(name: str) -> dict[str, Any]:
    """Записанный апдейт по имени файла. Отсутствие файла — громкий отказ."""
    payload = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


# ---------------------------------------------------------------------------
# Штатный разбор
# ---------------------------------------------------------------------------


def test_text_message_is_parsed_into_flat_record() -> None:
    """Обычная входящая реплика: все поля из апдейта, ни одного «по умолчанию»."""
    parsed = parse_update(_update("text_message"), now=NOW)

    assert parsed is not None
    assert parsed.external_key == "501234567:4412"
    assert parsed.chat_key == "501234567"
    assert parsed.sender_key == "501234567"
    assert parsed.sender_display == "Ирина Ковалёва"
    assert parsed.text.startswith("Добрый день!")
    assert parsed.direction == "in"
    assert parsed.truncated is False


def test_occurred_at_is_timezone_aware_utc() -> None:
    """``date`` платформы — Unix-секунды; наружу выходит осознанный UTC."""
    parsed = parse_update(_update("text_message"), now=NOW)

    assert parsed is not None
    assert parsed.occurred_at.tzinfo is not None
    assert parsed.occurred_at.utcoffset() == timedelta(0)
    assert parsed.occurred_at == datetime.fromtimestamp(1757320980, tz=UTC)


def test_external_key_is_deterministic_across_repeated_parses() -> None:
    """Повторный разбор ТОГО ЖЕ апдейта даёт тот же ключ (CHAN-02, T-07-05-04).

    Ключ уезжает в уникальный индекс ``messenger_message_tenant_external_uq``:
    недетерминированный ключ означал бы вторую строку той же реплики при каждой
    перевыдаче long polling — то есть дедуп ограничением перестал бы работать,
    не сломавшись.
    """
    first = parse_update(_update("text_message"), now=NOW)
    second = parse_update(_update("text_message"), now=NOW + timedelta(days=3))

    assert first is not None
    assert second is not None
    assert first.external_key == second.external_key
    assert first == second


def test_cyrillic_and_emoji_survive_the_parse() -> None:
    """Имя с эмодзи и кириллицей доходит до записи без порчи и без нормализации."""
    parsed = parse_update(_update("emoji_sender"), now=NOW)

    assert parsed is not None
    assert parsed.sender_display == "Пётр 🚚 Логистика"
    assert "🚛" in parsed.text


# ---------------------------------------------------------------------------
# Направление берётся из САМОГО апдейта
# ---------------------------------------------------------------------------


def test_direction_of_a_bot_reply_is_out() -> None:
    """``from.is_bot`` — единственный источник направления; папок у канала нет."""
    parsed = parse_update(_update("bot_reply"), now=NOW)

    assert parsed is not None
    assert parsed.direction == "out"


def test_direction_of_a_user_message_is_in() -> None:
    """Обе половины признака: не только «бот → out», но и «человек → in»."""
    parsed = parse_update(_update("text_message"), now=NOW)

    assert parsed is not None
    assert parsed.direction == "in"


# ---------------------------------------------------------------------------
# «Нечего учитывать» — None, и это не ошибка
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "edited_message",
        "new_chat_members",
        "message_reaction",
        "callback_query",
        "photo_with_caption",
    ],
)
def test_non_textual_updates_give_none(name: str) -> None:
    """Штатное разнообразие платформы не роняет разбор и не порождает реплику.

    ``photo_with_caption`` в этом списке — ОБЪЯВЛЕННОЕ ограничение, а не
    недосмотр: файл вложения остаётся на платформе, и запись «пришёл текст»
    без него соврала бы о содержимом. Ограничение записано в докстроке модуля
    и проверяется узлом ниже.
    """
    assert parse_update(_update(name), now=NOW) is None


def test_update_without_any_known_payload_gives_none() -> None:
    """Апдейт незнакомого вида — тоже «нечего учитывать», а не падение."""
    assert parse_update({"update_id": 1, "poll": {"id": "7"}}, now=NOW) is None


# ---------------------------------------------------------------------------
# Битый ввод — громкий отказ, никогда «значение по умолчанию»
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["missing_message_id", "chat_id_not_numeric", "date_before_platform"],
)
def test_broken_textual_message_raises(name: str) -> None:
    """Реплика есть, а учесть её нечем: отказ громкий.

    Разница с ``None`` несущая. ``None`` означает «учитывать нечего» —
    служебный апдейт. Здесь текст ЕСТЬ, то есть учитывать надо, а поле,
    которым его учитывают, испорчено. Подстановка умолчания (``message_id=0``,
    ``chat_id=''``) склеила бы разные реплики в одну строку провенанса.
    """
    with pytest.raises(MalformedUpdate):
        parse_update(_update(name), now=NOW)


def test_date_in_the_future_beyond_skew_raises() -> None:
    """Дата вперёд времени разбора — испорченный ввод, а не «просто поздняя».

    Без верхней границы одна враждебная реплика с датой 2099 года встала бы
    первой строкой ленты навсегда: сортировка ленты идёт по времени единицы.
    """
    raw = _update("text_message")
    raw["message"]["date"] = int((NOW + timedelta(days=2)).timestamp())

    with pytest.raises(MalformedUpdate):
        parse_update(raw, now=NOW)


def test_naive_now_is_refused() -> None:
    """Момент разбора без зоны — отказ: сравнение с ним молча соврало бы."""
    with pytest.raises(ValueError):
        parse_update(_update("text_message"), now=datetime(2026, 9, 8, 12, 0))


# ---------------------------------------------------------------------------
# Потолок тела: единицы платформы, и обрезка не молчит
# ---------------------------------------------------------------------------


def test_body_at_the_ceiling_is_not_truncated() -> None:
    """Граница проверена В ТОЧКЕ: ровно потолок проходит целиком."""
    raw = _update("text_message")
    raw["message"]["text"] = "я" * MAX_BODY_CHARS

    parsed = parse_update(raw, now=NOW)

    assert parsed is not None
    assert parsed.truncated is False
    assert body_units(parsed.text) == MAX_BODY_CHARS


def test_body_over_the_ceiling_is_truncated_loudly() -> None:
    """Обрезка не молчит: факт уезжает полем, а не теряется (T-07-05-01)."""
    raw = _update("text_message")
    raw["message"]["text"] = "я" * (MAX_BODY_CHARS + 1)

    parsed = parse_update(raw, now=NOW)

    assert parsed is not None
    assert parsed.truncated is True
    assert body_units(parsed.text) <= MAX_BODY_CHARS


def test_the_ceiling_counts_utf16_units_not_code_points() -> None:
    """Единицы потолка — те же, что у платформы, и узел их РАЗЛИЧАЕТ.

    Эмодзи занимает ДВЕ кодовые единицы UTF-16 и ОДНУ кодовую точку. Текст из
    ``MAX_BODY_CHARS`` эмодзи умещается в потолок при счёте кодовыми точками и
    не умещается при счёте единицами UTF-16. Реализация обязана обрезать —
    иначе потолок объявлен не в тех единицах, в которых его считает платформа.
    """
    raw = _update("text_message")
    raw["message"]["text"] = "🚚" * MAX_BODY_CHARS

    parsed = parse_update(raw, now=NOW)

    assert parsed is not None
    assert parsed.truncated is True
    assert len(parsed.text) == pytest.approx(MAX_BODY_CHARS // 2, abs=1)
    assert body_units(parsed.text) <= MAX_BODY_CHARS


def test_truncation_never_splits_a_surrogate_pair() -> None:
    """Обрезка режет по кодовой точке: половина суррогатной пары — битый текст.

    Цена названа: результат может оказаться на ОДНУ единицу короче потолка,
    когда граница попадает внутрь астрального символа. Направление ошибки
    безопасное — недобор, а не перебор.
    """
    raw = _update("text_message")
    raw["message"]["text"] = "a" + "🚚" * MAX_BODY_CHARS

    parsed = parse_update(raw, now=NOW)

    assert parsed is not None
    assert parsed.truncated is True
    assert body_units(parsed.text) in (MAX_BODY_CHARS - 1, MAX_BODY_CHARS)
    # Битая пара не пережила бы кодирование в UTF-8 (это и есть проверка).
    parsed.text.encode("utf-8")


# ---------------------------------------------------------------------------
# Автопривязки нет, и это свойство ЖИВОГО класса, а не списка в узле
# ---------------------------------------------------------------------------


def test_parsed_message_carries_no_identity_field() -> None:
    """Ни одного поля, которым можно привязать чат к лицу (T-07-05-03).

    Перебирается ЖИВОЙ класс, а не объявленный здесь список имён: узел,
    сверяющий свой список с собой, слеп к шестому полю (находка ``07-02``).
    Решение фазы 3 «over-merge дороже under-merge» распространяется сюда без
    правки, и ``sender_display`` существует ТОЛЬКО ради показа.
    """
    names = {field.name for field in fields(ParsedMessage)}

    forbidden = {"username", "phone", "email", "client_id", "contact_id"}
    assert not (names & forbidden)
    assert not any("username" in name or "phone" in name for name in names)


def test_module_docstring_names_the_units_and_the_diagnostic_sign() -> None:
    """Границы прибора объявлены ПРОВЕРЯЕМО, а не прозой (урок ``07-03``).

    Три утверждения докстроки несущие, и каждое выпало бы молча вместе с
    первым рефакторингом текста: единицы потолка, признак ранней диагностики
    (``username`` как адрес ответа) и объявленное ограничение по вложениям.
    """
    import corecrm.app.messenger.parse as module

    doc = module.__doc__ or ""

    assert "UTF-16" in doc
    assert "username" in doc
    assert "вложени" in doc
