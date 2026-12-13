"""Контракт CHAN-01 для канала: реплика → провенанс → сессия → спаны → лента → outbox.

Докстрока ``app/mail/ingest.py`` объявила этот модуль заранее и дословно:
«мессенджеры фазы 7 лягут в тот же контракт без миграции: их провенанс-таблица
другая, а цепочка ``interaction → history_event → outbox`` та же». Здесь она
исполняется — **своей** публичной функцией :func:`record_message` в **своём**
модуле, с формой и порядком шагов, скопированными один-в-один.

Три несущих свойства ``record_mail`` сохранены буквально:

1. **Вся цепочка идёт в ОДНОЙ транзакции вызывающего.** Сообщение либо стало
   историей целиком — с лентой и событием индексации, — либо не стало вовсе.
   Половинных состояний не существует по построению, и ровно поэтому
   ``offset`` платформы продвигается СНАРУЖИ, ПОСЛЕ commit'а.
2. **Идемпотентность — ограничением, а не проверкой.** Уникальный
   ``(tenant_id, channel, external_key)`` ревизии ``0026``; конфликт означает
   «реплика уже учтена», и цепочка останавливается ранним ``return None``.
   Платформа перевыдаёт апдейт при любом обрыве long polling, и «воркер
   сначала посмотрит» — это гонка, а ограничение гонкой не является.
3. **Спаны пишутся ЗДЕСЬ ЖЕ**, потому что вход индекса ASK один —
   ``public.content_span`` активной версии. Чанкер тоже один
   (:mod:`corecrm.app.chunking`, D-11).

ЧЕМ ЭТА ЦЕПОЧКА ОТЛИЧАЕТСЯ ОТ ПОЧТОВОЙ
--------------------------------------

Таблица существует затем, чтобы следующий читатель не счёл разницу случайной
и не «выровнял» её обратно.

* **Единица истории.** У почты — одно письмо. Здесь — одна СЕССИЯ, которая
  растёт: у чата естественной единицы нет, реплики «Да» и «Хорошо» событиями
  истории не являются. Границу разговора задаёт окно 24 часа, найденное у двух
  платформ (``session.py``), а не выбранное.
* **Классификация.** У почты три исхода (шум → триаж → история), здесь два.
  Шумовых правил у канала нет: в чат бот попадает по приглашению, а не потому,
  что адрес попал в рассылку. Третье значение CHECK'а (``noise``) ревизией
  допущено и производителя не имеет — это названо, а не обнаружено потом.
* **Привязка личности.** У почты лукап приезжает аргументом, потому что
  ingest-цикл батчит его по адресам письма. Здесь ключ отправителя ровно один,
  и запрос идёт в этой же транзакции. Вид идентичности — ``kind='account'``
  вместо ``kind='email'``; CHECK ревизии ``0003`` его уже допускает, миграции
  не нужно.
* **Канал в SQL.** У почты литерал ``'email'`` — канал у неё один. Здесь
  ПАРАМЕТР из реестра: каналов два, и прибитое имя стало бы вторым домом ключа.
  Рубеж держит ``tests/boundary/test_span_source_kind.py``.
* **Тред.** У почты ``group_id`` и JWZ-слияние. Здесь тредов нет вовсе.
* **Направление.** У почты выводится из папки (второй дом факта), здесь
  приходит из самого апдейта.
* **Заголовок ленты.** У почты — сырая тема. Здесь — канал и собеседник
  (P7-04): темы у сессии нет, значит в списке источников ответа ASK встанет
  ровно ``title``, и «Переписка» без имени была бы безадресной ссылкой.
* **Разбор неопознанного.** У почты — строка ``app.triage_item``. Здесь только
  провенанс, и причина ниже.

ОЧЕРЕДЬ РАЗБОРА СЕГОДНЯ НЕ ПРИНИМАЕТ РЕПЛИКУ, И ЭТО ОБЪЯВЛЕНО, А НЕ ЗАБЫТО
--------------------------------------------------------------------------

План предписывал неопознанному собеседнику уезжать в ``app.triage_item`` —
«механизм и экран фазы 3 уже построены». Проверка каталога показала, что
очередь разбора **почтовая в трёх слоях сразу**: колонка ``mail_message_id``
объявлена ``not null`` с внешним ключом на ``app.mail_message`` (ревизия
``0013``), запрос очереди соединяется с ``app.mail_message``, и три команды
разбора адресуют письмо. Строку про реплику туда физически не положить.

Поэтому неопознанная реплика записывается провенансом с
``classification='triage'`` и цепочку не продолжает: взаимодействие не
создаётся, история клиента не появляется, клиент молча не заводится
(``CLIENT-11``). Это всё, что защищает рубеж; чего сегодня НЕТ — пути, которым
человек эту реплику увидит. Отсутствие сделано ОБЪЯВЛЕННЫМ: узел
``tests/integration/test_messenger_ingest.py`` читает каталог и покраснеет в
день, когда очередь научится принимать канал. Развилка (третья ревизия против
разбора внутри канала) возвращена координатору — правило фазы запрещает
заводить третью ревизию решением исполнителя.

РОСТ СЕССИИ: ДВЕ ЛОВУШКИ, И ВТОРАЯ МОЛЧИТ
-----------------------------------------

Вторая и последующие реплики дописываются в ту же сессию
(:func:`_continue_session`, план ``07-09``). Обе ошибки роста дают зелёный
продукт и красный ответ ASK, поэтому названы здесь, а не в закрытом плане.

* **Коллизия ``span_id``.** :func:`~corecrm.app.chunking.chunk_record` не умеет
  смещений: ``ord`` считается от нуля, а :func:`~corecrm.domain.spans.span_id`
  заморожен и считается ИЗ ``ord``. Наивная дописка выдала бы второму фрагменту
  ключ первого — либо падение первичного ключа, либо (страшнее) молча
  потерянный фрагмент и потерянная ссылка. Лечение: ``ord`` смещается на
  ``ord_base`` у ЕДИНСТВЕННОГО вызывающего, чанкер не трогается.
* **``clean_body`` режет ПРЕФИКС.** Он возвращает начало сырого текста,
  оборванное на первой строке-маркере. Для письма это верно; на СКЛЕЕННОМ теле
  сессии первое же «Всего доброго» выбросило бы из индекса все последующие
  реплики, не подняв ни одного исключения. Лечение: чанкуется РЕПЛИКА, и
  правило очистки работает внутри неё, где оно осмысленно.

**Симптом, по которому регрессию опознают через полгода: «ASK не знает того,
что человек видит в карточке».** Он общий у обеих ловушек и ни в одной из них
не сопровождается ошибкой.

Строка ленты при росте НЕ трогается вовсе — третьего ослабления
append-only-триггера не потребовалось: превью берётся из обновляемого
``public.interaction``, а не из ``history_event.body``.

Слой ``app``: БД — только через порт ``UnitOfWork``; ни драйвера БД, ни
HTTP-клиента здесь нет и им сюда нельзя. Протокол живёт в
``adapters/telegram_client.py``, апдейты приходят словарями, а разбирает их
чистый :mod:`corecrm.app.messenger.parse`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, LiteralString, NamedTuple
from uuid import UUID

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, chunk_record
from corecrm.app.identity_keys import canonicalizer_for_write, key_of
from corecrm.app.mail.ingest import (
    BODY_PREVIEW_CHARS,
    CHANNEL_ORIGIN,
    INTERACTION_CREATED,
    PAYLOAD_ACTOR_KIND,
    PAYLOAD_DEPTH,
    EventOrigin,
)
from corecrm.app.messenger.channels import channel_of
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.messenger.session import continues_session, session_external_id
from corecrm.app.outbox import publish
from corecrm.app.ports import UnitOfWork
from corecrm.domain.ids import TenantId
from corecrm.domain.spans import span_id

__all__ = [
    "RECORD_NAMESPACE",
    "REPLY_SEPARATOR",
    "SESSION_CONTINUES",
    "SESSION_EXISTING",
    "SESSION_OPENED",
    "RecordedMessage",
    "feed_event_id",
    "provenance_id",
    "record_message",
    "session_id",
    "session_title",
]

#: Namespace идентификаторов записей цепочки приёма. Выбран один раз; смена
#: означает, что строки, положенные до неё, получили бы другие идентификаторы —
#: то есть повторный проход по уже принятой реплике перестал бы узнавать
#: собственную запись.
#:
#: Отличен и от :data:`corecrm.domain.spans.SPAN_NAMESPACE`, и от
#: ``corecrm.seed.rng.SEED_NAMESPACE`` намеренно, тем же доводом, каким они
#: отличны друг от друга: общий namespace создал бы соблазн посчитать чужой
#: идентификатор здешней формулой.
RECORD_NAMESPACE: Final = uuid.UUID("5c4d7a30-0000-5000-8000-000000000026")

#: Исход: реплика открыла новую сессию, цепочка прошла целиком.
SESSION_OPENED: Final = "opened"

#: Исход: сессия уже существует по своему ключу — вставка упёрлась в частичный
#: уникальный индекс. Провенанс связывается с ней, ленты и события НЕ будет:
#: они были при первом учёте.
SESSION_EXISTING: Final = "existing"

#: Исход: реплика продолжает ОТКРЫТУЮ сессию того же чата — её текст дописан в
#: тело сессии, фрагменты записаны со смещением (:func:`_continue_session`), а
#: строка ленты не тронута. Исход различается ПОЛЕМ, а не отсутствием строк.
SESSION_CONTINUES: Final = "continues"

#: Классификация провенанса. Третье значение CHECK'а (``noise``) ревизией
#: допущено, а производителя у него сегодня НЕТ и не предвидится: шумовых
#: правил у канала нет, потому что в чат бот попадает по приглашению. Ключ без
#: производителя — находка, а не деталь (приём ``07-03``): отсутствие названо
#: здесь, а не обнаружено потом пустой выборкой.
CLASSIFICATION_HISTORY: Final = "history"
CLASSIFICATION_TRIAGE: Final = "triage"

#: Смещение первой реплики в теле сессии. Ноль — не «пока ноль», а координата:
#: тело сессии в момент открытия РАВНО тексту первой реплики. Смещение второй и
#: последующих считается от длины уже записанного тела (:func:`_continue_session`).
FIRST_REPLY_OFFSET: Final = 0

#: Чем реплики разделены в теле сессии. **Пустая строка, и это решение, а не
#: умолчание** — разделитель попадает в три места сразу, и каждое из них
#: сужает выбор:
#:
#: 1. **В координаты.** Его длина входит в ``body_offset`` реплики и в
#:    ``char_from``/``char_to`` её фрагментов. Ошибка здесь не падает — она
#:    сдвигает подсветку цитаты на два символа влево, то есть тихо врёт про
#:    происхождение факта.
#: 2. **В очистку.** Любой будущий читатель, применивший ``clean_body`` к телу
#:    СЕССИИ целиком (показ исходника, превью, поиск), обрежет его по первой же
#:    строке-маркеру. Поэтому декоративная линейка исключена по существу, а не
#:    по вкусу: ``--`` — это sig-dashes, ``_____`` — линейка Outlook, оба стоят
#:    в списке маркеров чанкера и вернули бы ловушку 6 с чёрного хода. Узел
#:    ``test_the_reply_separator_is_not_a_noise_marker`` держит это утверждение.
#: 3. **В глаза человеку.** Тело сессии — то, что показывает ``CLIENT-03``.
#:    Строка-разделитель была бы текстом, которого никто не писал, и она же
#:    попала бы в превью ленты вместо слов собеседника.
#:
#: Пустая строка удовлетворяет всем трём и вдобавок несёт нужную семантику:
#: ``_PARAGRAPH_BREAK`` чанкера видит в ней границу абзацев, поэтому последний
#: абзац одной реплики не склеивается с первым абзацем следующей в один
#: фрагмент. Вторая половина того же узла проверяет и это.
REPLY_SEPARATOR: Final = "\n\n"


@dataclass(frozen=True, slots=True)
class RecordedMessage:
    """Что цепочка сделала с репликой. Заморожен: это отчёт, а не состояние."""

    #: Строка провенанса. ``None`` — ветка роста: она ещё ничего не записала.
    messenger_message_id: UUID | None

    #: Сессия, к которой реплика отнесена. ``None`` у неопознанного собеседника.
    interaction_id: UUID | None

    #: ``history`` либо ``triage`` — то же, что уехало в провенанс.
    classification: str

    #: Один из :data:`SESSION_OPENED` / :data:`SESSION_EXISTING` /
    #: :data:`SESSION_CONTINUES`. Исход различается ПОЛЕМ, а не отсутствием
    #: строк: «ничего не записано» одинаково выглядит у ветки роста и у
    #: сломанной цепочки.
    session: str


def session_title(channel: str, person: str | None) -> str:
    """Заголовок сессии: «Переписка в Telegram с Мариной Соколовой».

    **Заголовок замороженный** (``history_event`` append-only): он же сегмент
    «где» у источника ответа ASK, потому что темы у сессии нет. Поэтому он
    обязан назвать КАНАЛ и СОБЕСЕДНИКА (P7-04) — «Переписка» без них делает
    ссылку критерия 4 безадресной.

    Имя канала берётся из реестра, а не пишется здесь: подпись канала живёт
    одним домом на продукт (``channels.labels``), и второе её объявление
    разошлось бы с интерфейсом молча.

    Имя собеседника подставляется КАК ПРИШЛО: падеж продукт не склоняет и
    склонять не умеет — то же решение и та же запись, что у
    ``FEED_SESSION_TITLE`` в ``copy.ts``.
    """
    known = channel_of(channel)
    name = (person or "").strip()
    return f"Переписка в {known.label} с {name}" if name else f"Переписка в {known.label}"


# ---------------------------------------------------------------------------
# Идентификаторы записей цепочки — ПРОИЗВОДНЫЕ, а не случайные
# ---------------------------------------------------------------------------
#
# **Все три считаются из того же натурального ключа, по которому стоит
# уникальное ограничение схемы.** До плана ``07-18`` это были три вызова
# ``uuid.uuid4()``, и три довода против случайности здесь сходятся в один:
#
# 1. **Идентификатор строки — функция её ключа, а не второй ответ на тот же
#    вопрос.** ``insert ... on conflict do nothing returning id`` на конфликте не
#    возвращает НИЧЕГО, и цепочке приходится вторым запросом искать строку,
#    которую она только что не вставила (:data:`_EXISTING_INTERACTION_SQL`).
#    Производный идентификатор отвечает на этот вопрос без похода в базу, потому
#    что он и есть та же функция того же ключа. Запрос оставлен — он читает и
#    строку, положенную ДО этой правки, — но перестал быть единственным способом
#    узнать своё.
# 2. **Прецедент в этом же модуле.** :func:`~corecrm.domain.spans.span_id`
#    производен и заморожен ровно затем, чтобы ссылка на цитату резолвилась
#    после любой переиндексации. Спан сессии считается ИЗ ``interaction_id``:
#    случайный корень делал производную цепочку случайной целиком.
# 3. **Сид обязан быть воспроизводим побайтово** (``DATA-02``). Он кладёт
#    синтетические сессии ЭТОЙ цепочкой (план ``07-18``), а ``uuid4`` в ней
#    означал бы, что два ``corecrm seed`` дают разные идентификаторы
#    взаимодействий, фрагментов и строк ленты. ``app/ports.py`` объявил порт
#    ``IdGen`` ровно по этому поводу («``uuid4()`` прямо в коде генератора
#    убивает воспроизводимость сида тише всего»); производный идентификатор
#    закрывает тот же повод, НЕ заводя второго производителя — а шов с двумя
#    производителями одного факта и есть болезнь, которую фаза ловит.
#
# Столкновений производные идентификаторы добавить не могут: материал каждого
# включает тенант, канал и тот самый ключ, по которому уникальное ограничение
# уже стоит, — значит два разных ключа дают два разных ``uuid5``, а один ключ
# упирается в ``on conflict``, как и прежде.


def provenance_id(tenant_id: UUID, channel: str, external_key: str) -> UUID:
    """Идентификатор строки ``app.messenger_message``.

    Материал — ключ уникального индекса ``messenger_message_tenant_external_uq``
    ``(tenant_id, channel, external_key)``, разделитель ``|``: он не встречается
    ни в UUID, ни в ключе канала, поэтому склеиться в неоднозначность пара не
    может.
    """
    return uuid.uuid5(RECORD_NAMESPACE, f"messenger_message|{tenant_id}|{channel}|{external_key}")


def session_id(tenant_id: UUID, channel: str, external_id: str) -> UUID:
    """Идентификатор сессии — строки ``public.interaction``.

    Материал — ключ частичного уникального индекса
    ``interaction_tenant_channel_external_uq (tenant_id, channel, external_id)``.
    ``external_id`` строит :func:`~corecrm.app.messenger.session.session_external_id`,
    и он уже детерминирован по построению (``{канал}:{чат}:{epoch открытия}``).
    """
    return uuid.uuid5(RECORD_NAMESPACE, f"interaction|{tenant_id}|{channel}|{external_id}")


def feed_event_id(interaction_id: UUID) -> UUID:
    """Идентификатор строки ленты, порождённой открытием сессии.

    Материал — сама сессия: строка ленты у сессии ровно одна (рост тела ленту не
    трогает — ``history_event`` append-only), поэтому второго слагаемого ключу не
    нужно. Рост сессии сюда не заходит вовсе.
    """
    return uuid.uuid5(RECORD_NAMESPACE, f"history_event|interaction|{interaction_id}")


# ---------------------------------------------------------------------------
# SQL цепочки
# ---------------------------------------------------------------------------

#: Привязка чата к лицу. Значение — КЛЮЧ отправителя, а не отображаемое имя:
#: имя меняется в настройках платформы за секунду, и привязка по нему
#: рассыпалась бы молча. Автопривязки по имени/username нет вовсе — решение
#: фазы 3, «over-merge дороже under-merge».
#:
#: Сравнение — по ключу точки ``identity.canonicalize`` (``match_key``, план
#: ``12-13``); печать — ``value``. Ключ отправителя канонизирует реализация
#: контура по виду ``account`` — тому же, что в предикате. Без реализации ключ
#: равен значению, и сравнение остаётся точным.
_IDENTITY_SQL: Final[LiteralString] = (
    "select i.contact_id, c.client_id"
    "  from public.identity as i"
    "  join public.contact as c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
    " where i.kind = 'account' and i.match_key = %s and c.client_id is not null"
    " limit 1"
)

#: Самая свежая реплика чата, у которой есть сессия, плюс число реплик этой
#: сессии. Ровно тот запрос, ради которого ревизия ``0026`` завела индекс
#: ``(tenant_id, channel, chat_key, occurred_at desc)``: по возрастающему
#: индексу тот же вопрос стал бы проходом по всей переписке чата.
#:
#: Тенант в предикате не назван — его ставит RLS. Назвать его здесь значило бы
#: завести второй рубеж изоляции рядом с настоящим, и разошлись бы они молча.
_OPEN_SESSION_SQL: Final[LiteralString] = (
    "select m.interaction_id, m.occurred_at,"
    "  (select count(r.id) from app.messenger_message as r"
    "    where r.tenant_id = m.tenant_id and r.interaction_id = m.interaction_id)"
    "  from app.messenger_message as m"
    " where m.channel = %s and m.chat_key = %s and m.interaction_id is not null"
    " order by m.occurred_at desc"
    " limit 1"
)

#: CHAN-02 ограничением: конфликт означает «реплика уже учтена прежним
#: проходом», и цепочка обязана остановиться ДО всего остального.
#:
#: ``sender_match_key`` (ревизия ``0051``, критерий 20 § Phase 12.1) назван ЯВНО:
#: умолчание триггера (``:= sender_key``) — для вставок мимо продукта, и
#: канонизирующий контур получил бы от него точный ключ молча. Колонка последней —
#: позиции прежних параметров не сдвигаются.
_INSERT_MESSAGE_SQL: Final[LiteralString] = (
    "insert into app.messenger_message"
    " (id, tenant_id, channel, external_key, chat_key, direction, sender_key,"
    "  sender_display, body_text, body_offset, raw, occurred_at, classification,"
    "  sender_match_key)"
    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)"
    " ON CONFLICT (tenant_id, channel, external_key) DO NOTHING"
    " returning id"
)

# Pitfall 5: частичный индекс interaction_tenant_channel_external_uq требует
# предиката в conflict target — WHERE external_id IS NOT NULL обязателен, иначе
# PostgreSQL не находит арбитра-индекс и INSERT падает.
#
# Канал приезжает ПАРАМЕТРОМ, а не литералом (у почты он литерал 'email'):
# каналов два, и прибитое имя стало бы вторым домом ключа рядом с реестром.
# subject остаётся NULL намеренно: темы у сессии нет, и подстановка заголовка
# сюда сделала бы `subject ?? title` источника ASK бессмысленным.
_INSERT_INTERACTION_SQL: Final[LiteralString] = (
    "insert into public.interaction"
    " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
    "  subject, body, record_class, external_id)"
    " values (%s, %s, %s, %s, %s, %s, %s, null, %s, 'observed', %s)"
    " ON CONFLICT (tenant_id, channel, external_id) WHERE external_id IS NOT NULL DO NOTHING"
    " returning id"
)

_EXISTING_INTERACTION_SQL: Final[LiteralString] = (
    "select id from public.interaction where channel = %s and external_id = %s"
)

_LINK_INTERACTION_SQL: Final[LiteralString] = (
    "update app.messenger_message set interaction_id = %s where id = %s"
)

#: Клиент сессии и ДЛИНА её тела на этот момент — два ответа одним походом.
#:
#: Клиент берётся у СЕССИИ, а не у отправителя реплики: в чат может написать
#: кто угодно, а фрагмент обязан попасть в корпус того клиента, чью историю эта
#: сессия составляет. Взять его у отправителя значило бы завести второй ответ на
#: тот же вопрос — и разошлись бы они молча, на первой же реплике постороннего.
#:
#: Длина считается ДО дописывания и в символах (``length``, не ``octet_length``):
#: координаты спанов и ``body_offset`` — символьные, как в Python.
_SESSION_BODY_SQL: Final[LiteralString] = (
    "select client_id, length(body) from public.interaction where id = %s"
)

#: Следующий свободный ``ord`` фрагмента этой сессии в активной версии нарезки.
#:
#: ``coalesce(max(ord), -1) + 1``, а не ``count(*)``: у сессии, чья реплика после
#: очистки оказалась пустой, число фрагментов и следующий номер — разные числа
#: только при дырах, но ``max`` не зависит от них по построению, а ``count`` —
#: зависит. Версия в предикате обязательна: ``content_span`` намеренно держит
#: строки всех версий рядом (D-05), и без неё номер поехал бы от чужой нарезки.
#:
#: Тенант в предикате не назван — его ставит RLS, как и у остальных запросов
#: модуля. Видимость же гарантируется тем, что политика ``content_span`` стоит и
#: на ``using``, и на ``with check``: роль, которой позволено ВСТАВИТЬ фрагмент
#: сессии, видит и уже вставленные — то есть «max по пустому множеству» из-за
#: политики невозможен.
_SPAN_TAIL_SQL: Final[LiteralString] = (
    "select coalesce(max(ord), -1) + 1 from public.content_span"
    " where source_id = %s and chunker_version = %s"
)

#: Дописывание реплики в тело сессии. Конкатенация делается СЕРВЕРОМ, а не
#: чтением тела в память и обратной записью: второе — это read-modify-write,
#: который на двух одновременных репликах одного чата потерял бы одну из них
#: молча. ``public.interaction`` обновляем намеренно (``grant … update``,
#: ревизия ``0003``), в отличие от append-only ``history_event``.
_APPEND_BODY_SQL: Final[LiteralString] = (
    "update public.interaction set body = body || %s where id = %s"
)

# Спаны активной версии — вход индекса ASK. Форма колонок та же, что у писателя
# сида и у приёмника почты: чанкер ОДИН (D-11).
#
# **source_kind приезжает ПАРАМЕТРОМ, и это предмет отдельного гейта**
# (tests/boundary/test_span_source_kind.py). В content_span он несёт КАНАЛ, а не
# имя таблицы (history_search.py говорит это дословно), и значение обязано
# приходить из реестра каналов: прибитый литерал совпадает с ключом ровно до
# первого переименования, а фрагмент с чужим видом источника НЕ падает — он
# просто не находится соединением на выдаче.
#
# Копия вставки не нарушает D-11: D-11 требует одного ЧАНКЕРА, а не одного
# SQL-литерала, и докстрока почтовой вставки запрещает вторую форму У ОДНОГО
# КАНАЛА. Довод против общей параметризованной вставки — в докстроке гейта.
_INSERT_SPAN_SQL: Final[LiteralString] = (
    "insert into public.content_span"
    " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
    "  record_class, char_from, char_to, quote, text, created_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s)"
)

# Тот же состав колонок, что у почты. Отличия: source_id — ссылка на сессию;
# group_id пуст, потому что тредов у чата нет; occurred_at — момент ОТКРЫТИЯ
# сессии, и это осознанная цена (лента не всплывает от новой реплики), а не
# обнаруженное поведение.
_INSERT_FEED_SQL: Final[LiteralString] = (
    "insert into public.history_event"
    " (id, tenant_id, client_id, occurred_at, source_kind, source_id, action_id,"
    "  actor_kind, actor_id, record_class, title, body, tool, payload, group_id)"
    " values (%s, %s, %s, %s, 'interaction', %s, null, 'system', null, 'observed',"
    "  %s, %s, null, %s::jsonb, null)"
)


# ---------------------------------------------------------------------------
# шаги
# ---------------------------------------------------------------------------


class _Sender(NamedTuple):
    """Что приём знает об отправителе реплики до первой записи."""

    #: Лицо и клиент по ключу отправителя — или ``None``: неопознан, ключа нет, автора нет.
    identity: tuple[UUID, UUID] | None

    #: Ключ отправителя для провенанса (``sender_match_key``, ревизия ``0051``) — ТОТ,
    #: которым искали лицо; ``None`` — у реплики нет автора.
    match_key: str | None


async def _identity(uow: UnitOfWork, sender_key: str | None) -> _Sender:
    """Лицо и клиент по ключу отправителя — и ключ отправителя для провенанса.

    Отсутствующий ключ отправителя не спрашивается вовсе: у части апдейтов
    автора нет, и запрос с ``value = NULL`` дал бы тот же ответ ценой лишнего
    похода в базу на каждую такую реплику. Ключа у такой реплики нет тоже.

    **Ключ вычисляется ОДИН раз и уходит в обе стороны** (критерий 20 § Phase 12.1):
    им ищется лицо, и он же ложится в ``sender_match_key`` реплики, которым карточка
    клиента соединяет реплику с идентичностью. Второе вычисление разошлось бы с первым
    на первой реализации с побочным эффектом. Реализация ключа не дала («ключа нет»,
    WR-B02) — поиска нет, а реплика хранит отправителя как пришёл: то же правило, что у
    писателя идентичности (:func:`~corecrm.app.identity_keys.stored_key`).

    **Реализация — под общим замком ключей контура** (WR-B01, T-12.1-17-03): реплика
    теперь ПИШЕТ ключ, и приём, прочитавший имя реализации до коммита
    ``tenant.set_layer`` и вставивший реплику после того, как команда пересчитала
    реплики, оставил бы ключ прежней реализации под новой конфигурацией — карточка не
    узнала бы канал. Замок берётся здесь, до первой записи цепочки; пересчёт ждёт приём,
    приём ждёт пересчёт.
    """
    if sender_key is None:
        return _Sender(None, None)
    # Реализация контура — один раз на реплику (у реплики своя транзакция).
    canonicalize = await canonicalizer_for_write(uow)
    key = key_of(canonicalize, "account", sender_key)
    if key is None:
        return _Sender(None, sender_key)
    cursor = await uow.execute(_IDENTITY_SQL, (key,))
    row = await cursor.fetchone()
    if row is None:
        return _Sender(None, key)
    return _Sender((UUID(str(row[0])), UUID(str(row[1]))), key)


async def _open_session(
    uow: UnitOfWork, *, channel: str, chat_key: str, now: datetime
) -> tuple[UUID, datetime, int] | None:
    """Открытая сессия этого чата — или ``None``.

    «Открытая» решается ЕДИНСТВЕННЫМ домом правила
    (:func:`~corecrm.app.messenger.session.continues_session`): окно 24 часа и
    предел числа реплик. Второго объявления границы здесь нет и быть не должно
    — число найдено у платформ, а не выбрано, и живёт одним домом.
    """
    cursor = await uow.execute(_OPEN_SESSION_SQL, (channel, chat_key))
    row = await cursor.fetchone()
    if row is None or row[0] is None:
        return None
    interaction_id, last_at, replies = UUID(str(row[0])), row[1], int(row[2])
    if not continues_session(last_at, now, replies=replies):
        return None
    return interaction_id, last_at, replies


async def _continue_session(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    known_key: str,
    parsed: ParsedMessage,
    raw: Mapping[str, Any],
    interaction_id: UUID,
    sender_match_key: str | None,
) -> RecordedMessage | None:
    """Реплика в ОТКРЫТУЮ сессию: провенанс, фрагменты со смещением, рост тела.

    Симптом, ради которого написана вся эта ветка и который единственный
    позволит опознать регрессию по жалобе через полгода: **«ASK не знает того,
    что человек видит в карточке»**. Обе ловушки роста дают именно его и обе
    молчат — ни исключения, ни строки в логе.

    ПОРЯДОК ШАГОВ НЕСУЩИЙ
    ---------------------

    1. Клиент сессии и длина тела ДО дописывания. Длина — будущая координата, и
       считать её после дописывания значило бы получить координату конца.
    2. Провенанс. Он идёт ДО любой записи, потому что именно его уникальный
       ``(tenant_id, channel, external_key)`` держит идемпотентность повтора:
       перевыдача апдейта внутри открытого окна обязана остановиться здесь и не
       дописать тело второй раз. До этого плана повтор перехватывался ПРОВЕРКОЙ
       (ветка не писала ничего) — различие названо в ``07-07`` заранее и
       закрыто здесь (D11).
    3. Связь реплики с сессией — тем же ``update``, что у открытия.
    4. Следующий свободный ``ord`` и нарезка ОДНОЙ реплики со сдвигом обоих
       смещений. Оба обязательны: первое стережёт ``span_id`` от коллизии,
       второе — координаты цитаты от съезда.
    5. Дописывание тела. Последним: до него ``length(body)`` обязан отвечать
       про состояние ДО реплики.

    **Строка ленты не трогается ни одним запросом.** Ни ``title``, ни ``body``
    превью: событие истории — факт наблюдения, и «освежить превью» здесь
    означало бы третье ослабление append-only-триггера ради удобства виджета.
    Свежесть берётся из ``public.interaction`` и из провенанса — механизм экрана
    строит план ``07-10``.

    **Событие индексации ветка НЕ публикует, и это объявлено.** Фрагменты лежат
    в ``content_span`` в той же транзакции, но до следующего события этого
    клиента store не пересобирается. Просто опубликовать ``interaction.created``
    нельзя: то же имя вычитывает durable-консюмер АГЕНТА
    (``adapters/agent_consumer.py``), и каждая реплика открытой сессии заводила
    бы новый ход. Развилка возвращена координатору (``D16``); узел
    ``test_the_growth_of_a_session_publishes_no_indexing_event`` покраснеет в
    день, когда решение примут.

    **Одновременность.** Две реплики одного чата, дописываемые параллельно,
    получат один ``ord_base`` и упрутся в первичный ключ ``content_span`` —
    отказ ГРОМКИЙ, транзакция откатывается целиком, апдейт платформа перевыдаст.
    Молча потерянного фрагмента этот исход не даёт, и это единственное, что
    здесь требуется: канал опрашивается одним воркером.
    """
    cursor = await uow.execute(_SESSION_BODY_SQL, (str(interaction_id),))
    row = await cursor.fetchone()
    if row is None:
        # Внешний ключ (tenant_id, interaction_id) → public.interaction делает
        # этот исход невозможным. Если он всё же наступил, продолжать нельзя:
        # координата реплики не от чего отсчитать, а записанная наугад — ложь,
        # которую потом не отличить от правды.
        raise LookupError(f"сессия {interaction_id} не найдена при росте")
    client_id, body_len_before = UUID(str(row[0])), int(row[1])
    reply_offset = body_len_before + len(REPLY_SEPARATOR)

    message_id = provenance_id(tenant_id, known_key, parsed.external_key)
    cursor = await uow.execute(
        _INSERT_MESSAGE_SQL,
        (
            str(message_id),
            str(tenant_id),
            known_key,
            parsed.external_key,
            parsed.chat_key,
            parsed.direction,
            parsed.sender_key,
            parsed.sender_display,
            parsed.text,
            reply_offset,
            json.dumps(dict(raw), ensure_ascii=False),
            parsed.occurred_at,
            CLASSIFICATION_HISTORY,
            sender_match_key,
        ),
    )
    if await cursor.fetchone() is None:
        # Реплика уже учтена прежним проходом: тело сессии выросло тогда же.
        return None

    await uow.execute(_LINK_INTERACTION_SQL, (str(interaction_id), str(message_id)))

    cursor = await uow.execute(_SPAN_TAIL_SQL, (str(interaction_id), ACTIVE_CHUNKER_VERSION))
    row = await cursor.fetchone()
    ord_base = 0 if row is None else int(row[0])

    await _write_spans(
        uow,
        tenant_id=tenant_id,
        source_kind=known_key,
        interaction_id=interaction_id,
        client_id=client_id,
        parsed=parsed,
        sender=parsed.sender_display or None,
        ord_base=ord_base,
        char_base=reply_offset,
    )

    await uow.execute(_APPEND_BODY_SQL, (f"{REPLY_SEPARATOR}{parsed.text}", str(interaction_id)))

    return RecordedMessage(
        messenger_message_id=message_id,
        interaction_id=interaction_id,
        classification=CLASSIFICATION_HISTORY,
        session=SESSION_CONTINUES,
    )


async def _write_spans(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    source_kind: str,
    interaction_id: UUID,
    client_id: UUID,
    parsed: ParsedMessage,
    sender: str | None,
    ord_base: int = 0,
    char_base: int = 0,
) -> None:
    """Спаны активной версии для открытой сессии — вход индекса ASK.

    Нарезается текст ОДНОЙ реплики, а не склеенное тело сессии, и это не
    оптимизация: ``clean_body`` чанкера возвращает ПРЕФИКС, оборванный на
    первой строке-маркере (прощание, подпись, цитата). На склеенном теле первое
    же «Спасибо!» выбросило бы из индекса все последующие реплики, не подняв ни
    одного исключения. Внутри реплики то же правило осмысленно.

    Для ПЕРВОЙ реплики тело сессии равно её тексту: оба смещения нулевые, и
    умолчания аргументов означают ровно это. Со второй реплики сдвигаются ОБА,
    и каждое стережёт своё:

    * ``ord_base`` — ``span_id`` от коллизии. Функция заморожена и считает ключ
      ИЗ ``ord``; повтор нуля дал бы либо конфликт первичного ключа, либо — что
      страшнее — молча потерянный фрагмент;
    * ``char_base`` — координаты цитаты от съезда. ``chunk_record`` считает их
      от начала ТЕКСТА РЕПЛИКИ, а подсветка ищет их в теле СЕССИИ.

    Смещение живёт здесь, а не в чанкере: научить смещениям ``chunk_record``
    значило бы тронуть замороженную окрестность ``span_id`` ради удобства
    единственного вызывающего. Ключ фрагмента пересчитывается той же
    :func:`~corecrm.domain.spans.span_id`, что и всегда, — от СМЕЩЁННОГО номера.
    """
    for span in chunk_record(
        source_id=interaction_id,
        raw_body=parsed.text,
        occurred_at=parsed.occurred_at,
        subject=None,
        sender=sender,
        direction=parsed.direction,
    ):
        ord_ = ord_base + span.ord
        await uow.execute(
            _INSERT_SPAN_SQL,
            (
                str(span_id(interaction_id, ord_, span.chunker_version)),
                str(tenant_id),
                source_kind,
                str(interaction_id),
                ord_,
                span.chunker_version,
                str(client_id),
                char_base + span.char_from,
                char_base + span.char_to,
                span.quote,
                span.text,
                parsed.occurred_at,
            ),
        )


def _preview(body: str) -> str:
    """Превью тела в строке ленты. Тот же потолок, что у почты: лента — виджет."""
    return body[:BODY_PREVIEW_CHARS]


# ---------------------------------------------------------------------------
# цепочка
# ---------------------------------------------------------------------------


async def record_message(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    channel: str,
    parsed: ParsedMessage,
    raw: Mapping[str, Any],
    origin: EventOrigin = CHANNEL_ORIGIN,
) -> RecordedMessage | None:
    """Цепочка CHAN-01 в одной транзакции вызывающего. Функция — одна.

    Возвращает ``None``, если реплика уже записана (конфликт по
    ``(tenant_id, channel, external_key)``): перевыдача апдейта и повторный
    проход приходят сюда же и уходят ни с чем — это и есть CHAN-02.

    ``raw`` — апдейт целиком. Он уезжает в ``app.messenger_message.raw``
    потому, что у платформы этих байт больше нет: Telegram отдаёт апдейт один
    раз, и разобрать инцидент без них будет нечем.

    ``origin`` — происхождение взаимодействия для события
    ``interaction.created``. Умолчание — приём канала; отправитель исходящих
    (план ``07-11``) передаёт актора СВОЕЙ транзакции по той же причине, что
    команда ``email.send``.

    **Транзакционная граница несущая, а не стилистическая.** Commit делает
    вызывающий; ``offset`` платформы продвигается снаружи и ПОСЛЕ него.
    Разбиение цепочки на две транзакции запрещено: между ними лежит ровно то
    половинное состояние, ради отсутствия которого всё это построено.
    """
    known = channel_of(channel)

    # Оба обращения ниже — ЧТЕНИЯ, и порядок записей ими не задевается:
    # классификация обязана быть известна ДО вставки провенанса (колонка
    # not null), а координата первой реплики — ДО неё же. Ровно так же
    # устроен record_mail: classify() зовётся раньше INSERT'а письма.
    identity, sender_match_key = await _identity(uow, parsed.sender_key)
    open_session = await _open_session(
        uow, channel=known.key, chat_key=parsed.chat_key, now=parsed.occurred_at
    )
    if open_session is not None:
        # Клиент ветке роста приезжает от СЕССИИ, а не отсюда: в открытый чат
        # может написать кто угодно, а фрагмент обязан попасть в корпус того
        # клиента, чью историю эта сессия составляет.
        return await _continue_session(
            uow,
            tenant_id=tenant_id,
            known_key=known.key,
            parsed=parsed,
            raw=raw,
            interaction_id=open_session[0],
            sender_match_key=sender_match_key,
        )

    label = CLASSIFICATION_TRIAGE if identity is None else CLASSIFICATION_HISTORY
    message_id = provenance_id(tenant_id, known.key, parsed.external_key)
    cursor = await uow.execute(
        _INSERT_MESSAGE_SQL,
        (
            str(message_id),
            str(tenant_id),
            known.key,
            parsed.external_key,
            parsed.chat_key,
            parsed.direction,
            parsed.sender_key,
            parsed.sender_display,
            # Потолок тела поставлен разбором (parse.MAX_BODY_CHARS, единицы
            # UTF-16 — теми же, что у платформы), а не схемой и не здесь:
            # число в CHECK'е не меняется без новой ревизии.
            parsed.text,
            FIRST_REPLY_OFFSET,
            json.dumps(dict(raw), ensure_ascii=False),
            parsed.occurred_at,
            label,
            sender_match_key,
        ),
    )
    if await cursor.fetchone() is None:
        # Реплика уже записана прежним проходом — вся цепочка случилась тогда;
        # вторая попытка не пишет НИЧЕГО (CHAN-02).
        return None

    if identity is None:
        # Неопознанный собеседник: провенанс сохранён и переклассифицируем,
        # истории клиента не появляется, клиент молча не заводится (CLIENT-11).
        # Строки очереди разбора здесь НЕТ — см. раздел докстроки модуля:
        # app.triage_item принимает только письмо, и это объявлено, а не забыто.
        return RecordedMessage(message_id, None, CLASSIFICATION_TRIAGE, SESSION_OPENED)

    contact_id, client_id = identity
    external_id = session_external_id(known.key, parsed.chat_key, parsed.occurred_at)
    interaction_id = session_id(tenant_id, known.key, external_id)
    cursor = await uow.execute(
        _INSERT_INTERACTION_SQL,
        (
            str(interaction_id),
            str(tenant_id),
            str(client_id),
            str(contact_id),
            known.key,
            parsed.direction,
            parsed.occurred_at,
            parsed.text,
            external_id,
        ),
    )
    if await cursor.fetchone() is None:
        # Сессия уже учтена под тем же ключом. Ленты и события не будет — они
        # были при первом учёте; провенанс связывается с существующей строкой,
        # потому что след реплики без ссылки неполон.
        cursor = await uow.execute(_EXISTING_INTERACTION_SQL, (known.key, external_id))
        row = await cursor.fetchone()
        existing = None if row is None else UUID(str(row[0]))
        if existing is not None:
            await uow.execute(_LINK_INTERACTION_SQL, (str(existing), str(message_id)))
        return RecordedMessage(message_id, existing, CLASSIFICATION_HISTORY, SESSION_EXISTING)

    await uow.execute(_LINK_INTERACTION_SQL, (str(interaction_id), str(message_id)))

    # Вход индекса ASK: спаны активной версии в ТОЙ ЖЕ транзакции, что сессия.
    # Событие ниже доводит клиента до пересборки store, а пересборка читает
    # ровно эти строки — без них ссылка критерия 4 не имела бы носителя.
    await _write_spans(
        uow,
        tenant_id=tenant_id,
        source_kind=known.key,
        interaction_id=interaction_id,
        client_id=client_id,
        parsed=parsed,
        sender=parsed.sender_display or None,
    )

    await uow.execute(
        _INSERT_FEED_SQL,
        (
            str(feed_event_id(interaction_id)),
            str(tenant_id),
            str(client_id),
            parsed.occurred_at,
            str(interaction_id),
            session_title(known.key, parsed.sender_display),
            _preview(parsed.text),
            json.dumps(
                {
                    "channel": known.key,
                    "direction": parsed.direction,
                    "chat_key": parsed.chat_key,
                    "external_key": parsed.external_key,
                },
                ensure_ascii=False,
            ),
        ),
    )

    # Outbox — существующей функцией и ТЕМ ЖЕ именем события, что у почты.
    # Новое имя означало бы нового durable-консюмера, а очередь уже несёт
    # известный дефект перевыдач (D12, лечение адресовано фазе 11).
    await publish(
        uow,
        tenant=TenantId(tenant_id),
        subject=INTERACTION_CREATED,
        payload={
            "interaction_id": str(interaction_id),
            "client_id": str(client_id),
            "action_id": None,
            PAYLOAD_ACTOR_KIND: origin.actor_kind,
            PAYLOAD_DEPTH: origin.depth,
        },
    )
    return RecordedMessage(message_id, interaction_id, CLASSIFICATION_HISTORY, SESSION_OPENED)
