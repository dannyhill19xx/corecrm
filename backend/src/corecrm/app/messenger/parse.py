"""CHAN-06: апдейт платформы → плоская реплика. Чистая функция, ни сети, ни БД.

Вход — уже разобранный JSON апдейта (``Mapping``), выход — :class:`ParsedMessage`
либо ``None``. Откуда приехал словарь, модуль не знает и знать не должен:
снаружи его даст ``adapters/telegram_client.py`` (``getUpdates``), узлы —
записанные файлы ``tests/fixtures/telegram_updates/``. Разделение с
:mod:`corecrm.app.messenger.session` несущее: разбор ничего не знает про
историю чата, правило сессии ничего не знает про формат платформы.

**Два разных исхода на «плохой» вход, и разводить их обязательно.**

* ``None`` — «нечего учитывать»: правка, реакция, служебное событие, вступление
  в чат, сообщение без текста. Это ШТАТНОЕ разнообразие платформы, и падать на
  нём нельзя — один сорт апдейта остановил бы приём всего канала.
* :class:`MalformedUpdate` — «учитывать надо, а нечем»: текст ЕСТЬ, а поле,
  которым реплику учитывают, испорчено (нет ``message_id``, ``chat.id`` не
  число, дата вне разумного диапазона). Здесь молчание дороже отказа:
  подстановка умолчания (``message_id=0``, ``chat_id=""``) склеила бы разные
  реплики в ОДНУ строку провенанса под уникальным индексом
  ``messenger_message_tenant_external_uq`` — то есть дедуп ограничением
  перестал бы работать, не сломавшись.

**Единицы потолка — UTF-16, потому что в них считает платформа.** Bot API
ограничивает текст сообщения 4096 символами, и «символ» там — кодовая единица
UTF-16. Python ``len()`` считает кодовые точки, и на эмодзи числа расходятся
вдвое. Потолок объявлен ЗДЕСЬ, одним местом (:data:`MAX_BODY_CHARS`), и
считается :func:`body_units` — теми же единицами, что у платформы. Обратное
(счёт кодовыми точками) не сломалось бы заметно: потолок просто стал бы вдвое
шире на эмодзи, и узел на кириллице этого не увидел бы.

**Обрезка не молчит.** Превышение потолка отдаётся полем ``truncated``:
молча урезанное тело уехало бы в индекс ASK как полный текст, и человек
получил бы ответ «по всей истории», в котором истории не хватает. Резать
разрешено только по кодовой точке — половина суррогатной пары есть битый
текст; цена названа: результат может быть на ОДНУ единицу короче потолка,
когда граница попала внутрь астрального символа. Направление ошибки
безопасное — недобор, а не перебор.

**Признак ранней диагностики.** Если разбор начал возвращать ``username`` как
адрес ответа — модель канала неверна. Бот не может написать первым («Bots
can't start conversations with users», первоисточник ``core.telegram.org/bots``),
адрес ответа — существующий ``chat_id``, и ничего другого платформа не
принимает. Поэтому :attr:`ParsedMessage.chat_key` строится из ``chat.id``, а
``username`` наружу не выходит вовсе.

**Объявленное ограничение: вложения не учитываются.** Сообщение с фото или
документом даёт ``None``, даже если у него есть подпись. Файл остаётся на
платформе, а запись «пришёл текст» без него соврала бы о содержимом реплики.
Это ограничение ОБЪЯВЛЕНО (узел ``test_non_textual_updates_give_none`` его
утверждает), а не обнаружено; снятие — предмет отдельного плана, вместе с тем,
куда класть сам файл.

**Автопривязки чата к лицу нет.** ``sender_display`` существует ТОЛЬКО ради
показа и не участвует ни в одном сопоставлении: решение фазы 3 «over-merge
дороже under-merge» (``0013_mail.py:52–60``) распространяется сюда без правки
(T-07-05-03).

**Форма :class:`ParsedMessage` канало-нейтральна, и довод — цепочка, а не
второй канал.** ``record_message`` (план ``07-07``) принимает один тип, а не
объединение по каналам; разбора WhatsApp здесь нет и «на будущее» он не
пишется — канал объявленная заглушка (``app/messenger/channels.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

__all__ = [
    "FUTURE_SKEW",
    "MAX_BODY_CHARS",
    "PLATFORM_EPOCH_FLOOR",
    "MalformedUpdate",
    "ParsedMessage",
    "body_units",
    "parse_update",
]

#: Потолок тела реплики В КОДОВЫХ ЕДИНИЦАХ UTF-16 (T-07-05-01). Число взято у
#: платформы, а не выбрано: Bot API ограничивает текст сообщения 4096
#: символами, и считает их именно так. Наш потолок поэтому никогда не строже
#: платформенного — законная реплика через него проходит целиком.
#:
#: Обратное направление сделано ДИАГНОСТИКОЙ: ``truncated=True`` на реплике,
#: пришедшей от самой платформы, означает, что платформа подняла свой лимит, —
#: и это видно полем, а не по жалобе человека на пропавший текст.
MAX_BODY_CHARS: Final = 4096

#: Нижняя граница разумной даты: раньше Bot API не существовало, значит и
#: реплики из него быть не могло. Апдейт с ``date`` меньше этого — испорченный
#: ввод, а не «старая переписка».
PLATFORM_EPOCH_FLOOR: Final = datetime(2015, 6, 24, tzinfo=UTC)

#: Насколько дата реплики может опережать момент разбора. Часы платформы и
#: контура не синхронизированы, и минуты расхождения — норма. Без верхней
#: границы одна враждебная реплика с датой 2099 года встала бы первой строкой
#: ленты навсегда: сортировка ленты идёт по времени единицы.
FUTURE_SKEW: Final = timedelta(minutes=5)

#: Виды апдейтов, которые содержат реплику. Всё остальное — ``None``.
#: Перечисление, а не «взять первый словарь»: ``edited_message`` по форме
#: неотличим от ``message``, и «взять что найдётся» учло бы правку как новую
#: реплику.
_MESSAGE_KEY: Final = "message"


class MalformedUpdate(ValueError):
    """Реплика есть, а учесть её нечем.

    Отказ ГРОМКИЙ намеренно: см. докстроку модуля про два исхода. Тихое
    умолчание здесь ломает дедуп ограничением, не ломая ничего видимого.
    """


@dataclass(frozen=True, slots=True)
class ParsedMessage:
    """Плоский результат разбора одной реплики.

    Заморожен: результат разбора — факт о чужом апдейте, а не состояние
    процесса. Полей идентичности здесь НЕТ и быть не должно (см. докстроку
    модуля про автопривязку) — узел ``test_parsed_message_carries_no_identity_field``
    перебирает живой класс и краснеет на шестом поле, а не на списке имён.
    """

    #: Идентичность реплики для дедупа: ``{chat_id}:{message_id}``. Уезжает в
    #: ``app.messenger_message.external_key`` под уникальный
    #: ``(tenant_id, channel, external_key)``. ``message_id`` уникален В
    #: ПРЕДЕЛАХ ЧАТА, поэтому одного его мало.
    external_key: str

    #: Адрес ответа. Единственный, который принимает платформа.
    chat_key: str

    #: Кто написал. Может отсутствовать (у части апдейтов автора нет).
    sender_key: str | None

    #: Отображаемое имя. Только показ, никакого сопоставления.
    sender_display: str

    #: Текст реплики, уже обрезанный по :data:`MAX_BODY_CHARS`.
    text: str

    #: Момент реплики, tz-aware UTC.
    occurred_at: datetime

    #: ``in`` / ``out``. Берётся из САМОГО апдейта (``from.is_bot``), а не из
    #: папки или маршрута: у почты направление угадывалось по Sent, и это был
    #: второй дом факта.
    direction: str

    #: Резали ли тело. Факт обрезки не молчит — см. докстроку модуля.
    truncated: bool


def body_units(text: str) -> int:
    """Длина текста в кодовых единицах UTF-16 — теми же единицами, что у платформы."""
    return len(text.encode("utf-16-le")) // 2


def _truncate(text: str) -> tuple[str, bool]:
    """Обрезка по потолку, никогда не рвущая суррогатную пару."""
    if body_units(text) <= MAX_BODY_CHARS:
        return text, False
    used = 0
    cut = 0
    for index, char in enumerate(text):
        width = 2 if ord(char) > 0xFFFF else 1
        if used + width > MAX_BODY_CHARS:
            break
        used += width
        cut = index + 1
    return text[:cut], True


def _require_int(value: Any, field: str) -> int:
    """Целое поле апдейта. ``bool`` — не целое: ``True`` стал бы ``chat_id=1``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise MalformedUpdate(f"поле «{field}» апдейта не является целым: {value!r}")
    return value


def _occurred_at(raw_date: Any, now: datetime) -> datetime:
    """Unix-секунды апдейта → осознанный UTC, с проверкой разумного диапазона."""
    seconds = _require_int(raw_date, "message.date")
    try:
        moment = datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError) as broken:
        raise MalformedUpdate(f"дата апдейта непредставима: {seconds!r}") from broken
    if moment < PLATFORM_EPOCH_FLOOR:
        raise MalformedUpdate(f"дата апдейта раньше появления Bot API: {moment.isoformat()}")
    if moment > now + FUTURE_SKEW:
        raise MalformedUpdate(f"дата апдейта опережает момент разбора: {moment.isoformat()}")
    return moment


def _display(sender: Mapping[str, Any], chat: Mapping[str, Any]) -> str:
    """Отображаемое имя: имя и фамилия автора, иначе название чата. Только показ."""
    parts = [
        str(sender[key])
        for key in ("first_name", "last_name")
        if isinstance(sender.get(key), str) and sender[key]
    ]
    if parts:
        return " ".join(parts)
    title = chat.get("title")
    return title if isinstance(title, str) else ""


def parse_update(raw: Mapping[str, Any], *, now: datetime) -> ParsedMessage | None:
    """Апдейт → реплика, ``None`` — «нечего учитывать», исключение — «учесть нечем».

    ``now`` приезжает АРГУМЕНТОМ, а не берётся часами процесса, и это не
    удобство узлов: без момента сравнения верхняя граница даты (``FUTURE_SKEW``)
    непроверяема, а функция с часами внутри перестаёт быть чистой и её нельзя
    поставить узлом в точке границы.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("момент разбора обязан быть tz-aware: наивный молча соврал бы")

    message = raw.get(_MESSAGE_KEY)
    if not isinstance(message, Mapping):
        return None  # правка, реакция, callback, опрос — нечего учитывать

    text = message.get("text")
    if not isinstance(text, str) or not text:
        return None  # служебное событие, вступление в чат, вложение без текста

    chat = message.get("chat")
    if not isinstance(chat, Mapping):
        raise MalformedUpdate("у реплики нет чата: адреса ответа не существует")
    chat_id = _require_int(chat.get("id"), "chat.id")

    if "message_id" not in message:
        raise MalformedUpdate("у реплики нет message_id: дедуп по ней невозможен")
    message_id = _require_int(message["message_id"], "message.message_id")

    occurred_at = _occurred_at(message.get("date"), now)

    sender = message.get("from")
    sender_map: Mapping[str, Any] = sender if isinstance(sender, Mapping) else {}
    sender_id = sender_map.get("id")
    sender_key = (
        str(sender_id) if isinstance(sender_id, int) and not isinstance(sender_id, bool) else None
    )

    body, truncated = _truncate(text)

    return ParsedMessage(
        external_key=f"{chat_id}:{message_id}",
        chat_key=str(chat_id),
        sender_key=sender_key,
        sender_display=_display(sender_map, chat),
        text=body,
        occurred_at=occurred_at,
        direction="out" if sender_map.get("is_bot") is True else "in",
        truncated=truncated,
    )
