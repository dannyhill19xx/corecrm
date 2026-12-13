"""Генератор синтетического контура: домен B2B-разработки ПО (D-01).

Модуль строит **строки будущих таблиц**, но ничего не пишет в базу: запись — дело
:mod:`corecrm.seed.loader`. Разделение нужно ровно для одного: дайджест набора
считается по сгенерированным данным, а не по тому, что удалось вставить, — иначе
DATA-02 проверял бы загрузчик, а не генератор.

Три правила, которые здесь механические, а не декларативные:

1. **Системных часов и ``uuid4`` в пакете нет.** Все даты производны от
   обязательного параметра ``reference_now``, все идентификаторы — от
   ``uuid5`` над материалом сида (Pitfall 3). Запрет проверяется AST-сканом
   всего пакета ``corecrm.seed``, а не дисциплиной.
2. **Порядок генерации не влияет ни на одно значение.** Каждая сущность берёт
   свой сид из своей идентичности, а не из положения в цикле (Pitfall 1).
   :func:`build` принимает список ключей клиентов аргументом именно затем, чтобы
   property-тест мог подать его перемешанным.
3. **``content_span.id`` вычисляется ТОЛЬКО функцией
   :func:`corecrm.domain.spans.span_id`.** Второй способ посчитать
   идентификатор фрагмента означал бы, что ссылка на цитату, выданная агентом,
   перестала резолвиться, — то есть отказ центральной ценности продукта.

**Лента истории физическая, и писать в неё обязан каждый источник.** Сид пишет
``public.history_event`` для каждого взаимодействия и каждой заметки. Записи
обоих классов присутствуют обязательно: ``observed`` — наблюдённое (переписка,
документы, заметки человека), ``derived`` — имитация будущих выводов агента.
CLIENT-04 требует, чтобы оба класса были в сиде и различались в интерфейсе.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

import faker

from corecrm.app.agent.budget import MAX_ACTIONS_PER_HOUR
from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES
from corecrm.app.defaults import DEFAULT_ROLES
from corecrm.app.mail.noise import DEFAULT_NOISE_RULES
from corecrm.app.policy import (
    DEFAULT_POLICY_DEFAULT_MODE,
    DEFAULT_POLICY_PAUSED,
    DEFAULT_POLICY_REVISION,
    DEFAULT_POLICY_RULES,
)
from corecrm.app.telephony import TRANSCRIPT_STATES
from corecrm.app.telephony.ingest import (
    CALL_EVENT_TYPES,
    END_EVENT_TYPE,
    LINKEDID_VAR,
)
from corecrm.app.telephony.recording import (
    STATE_AFTER_ATTACH,
    STATE_AFTER_DELETION,
    STATE_AFTER_FAILURE,
    STATE_AFTER_THE_WAIT,
    STATE_WHILE_TRANSCRIBING,
    STATE_WHILE_WAITING,
)
from corecrm.app.telephony.transcript import TRANSCRIPT_STATE_DONE
from corecrm.domain.access import Role
from corecrm.domain.spans import span_id
from corecrm.seed import noise
from corecrm.seed.anchors import Anchor, ExpectedSource
from corecrm.seed.profiles import (
    CHUNKER_VERSION,
    DEFAULT_MASTER_SEED,
    DEFAULT_REFERENCE_NOW,
    GENERATOR_VERSION,
    NEIGHBOUR_EMAIL_DOMAIN,
    NEIGHBOUR_TENANT_SLUG,
    SEED_TENANT_SLUG,
    Profile,
    neighbour_master_seed,
)
from corecrm.seed.rng import faker_for, id_for

__all__ = [
    "DEAL_AGENT_MOVES_MAX",
    "DEAL_LONG_TITLE_CHARS",
    "DEAL_MAIN_CURRENCY",
    "DEAL_SECOND_CURRENCY",
    "EMAIL_DOMAIN",
    "ETALON_UNKNOWN_ADDRESS",
    "MAIL_DOMAIN",
    "MESSENGER_BOT_KEY",
    "MESSENGER_BOT_NAME",
    "MESSENGER_CHANNEL",
    "MESSENGER_TOKEN_FILE",
    "TELEPHONY_NOTICE_TEXT",
    "TELEPHONY_RECORDING_FORMAT",
    "TELEPHONY_RETENTION_DAYS",
    "AgentPolicyRow",
    "CallConversation",
    "CallReplyLine",
    "ClientRow",
    "ContactRow",
    "Dataset",
    "DealSeed",
    "HistoryEventRow",
    "IdentityRow",
    "InteractionRow",
    "MailLetter",
    "MailboxRow",
    "MessengerChannelRow",
    "MessengerReply",
    "MessengerSession",
    "NoiseMark",
    "NoiseRuleRow",
    "NoteRow",
    "RoleCapabilityRow",
    "RoleRow",
    "SpanRow",
    "TelephonyConfigRow",
    "TenantRow",
    "UserRow",
    "account_key",
    "build",
    "call_events",
    "call_hosts",
    "call_material",
    "client_keys",
    "dataset_digest",
    "deal_hosts",
    "deal_material",
    "generated_block",
    "long_name_host",
    "mail_material",
    "mailbox_address",
    "messenger_hosts",
    "messenger_material",
    "neighbour_dataset",
    "neighbour_profile",
    "phone_number",
]

#: Почтовый домен учётных записей контура. ``.test`` зарезервирован RFC 6761 и
#: не резолвится нигде и никогда — синтетика не должна уметь писать живым людям.
EMAIL_DOMAIN: Final = "example.test"

#: Отображаемое имя тенанта по его slug. Таблица, а не вычисление из slug:
#: имя видит человек, и «Контур neighbour» в шапке читалось бы как недоделка.
#:
#: Значение для :data:`~corecrm.seed.profiles.SEED_TENANT_SLUG` — прежнее
#: посимвольно, и это условие, а не совпадение: оно входит в дайджест набора,
#: то есть любая правка здесь сдвинула бы эталон профилей ``small`` и ``large``.
_TENANT_DISPLAY_NAMES: Final[dict[str, str]] = {
    SEED_TENANT_SLUG: "Демонстрационный контур",
    NEIGHBOUR_TENANT_SLUG: "Соседний контур",
}

#: Роль-слоты контактных лиц в адресе почты. Транслитерации в проекте нет, и
#: заводить её ради адреса не стоит: слот кодируется латинской аббревиатурой.
_CONTACT_SLUGS: Final[tuple[str, ...]] = ("pm", "tech", "buy", "acc", "chief")

#: На сколько дней раньше точки отсчёта происходит свежее письмо носителя
#: эталонного юрлица. Ровно эта запись — и ничто другое — делает его первым в
#: списке клиентов (см. ``_client_bundle``).
#:
#: **Один день, а не ноль.** ``reference_now`` — это «сейчас» набора, и запись,
#: случившаяся ровно «сейчас», лежала бы на границе: ``test_history_spans…``
#: требует ``min(ages) >= 0``, и любое будущее округление к минутам сделало бы
#: возраст отрицательным. День даёт запас и остаётся самым свежим событием
#: набора с отрывом: ближайшее чужое событие отстоит минимум на 20 дней
#: (``_notes`` — ``random_int(20, 1040)``, самая близкая к краю выборка во всём
#: генераторе). Отрыв не утверждается комментарием: ``test_reference_client.py``
#: проверяет строгое неравенство по ВСЕМ клиентам набора.
_LATEST_TOUCH_DAYS_BEFORE: Final = 1

#: Домен почтового контура сида: ящик тенанта и Message-ID сидовых писем.
#: ОТЛИЧЕН от :data:`EMAIL_DOMAIN` намеренно: ``example.test`` носит учётки
#: людей и identity контактных лиц, а ``seed.local`` — инфраструктуру канала
#: (адрес ящика CRM, домен Message-ID). Совпади они — ящик тенанта стал бы
#: неотличим от адреса сотрудника, и Sent-scan направления ``out`` проверялся
#: бы на данных, где «от нас» и «нам» смешаны по построению.
MAIL_DOMAIN: Final = "seed.local"

#: Адрес-эталон приёмки из ``03-UI-SPEC.md`` § Typography: самый длинный
#: осмысленный адрес, на котором проверяется перенос ``break-all`` в очереди
#: триажа. Письмо с него входит в класс «неопознанные» (identity такого адреса
#: в сиде нет), поэтому строка с ним гарантированно доезжает до экрана разбора.
ETALON_UNKNOWN_ADDRESS: Final = (
    "anastasia.konstantinopolskaya-vishnevetskaya@severnyj-standart-proizvodstvennoe-obedinenie.ru"
)

#: Канал, который сид ПОДКЛЮЧАЕТ контуру. Один, а не оба: WhatsApp — объявленная
#: заглушка по топологии (входящие Cloud API приходят только вебхуком на публичный
#: сервер), и строка ``enabled = true`` у него означала бы обещание, которого
#: закрытый контур не исполнит ни при какой настройке. Второй канал в контуре
#: виден и без строки: Экран 26 рисует ВСЕ каналы реестра всегда.
MESSENGER_CHANNEL: Final = "telegram"

#: Путь к файлу секрета канала в контуре. То же значение, что объявляет
#: ``compose.yaml`` секретом ``telegram_token``, и тот же паттерн, что у
#: ``app.mailbox.password_file``: в наборе, в дайджесте и в БД живёт ПУТЬ, а
#: значение токена не живёт нигде по построению (ревизия ``0026``).
#:
#: **Пустой файл — законное состояние свежего контура.** Токен выдаёт платформа,
#: продукт его не придумывает; до того, как администратор положит туда значение,
#: цикл приёма видит канал заглушённым с причиной ``not_configured`` — честной
#: заглушкой с исполнимым советом (``corecrm channel set``).
MESSENGER_TOKEN_FILE: Final = "/run/secrets/telegram_token"

#: Ключ отправителя у НАС — то есть у бота контура. Исходящие реплики
#: синтетических сессий приходят с ним, а не с ключом клиента, и это не деталь:
#: ``sender_key`` уезжает в провенанс, и приписать наш ответ учётной записи
#: собеседника значило бы соврать в том самом поле, по которому цепочка ищет лицо.
#:
#: Идентичности с этим значением в наборе НЕТ и быть не должно: бот не является
#: контактным лицом клиента. Поэтому первая реплика каждой сессии обязана быть
#: входящей — исходящая не нашла бы лица и уехала бы в ``triage``.
MESSENGER_BOT_KEY: Final = "700000001"

#: Отображаемое имя бота. Входит в провенанс исходящих реплик и в заголовок
#: сессии не входит: заголовок называет СОБЕСЕДНИКА, а собеседник — клиент.
MESSENGER_BOT_NAME: Final = "Core CRM"

#: Сколько реплик в сессии по счёту. Список закрытый и РАЗНОЙ длины: сессия из
#: одной реплики и сессия из нескольких — разные входы цепочки (открытие против
#: роста), и набор, где у всех сессий одинаково реплик, проверял бы один из них.
_MESSENGER_REPLY_COUNTS: Final[tuple[int, ...]] = (1, 3, 2)

#: На сколько дней раньше точки отсчёта открыта сессия по счёту. Значения
#: убывают и отстоят друг от друга сильно больше суток: окно сессии — 24 часа
#: (``app/messenger/session.py``), и две сессии внутри окна склеились бы в одну.
#:
#: Самая свежая отстоит на 40 дней, и это условие, а не вкус: ближайшее событие
#: генератора отстоит на 20 дней (``_notes``), а носитель эталонного юрлица — на
#: один (``_LATEST_TOUCH_DAYS_BEFORE``). Сессия свежее них перебила бы «последнюю
#: активность» карточки, которую лента и карточка обязаны называть согласованно.
_MESSENGER_SESSION_DAYS_BEFORE: Final[tuple[int, ...]] = (240, 120, 40)

#: Минуты реплик внутри сессии. Всё внутри окна суток — иначе вторая реплика
#: открыла бы вторую сессию, и «сессия, которая растёт» не проверялась бы вовсе.
_MESSENGER_REPLY_MINUTES: Final[tuple[int, ...]] = (0, 7, 19)

#: Текст уведомления о записи разговора (152-ФЗ) — строка конфига ТЕНАНТА.
#:
#: Живёт здесь, а не во фронтенде: литерал на экране обещал бы уведомление,
#: которого АТС не произносит. Значение синтетическое и заведомо не является
#: юридической формулировкой заказчика — она приезжает его конфигом.
TELEPHONY_NOTICE_TEXT: Final = (
    "Разговор записывается для контроля качества обслуживания. "
    "Оставаясь на линии, вы подтверждаете согласие на запись."
)

#: Срок хранения записей в днях. **Выбран так, чтобы часть сидовых звонков ВЫШЛА
#: за срок, а часть — нет**, и это условие, а не вкус: при сроке длиннее самого
#: старого разговора проход удаления по сроку (``retention.erase_expired_recordings``,
#: вызывающий — задача сметания процесса ``corecrm ari``, план ``09-20``) не нашёл
#: бы на сидовом контуре НИ ОДНОГО звонка, и его исправность не была бы наблюдаема
#: вовсе. Смещения разговоров объявлены :data:`_CALL_DAYS_BEFORE`: три из семи
#: старше девяноста дней, четыре — моложе.
TELEPHONY_RETENTION_DAYS: Final = 90

#: Формат записи. Один из двух, допущенных :data:`~corecrm.app.telephony.recording.
#: RECORDING_FORMATS`; ``wav49`` запрещён продуктом (GSM внутри, ``wave.Error``).
TELEPHONY_RECORDING_FORMAT: Final = "wav"

#: Внутренние номера, на которые приходят входящие и с которых идут исходящие.
#: Список закрытый и короткий: номер внутреннего аппарата — свойство плана
#: нумерации КОНКРЕТНОЙ АТС, и синтетика обязана лишь показать форму.
_CALL_EXTENSIONS: Final[tuple[str, ...]] = ("201", "204", "207")

#: Смещения разговоров в днях. Убывают и накрывают всю глубину набора; порог
#: :data:`TELEPHONY_RETENTION_DAYS` стоит ВНУТРИ списка — 410, 180 и 96 старше
#: его, 61, 30, 12 и 3 моложе. Длина списка (7) взаимно проста с длиной цикла
#: состояний (12), поэтому пары «состояние × возраст» не вырождаются в одну.
_CALL_DAYS_BEFORE: Final[tuple[int, ...]] = (410, 180, 96, 61, 30, 12, 3)

#: Сколько минут назад начался разговор, у которого записи ещё ЖДУТ.
#:
#: Отдельный список, а не значение из :data:`_CALL_DAYS_BEFORE`, и причина
#: механическая: ``awaiting_recording`` — состояние ПО ВРЕМЕНИ. Проход
#: ``recording.expire_awaiting_recordings`` переводит в ``no_recording`` всё, что
#: ждёт дольше ``RECORDING_WAIT`` (четыре часа), поэтому разговор, обязанный
#: ОСТАТЬСЯ ждущим, обязан быть моложе четырёх часов. Все три значения — минуты,
#: и все три с запасом внутри окна.
_CALL_WAITING_MINUTES: Final[tuple[int, ...]] = (35, 95, 150)

#: Длительности состоявшихся разговоров в секундах. Закрытый список: длительность
#: едет в ленту сегментом «сколько шёл», и набор из одного значения проверял бы
#: форматирование на одной ветке.
_CALL_DURATIONS: Final[tuple[int, ...]] = (74, 212, 468, 905, 137, 43, 651)

#: Причины разъединения, как их присылает АТС. Пара «код, текст» — оба поля
#: едут в ленту РЯДОМ с фактом и признака «состоялся» не определяют (его считает
#: ``call_report`` по ``state``).
_CALL_CAUSES: Final[tuple[tuple[int, str], ...]] = (
    (16, "Normal Clearing"),
    (17, "User busy"),
    (19, "No answer from user"),
)

#: Целевые состояния расшифровки по счёту разговора. **Цикл содержит все СЕМЬ**
#: (``_validate_profile`` требует, чтобы разговоров было не меньше его длины), и
#: это не украшение: § Density Acceptance фазы 9, пункт 4, снимает все семь в
#: браузере в обеих темах, а контур, в котором встречаются три, делает приёмку
#: зелёной на данных, на которых она ничего не мерит.
#:
#: ``done`` через одно — доля намеренная: расшифрованный звонок и есть рядовой
#: случай, а набор, где семь состояний равновероятны, показывал бы ленту, какой
#: у заказчика не бывает.
_CALL_TRANSCRIPT_STATES: Final[tuple[str, ...]] = (
    TRANSCRIPT_STATE_DONE,
    STATE_WHILE_WAITING,
    TRANSCRIPT_STATE_DONE,
    STATE_AFTER_ATTACH,
    TRANSCRIPT_STATE_DONE,
    STATE_AFTER_THE_WAIT,
    TRANSCRIPT_STATE_DONE,
    STATE_WHILE_TRANSCRIBING,
    TRANSCRIPT_STATE_DONE,
    STATE_AFTER_FAILURE,
    TRANSCRIPT_STATE_DONE,
    STATE_AFTER_DELETION,
)

#: Состояния, при которых у разговора ЕСТЬ текст расшифровки.
#: ``recording_deleted`` входит: текст БЫЛ записан и удалён по сроку хранения, и
#: путь до удаления обязан быть пройден продуктом целиком (``done`` ставится ДО
#: удаления), а не сымитирован пустой версией.
_CALL_STATES_WITH_TEXT: Final[frozenset[str]] = frozenset(
    {TRANSCRIPT_STATE_DONE, STATE_AFTER_DELETION}
)

#: Тип события, заводящего строку разговора, и тип события его конца. Оба
#: СПРОШЕНЫ у приёмника, а не выписаны литералами: множество распознаваемых
#: типов живёт одним домом (``ingest.CALL_EVENT_TYPES``), и прибитое здесь имя
#: совпадало бы с ним ровно до первого переименования — а событие незнакомого
#: типа приёмник молча отбрасывает (``event_is_recordable``), то есть сид тихо
#: перестал бы класть звонки и остался бы зелёным.
_CALL_END_EVENT: Final = END_EVENT_TYPE
_CALL_START_EVENT: Final = "StasisStart"

# Начало НАЗВАНО, а не выбрано из множества. Прежняя редакция брала
# `next(iter(CALL_EVENT_TYPES - {END_EVENT_TYPE}))`, и сегодня остаток
# одноэлементный, то есть значение определено. В день, когда в
# `CALL_EVENT_TYPES` появится третий тип — а докстрока `ingest.py:136-141`
# прямо предупреждает, что Asterisk типы прибавляет, — выражение стало бы брать
# ПРОИЗВОЛЬНЫЙ элемент: порядок обхода `frozenset` строк зависит от
# `PYTHONHASHSEED`, то есть был бы РАЗНЫМ между процессами. Это ровно тот класс,
# который ловят `DATA-02` и `GOLDEN_DATASET_DIGEST`, — но поймали бы они его как
# «сид перестал быть воспроизводимым», без указания на причину, в модуле, весь
# контракт которого есть побайтовая воспроизводимость.
#
# Связь с домом множества при этом НЕ разорвана, а переведена из выбора в
# утверждение: имя, выпавшее из `CALL_EVENT_TYPES`, красит импорт, а не портит
# выборку молча.
# Различие начала и конца проверять нечем: оба `Final` без аннотации, то есть
# `Literal[...]`, и `mypy --strict` краснеет на такое сравнение сам
# (`comparison-overlap`). Второй проверки здесь нет именно поэтому, а не по
# недосмотру.
assert _CALL_START_EVENT in CALL_EVENT_TYPES, (
    f"{_CALL_START_EVENT!r} больше не распознаётся приёмником: сид тихо перестал бы "
    f"класть звонки и остался бы зелёным"
)

#: Сколько реплик в ДЛИННОЙ расшифровке. **Число не назначено, а взято из
#: приёмки:** § Density Acceptance фазы 9, пункт 2, меряет прокрутку ленты на
#: расшифровке в 600 реплик и выводит его из часового разговора. До этого плана
#: такой звонок сажали в контур SQL'ем руками.
_CALL_LONG_REPLIES: Final = 600

#: Длительность длинного разговора в секундах — тот самый час. Реплики
#: раскладываются по нему равномерно (:func:`_call_long_replies`).
_CALL_LONG_DURATION: Final = 3600

#: Первые реплики разговора. Стороны чередуются, первым говорит внутренний
#: (снял трубку), поэтому список отвечающего стоит первым.
_CALL_INTERNAL_LINES: Final[tuple[str, ...]] = (
    "Добрый день, отдел сопровождения, слушаю вас.",
    "Да, вижу вашу заявку, сейчас посмотрю по срокам.",
    "Счёт выставим до конца недели, реквизиты прежние.",
    "Передам инженеру, он свяжется с вами завтра до обеда.",
    "Замечания получили, по каждому вернёмся письмом.",
    "Хорошо, зафиксировал. Что-то ещё?",
    "Тогда до связи, всего доброго.",
)

#: Реплики клиентской стороны. Тексты короткие: в разговоре говорят фразами, а
#: не абзацами, и монолог на страницу проверял бы форму, которой у канала нет.
_CALL_CLIENT_LINES: Final[tuple[str, ...]] = (
    "Здравствуйте! Хотел уточнить по счёту за этап приёмки.",
    "Да, номер заявки у меня перед глазами.",
    "Понял, спасибо. А по доступам что решили?",
    "Нам бы к пятнице, иначе сдвигается вся неделя.",
    "Хорошо, договорились.",
    "И ещё вопрос по протоколу встречи — правки дошли?",
    "Спасибо, до свидания.",
)

#: Граница попыток развести совпавший ИНН (см. :func:`_dedup_tax_ids`).
#:
#: Число названо, потому что оно означает утверждение, а не осторожность. Каждая
#: попытка переcеивает Faker другим материалом, то есть тянет независимое
#: значение из пространства валидных ИНН (десять разрядов с контрольной суммой).
#: Шестьдесят четыре промаха подряд — это не невезение, а признак того, что
#: генератор перестал давать различимые значения: сузился диапазон в самом
#: Faker либо клиентов в профиле стало больше, чем существует ИНН. И то и другое
#: обязано быть громким отказом, а не подвисшей командой сида.
_TAX_ID_ATTEMPTS: Final = 64


# ---------------------------------------------------------------------------
# Строки. Поля повторяют колонки ревизий 0001–0004 один в один.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TenantRow:
    id: UUID
    slug: str
    display_name: str
    timezone: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RoleRow:
    id: UUID
    tenant_id: UUID
    code: str
    display_name: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RoleCapabilityRow:
    tenant_id: UUID
    role_id: UUID
    capability: str


@dataclass(frozen=True, slots=True)
class AgentPolicyRow:
    """Дефолтная ревизия политики агента, с которой приезжает новый тенант.

    **Сид кладёт её ПОТОМУ, что объявление без применения — это константа, а не
    рубеж.** До плана ``06-07`` политику не писал никто: свежий тенант получал
    ``deny`` из ОТСУТСТВИЯ строки, то есть из случайного механизма. Названный
    рубеж ``email.send: deny`` (``app/policy.py``) обязан жить СТРОКОЙ у
    тенанта, иначе утверждение о нём проверяется на самом себе.

    ``created_by`` здесь нет: онбординг — не действие администратора, и
    приписать ему автора значило бы соврать в append-only таблице. Колонка
    ``nullable`` и внешнего ключа не имеет ровно для этого случая.
    """

    id: UUID
    tenant_id: UUID
    revision: int
    paused: bool
    rules: dict[str, str]
    default_mode: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class UserRow:
    id: UUID
    tenant_id: UUID
    email: str
    display_name: str
    manager_id: UUID | None
    is_active: bool
    role_id: UUID
    created_at: datetime

    #: Пароль в открытом виде. Хеширует его загрузчик: argon2 солится случайно,
    #: то есть хеш невоспроизводим по построению и в дайджест набора попасть не
    #: может. Учётки синтетические, и загрузчик печатает их вслух.
    password: str | None


@dataclass(frozen=True, slots=True)
class ClientRow:
    id: UUID
    tenant_id: UUID
    legal_name: str
    short_name: str
    inn: str
    kpp: str
    ogrn: str
    legal_address: str
    responsible_user_id: UUID
    last_activity_at: datetime
    created_at: datetime
    updated_at: datetime

    #: Натуральный ключ — стабильная метка сущности, а не счётчик цикла.
    #: Из него производны сид и идентификатор; добавление клиента не сдвигает
    #: ни одного значения у существующих.
    natural_key: str


@dataclass(frozen=True, slots=True)
class ContactRow:
    id: UUID
    tenant_id: UUID
    client_id: UUID
    full_name: str
    role_title: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class IdentityRow:
    id: UUID
    tenant_id: UUID
    contact_id: UUID
    kind: str
    value: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class InteractionRow:
    id: UUID
    tenant_id: UUID
    client_id: UUID
    contact_id: UUID
    channel: str
    direction: str
    occurred_at: datetime
    subject: str
    body: str
    record_class: str
    external_id: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NoteRow:
    id: UUID
    tenant_id: UUID
    client_id: UUID
    author_user_id: UUID
    body: str
    record_class: str
    occurred_at: datetime
    created_at: datetime


@dataclass(frozen=True, slots=True)
class HistoryEventRow:
    id: UUID
    tenant_id: UUID
    client_id: UUID
    occurred_at: datetime
    source_kind: str
    source_id: UUID
    actor_kind: str
    actor_id: UUID | None
    record_class: str
    title: str
    body: str
    payload: Mapping[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SpanRow:
    id: UUID
    tenant_id: UUID
    source_kind: str
    source_id: UUID
    ord: int
    chunker_version: str

    #: Субъект скоупа индекса — КЛИЕНТ-компания (D-06, ревизия ``0008``). Не
    #: контактное лицо: ``app.can_see('client', subject_id, …)`` в политике
    #: видимости фрагмента спрашивает именно про карточку, и контактный
    #: идентификатор здесь означал бы молчаливый отказ всем.
    subject_id: UUID | None
    record_class: str
    char_from: int
    char_to: int
    page: int | None
    quote: str
    text: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MailboxRow:
    """Конфиг подключённого ящика тенанта — строка ``app.mailbox`` (ревизия 0013).

    Конфигурация тенанта, а не константа кода (решение CONTEXT: подключение
    ящика — конфигом, без UI-мастера). Секрета здесь нет по построению:
    ``password_file`` — путь к файлу (паттерн ``/run/secrets``), значение
    пароля не живёт ни в наборе, ни в дайджесте, ни в БД.
    """

    id: UUID
    tenant_id: UUID
    imap_host: str
    imap_port: int
    imap_security: str
    smtp_host: str
    smtp_port: int
    address: str
    username: str
    password_file: str
    folders: tuple[str, ...]
    enabled: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NoiseRuleRow:
    """Шумовое правило тенанта — строка ``app.noise_rule`` (ревизия 0013).

    Состав — ИМПОРТ ``corecrm.app.mail.noise.DEFAULT_NOISE_RULES``, а не копия:
    два перечня одного набора расходятся молча, и сид начал бы сеять правила,
    которых classify не знает. Идентификатор — ``id_for``: ``id`` дефолтного
    правила в константе один на всех, а колонка ``app.noise_rule.id`` —
    глобальный первичный ключ, то есть два тенанта с одним id не загрузились бы.
    """

    id: UUID
    tenant_id: UUID
    rule_kind: str
    header_name: str | None
    match_kind: str
    value: str
    enabled: bool
    note: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MessengerChannelRow:
    """Конфиг подключённого канала тенанта — строка ``app.messenger_channel`` (``0026``).

    Прецедент и довод — :class:`MailboxRow` дословно: ящик кладётся сидом, и
    ровно поэтому почта работает на свежем контуре без ручных действий. До этой
    строки у таблицы не было ни одного писателя вовсе, и свежий контур отдавал
    ``not_configured`` навсегда.

    **``last_seen_at`` полем НЕ является, и это решение.** Отметка «канал
    отвечал» — НАБЛЮДЕНИЕ, и писать его имеет право только процесс, который
    ходил в платформу (``0026`` выдала прикладной роли колоночный
    ``update (last_seen_at)`` ровно затем). Сид, объявивший канал отвечавшим,
    соврал бы про то, поднимался ли цикл приёма.

    **``forbidden_by_law`` полем тоже не является.** Запрет по праву адресует
    КЛАСС организаций (41-ФЗ), и продукт не имеет права угадывать класс
    заказчика: умолчание колонки ``false`` — единственное честное значение для
    синтетического контура.
    """

    tenant_id: UUID
    channel: str
    enabled: bool
    token_file: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TelephonyConfigRow:
    """Конфиг телефонии тенанта — строка ``app.telephony_config`` (``0031``).

    Прецедент и довод — :class:`MailboxRow` и :class:`MessengerChannelRow`
    дословно: строка конфигурации кладётся СИДОМ, и ровно поэтому канал работает
    на свежем контуре без ручных действий.

    **Без этой строки не работает не экран, а ЗАКОН.** ``retention._EXPIRED_SQL``
    делает ``join app.telephony_config``, то есть тенант без строки конфига не
    отдаёт сметанию НИ ОДНОГО звонка — и это явное поведение продукта («срока он
    не назначал»), а не сбой. Пока строки не было, проход удаления записей по
    сроку хранения (152-ФЗ) на сидовом контуре не находил ничего, а прогон был
    зелен: выборка, вернувшая пусто, ошибкой не является.

    **Идентификатора у строки нет:** первичный ключ — ``tenant_id`` (ревизия
    ``0031``), потому что у тенанта не бывает двух конфигураций телефонии.
    """

    tenant_id: UUID
    notice_text: str
    retention_days: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class MessengerReply:
    """Одна реплика синтетической сессии — до того, как стала строкой провенанса.

    Материал, а не строка БД: в базу реплику приводит ПРОДУКТОВАЯ цепочка
    (:func:`corecrm.app.messenger.ingest.record_message`), которую зовёт
    загрузчик. То же разделение и тот же довод, что у :class:`MailLetter`:
    данные, положенные параллельным путём, не проверяют ни смещения спанов, ни
    идемпотентность, ни форму ленты — то есть контур выглядел бы рабочим при
    сломанной цепочке.
    """

    #: ``in`` — написал клиент, ``out`` — ответили мы. Первая реплика сессии
    #: обязана быть входящей: исходящая не нашла бы лица (у бота идентичности
    #: нет) и уехала бы в ``triage``, оставив сессию без истории.
    direction: str

    #: На сколько минут позже открытия сессии. Все значения внутри окна суток.
    minutes_after: int

    #: Текст реплики целиком.
    body: str


@dataclass(frozen=True, slots=True)
class MessengerSession:
    """Синтетическая сессия: адрес чата, собеседник и реплики по порядку.

    Единица истории у канала — СЕССИЯ, которая растёт (правило суток), поэтому
    реплик несколько, а взаимодействие одно. Идентификатор сессии материал НЕ
    несёт: его считает продукт (``ingest.session_id`` от ключа сессии), и второе
    выражение того же идентификатора разошлось бы с первым молча.
    """

    #: Ключ клиента, чью историю составляет эта сессия.
    client_key: str

    #: Канал из реестра.
    channel: str

    #: Адрес ответа у платформы. У личной переписки он равен ключу собеседника —
    #: так это и устроено в Bot API, и синтетика повторяет форму, а не выдумывает.
    chat_key: str

    #: Ключ собеседника: значение ``public.identity`` вида ``account``.
    sender_key: str

    #: Отображаемое имя собеседника. Уезжает в заголовок сессии (P7-04).
    sender_display: str

    #: На сколько дней раньше точки отсчёта открыта сессия.
    days_before: int

    #: Реплики по порядку. Первая открывает сессию, остальные её растят.
    replies: tuple[MessengerReply, ...]


@dataclass(frozen=True, slots=True)
class CallReplyLine:
    """Одна распознанная реплика синтетического разговора — до записи в базу.

    Материал, а не строка БД, и тот же довод, что у :class:`MessengerReply`: в
    базу реплику приводит ПРОДУКТОВЫЙ писатель
    (:func:`corecrm.app.telephony.transcript.record_transcript`), который считает
    её координаты в склейке сам. ``char_from``/``char_to`` материал НЕ несёт: их
    считает продукт, и второе выражение тех же координат разошлось бы с первым
    молча — ровно там, где подсветка цитаты ищет их в склеенном теле.
    """

    #: ``client`` либо ``internal`` — сторона РАЗДЕЛЬНОЙ записи, а не догадка о
    #: голосе. Набор закрыт (:data:`~corecrm.app.telephony.CALL_SIDES`).
    side: str

    #: Секунды ОТ НАЧАЛА ЗАПИСИ. Не миллисекунды и не от начала реплики.
    ts_from: float
    ts_to: float

    #: Текст реплики целиком.
    text: str


@dataclass(frozen=True, slots=True)
class CallConversation:
    """Синтетический разговор: пара событий АТС, состояние расшифровки и реплики.

    **Единица истории — РАЗГОВОР, а не плечо** (``ingest.py``), поэтому у
    материала один ключ ``call_id`` на оба события пары.

    Идентификаторов строк материал не несёт ВОВСЕ: ``app.call``,
    ``public.interaction`` и строку ленты адресует продукт производными
    ``uuid5`` (``ingest.call_row_id``/``call_interaction_id``/``feed_event_id``),
    и второе выражение того же идентификатора разошлось бы с первым молча.
    """

    #: Ключ клиента, чью историю составляет этот разговор.
    client_key: str

    #: Значение ``CHANNEL(linkedid)`` — ключ идемпотентности ``(tenant_id, call_id)``.
    call_id: str

    #: Номер второй стороны: значение ``public.identity`` вида ``phone``.
    counterpart: str

    #: Внутренний номер, он же ``dialplan.exten`` снапшота. Правило
    #: ``call_parties`` ищет вторую сторону как «тот номер, который НЕ равен
    #: набранному», поэтому он обязан быть в материале, а не додумываться.
    extension: str

    #: ``in`` — звонили нам, ``out`` — звонили мы. Свойство КАНАЛА: у второго
    #: плеча входящего разговора оно противоположно свойству разговора, и
    #: снапшот строится под объявленное здесь значение.
    direction: str

    #: На сколько дней раньше точки отсчёта начался разговор.
    days_before: int

    #: И на сколько минут дополнительно. Разговор, чьей записи ещё ЖДУТ, обязан
    #: быть моложе четырёх часов (:data:`_CALL_WAITING_MINUTES`), а сутками это
    #: не выражается.
    minutes_before: int

    #: Сколько секунд шёл разговор. У несостоявшегося — ноль.
    duration_s: int

    #: Состоялся ли разговор. Едет в снапшот полем ``state`` (``Up`` либо ``Ring``),
    #: а не в отчёт напрямую: признак считает продукт (``call_report``).
    answered: bool

    #: Приехало ли ВТОРОЕ событие пары. ``False`` — конец разговора неизвестен,
    #: и ``duration_ms`` строки остаётся ``null``. Это вторая форма «нет
    #: длительности», и она отличается от нуля: ноль читается «0 с» и означает,
    #: что разговора не было, ``null`` — что сегмента длительности в ленте нет
    #: вовсе.
    finished: bool

    #: Целевое состояние расшифровки. Ставится ПИСАТЕЛЕМ ПРОДУКТА, а не
    #: ``update``'ом сида — таблица соответствий в докстроке
    #: :func:`corecrm.seed.loader.write_calls`.
    transcript_state: str

    #: Реплики обеих сторон по возрастанию ``ts_from``. Пусты у состояний, в
    #: которых текста ещё (или уже) нет.
    replies: tuple[CallReplyLine, ...]

    #: Имя файла записи. Едет колонкой ``recording_path`` как метаданное показа;
    #: адрес БАЙТОВ считается из ``recording_sha256`` портом хранилища.
    recording_name: str

    #: Адрес байтов. **Самих байтов сид не кладёт** — путь байтов с машины АТС
    #: отложен (``D-09-17``/``D-09-18``), — и это ОБЪЯВЛЕННАЯ заглушка: разбор
    #: целиком в докстроке :func:`corecrm.seed.loader.write_calls`.
    recording_sha256: str


@dataclass(frozen=True, slots=True)
class NoiseMark:
    """След вида шума: что именно и где именно разложено.

    Существует ради теста бюджета шума. Без него тест был бы вынужден искать
    шум по подстрокам текста — то есть краснеть от любой правки формулировки.
    """

    kind: str
    client_key: str
    detail: str


@dataclass(frozen=True, slots=True)
class Dataset:
    """Всё, что порождает генератор. Ни одной строки в базу ещё не записано."""

    profile: Profile
    master_seed: int
    reference_now: datetime
    tenant: TenantRow
    roles: tuple[RoleRow, ...]
    role_capabilities: tuple[RoleCapabilityRow, ...]
    agent_policies: tuple[AgentPolicyRow, ...]
    users: tuple[UserRow, ...]
    mailboxes: tuple[MailboxRow, ...]
    noise_rules: tuple[NoiseRuleRow, ...]
    messenger_channels: tuple[MessengerChannelRow, ...]
    telephony_configs: tuple[TelephonyConfigRow, ...]
    clients: tuple[ClientRow, ...]
    contacts: tuple[ContactRow, ...]
    identities: tuple[IdentityRow, ...]
    interactions: tuple[InteractionRow, ...]
    notes: tuple[NoteRow, ...]
    history_events: tuple[HistoryEventRow, ...]
    spans: tuple[SpanRow, ...]
    anchors: tuple[Anchor, ...]
    noise_marks: tuple[NoiseMark, ...]


# ---------------------------------------------------------------------------
# Вспомогательное
# ---------------------------------------------------------------------------


def client_keys(profile: Profile) -> tuple[str, ...]:
    """Натуральные ключи клиентов профиля.

    Метка, а не счётчик: ``client-0007`` остаётся тем же клиентом, сколько бы
    сущностей ни добавилось до него и в каком бы порядке ни шла генерация.
    """
    return tuple(f"client-{index:04d}" for index in range(profile.clients))


def _client_slug(client_key: str) -> str:
    """Домен третьего уровня для почты контактных лиц клиента."""
    return "c" + client_key.rsplit("-", maxsplit=1)[-1]


def _messenger_host_skip(profile: Profile) -> int:
    """Сколько ключей в начале канонического списка носителям мессенджера НЕ отдаётся.

    Носители берутся ПОСЛЕ блока якорей и блока дублей, и это не стиль. Корпус
    якорных клиентов — измерительная линейка полосы ``eval``: пороги приёмки
    фазы 2 считаются по нему, и добавленная в него переписка сдвинула бы её
    числа. Пересечение не упало бы — оно тихо сместило бы recall, то есть
    испортило бы прибор, которым проверяют центральную ценность продукта.

    Блок дублей исключён тем же доводом на уровень ниже: бюджет шума
    (``test_noise_budget.py``) считает виды шума на клиенте, а сессия — не шум.
    """
    return max(profile.anchor_clients, profile.duplicate_identity_clients)


def messenger_hosts(profile: Profile) -> tuple[str, ...]:
    """Ключи клиентов, у которых есть идентичность мессенджера и сессии.

    **Публичная функция, а не выражение внутри** :func:`build` — по той же
    причине, по которой публична :func:`long_name_host`: инвариант «носители не
    пересекаются ни с якорями, ни с дублями» проверяется узлом, и узел,
    вычисляющий состав ВТОРЫМ выражением, стерёг бы тождество своей копии с самой
    собой (WR-06).
    """
    _validate_profile(profile)
    skip = _messenger_host_skip(profile)
    return client_keys(profile)[skip : skip + profile.messenger_clients]


def call_hosts(profile: Profile) -> tuple[str, ...]:
    """Ключи клиентов, у которых есть телефонная идентичность и синтетические звонки.

    **Публичная функция, а не выражение внутри** :func:`build` — по той же
    причине, по которой публична :func:`messenger_hosts`: инвариант «носители не
    пересекаются ни с якорями, ни с дублями» проверяется узлом, и узел,
    вычисляющий состав ВТОРЫМ выражением, стерёг бы тождество своей копии с
    самой собой (WR-06).

    Смещение — то же самое (:func:`_messenger_host_skip`) и по тому же доводу:
    корпус якорных клиентов есть измерительная линейка полосы ``eval``, и
    добавленный в него разговор сдвинул бы её числа МОЛЧА. Пересечение с
    носителями мессенджера при этом законно и намеренно: клиент, у которого есть
    и переписка, и звонки, — рядовой случай, а блок «Каналы» карточки различает
    каналы по идентичностям, а не по их взаимному расположению.
    """
    _validate_profile(profile)
    skip = _messenger_host_skip(profile)
    return client_keys(profile)[skip : skip + profile.call_clients]


def phone_number(client_key: str, *, master: int) -> str:
    """Телефон контактного лица клиента ``client_key`` — вид идентичности ``phone``.

    **Форма — международная, ``+7`` и десять цифр**, и это не косметика: § Density
    Acceptance фазы 9 меряет ленту на «номере телефона в международном формате»,
    а ``ingest._IDENTITY_SQL`` сравнивает номер ТОЧНОЙ строкой (нормализации
    номеров в продукте нет вовсе, ``D-09-12``). Синтетика, записанная иначе, чем
    её ищет цепочка, проверяла бы форму, которой не бывает.

    Считается ``uuid5``-материалом сида, а не Faker'ом, — тот же довод, что у
    :func:`account_key`: обращение к Faker здесь сдвинуло бы поток клиента, и
    правка, добавляющая идентичность, изменила бы ИНН и адрес.
    """
    digits = id_for("call_identity", client_key, master=master).int % 10**9
    return f"+79{digits:09d}"


def account_key(client_key: str, *, master: int) -> str:
    """Ключ отправителя у платформы для клиента ``client_key``.

    **Форма — целое десятичное число, как у Bot API**, а не префиксованная метка
    вроде ``tg-0007``: ``from.id`` у Telegram целое, и синтетика, непохожая на
    живой канал ровно в том поле, по которому цепочка ищет лицо
    (``ingest._IDENTITY_SQL``), проверяла бы форму, которой не бывает.

    Считается ``uuid5``-материалом сида, а не Faker'ом: обращение к Faker здесь
    сдвинуло бы поток клиента, и дельта дайджеста перестала бы быть аддитивной —
    то есть правка, добавляющая идентичность, изменила бы ИНН и адрес.
    """
    digits = id_for("messenger_account", client_key, master=master).int % 10**9
    return str(100_000_000 + digits % 900_000_000)


def _validate_profile(profile: Profile) -> None:
    """Отказать вырожденному профилю на границе — внятно и до первой строки.

    **Единственная функция-валидатор профиля в проекте.** Классы вырождения
    ниже раньше проявлялись как ``IndexError``, ``ValueError: max() arg is an
    empty sequence`` и ``ZeroDivisionError`` из глубины сборки набора: трассировка
    указывала на выражение, а не на профиль, и читатель узнавал, ЧТО сломалось,
    но не ЧЕМ это чинить (WR-13 код-ревью фазы 1). Отказ на входе стоит
    несколько сравнений и называет и профиль, и числа.

    Вызывается из :func:`build` и из :func:`long_name_host` — из обоих мест, где
    профиль впервые используется как источник значений.
    """
    if profile.clients < 2:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.clients} клиентов — нужно минимум два: "
            "носитель эталонного юрлица обязан быть отличим от остальных строк списка"
        )
    if profile.managers < 1:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.managers} менеджеров — "
            "распределять ответственность за карточки не между кем"
        )
    if profile.contacts_min < 1:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.clients} клиентов при "
            f"{profile.contacts_min} контактах — сгенерировать нечего: "
            "письмо не к кому привязать"
        )
    if profile.contacts_max < profile.contacts_min:
        raise ValueError(
            f"профиль {profile.name!r}: контактных лиц от {profile.contacts_min} "
            f"до {profile.contacts_max} — верхняя граница ниже нижней"
        )
    records = (
        profile.letters
        + profile.documents
        + profile.junk_letters
        + profile.notes
        + profile.derived_notes
    )
    if records < 1:
        raise ValueError(
            f"профиль {profile.name!r}: записей истории на клиента ноль "
            f"(писем {profile.letters}, документов {profile.documents}, "
            f"мусора {profile.junk_letters}, заметок {profile.notes} "
            f"и {profile.derived_notes}) — last_activity_at не из чего вывести"
        )
    if profile.anchor_clients > profile.clients:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.anchor_clients} якорных клиентов при "
            f"{profile.clients} клиентах — часть якорей объявлена на несуществующих, "
            "и доля неотвечаемых в манифесте перестала бы сходиться"
        )
    if profile.duplicate_identity_clients > profile.clients:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.duplicate_identity_clients} клиентов с "
            f"дублями личностей при {profile.clients} клиентах — "
            "часть дублей объявлена на несуществующих"
        )
    if profile.messenger_sessions < 2:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.messenger_sessions} сессий мессенджера на "
            "клиента — запрос «последняя переписка канала» на одной сессии зелен у любой "
            "реализации, включая ту, которая берёт первую попавшуюся"
        )
    if profile.messenger_sessions > len(_MESSENGER_SESSION_DAYS_BEFORE):
        raise ValueError(
            f"профиль {profile.name!r}: {profile.messenger_sessions} сессий мессенджера, а "
            f"объявленных моментов открытия {len(_MESSENGER_SESSION_DAYS_BEFORE)} — "
            "остальным пришлось бы выдумать момент, и две сессии внутри суток склеились бы"
        )
    hosts = _messenger_host_skip(profile) + profile.messenger_clients
    if hosts > profile.clients:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.messenger_clients} носителей мессенджера "
            f"после {_messenger_host_skip(profile)} занятых при {profile.clients} клиентах — "
            "часть носителей объявлена на несуществующих"
        )
    call_carriers = _messenger_host_skip(profile) + profile.call_clients
    if call_carriers > profile.clients:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.call_clients} носителей телефонии "
            f"после {_messenger_host_skip(profile)} занятых при {profile.clients} клиентах — "
            "часть носителей объявлена на несуществующих"
        )
    conversations = profile.call_clients * profile.calls_per_client
    if conversations < len(_CALL_TRANSCRIPT_STATES):
        raise ValueError(
            f"профиль {profile.name!r}: {profile.call_clients} носителей телефонии по "
            f"{profile.calls_per_client} разговоров дают {conversations} — этого мало: "
            f"минимум здесь {len(_CALL_TRANSCRIPT_STATES)}, по длине ЦИКЛА состояний, "
            f"а не {len(TRANSCRIPT_STATES)} по числу самих состояний расшифровки "
            f"(цикл длиннее: часть состояний он проходит не по одному разу). "
            "§ Density Acceptance фазы 9, пункт 4, снимает все семь в браузере, и "
            "контур с тремя сделал бы приёмку зелёной на данных, на которых она "
            "ничего не мерит"
        )
    if profile.deal_clients > profile.clients:
        raise ValueError(
            f"профиль {profile.name!r}: {profile.deal_clients} носителей сделок при "
            f"{profile.clients} клиентах — часть сделок объявлена на несуществующих"
        )
    deals = profile.deal_clients * profile.deals_per_client
    if deals < len(_deal_target_stages()):
        raise ValueError(
            f"профиль {profile.name!r}: {profile.deal_clients} носителей сделок по "
            f"{profile.deals_per_client} дают {deals} — этого мало: минимум здесь "
            f"{len(_deal_target_stages())}, по числу НЕПУСТЫХ стадий воронки. На меньшем "
            "наборе часть стадий осталась бы пустой СЛУЧАЙНО, и утверждение «ровно одна "
            "стадия пуста» стало бы зелёным на данных, где пустых несколько"
        )


def long_name_host(profile: Profile) -> str:
    """Ключ носителя эталонного юрлица (:data:`noise.PINNED_LONG_COMPANY`).

    **Публичная функция, а не выражение внутри** :func:`build`. Инвариант «носитель
    не пересекается ни с якорями, ни с дублями, ни с источниками ядра для
    близнецов» проверяется тестом, и до правки WR-06 тест вычислял носителя
    ВТОРЫМ выражением — то есть стерёг тождество копии формулы с самой собой:
    смена ``canonical[-2]`` на ``canonical[-3]`` оставляла его зелёным.

    Предпоследний ключ выбран потому, что он свободен во всех трёх профилях и не
    пересекается ни с одной из трёх занятых групп:

      * ``anchor_hosts``    = ``canonical[:anchor_clients]``              — начало;
      * ``duplicate_hosts`` = ``canonical[:duplicate_identity_clients]``  — начало;
      * источники ядра для близнецов = ``{twin_key(k) для k из duplicate_hosts}``,
        то есть ``canonical[-1]`` и несколько первых ключей.

    Пересечение не упало бы, а тихо испортило бы данные: пара «похожие названия»
    из ``test_noise_budget.py`` перестала бы быть похожей (хвост заменился бы
    эталонным), либо якорный клиент сменил бы название посреди эталонного набора
    фазы 2. Поэтому инвариант и утверждается тестом, а не этой докстрокой.
    """
    _validate_profile(profile)
    return client_keys(profile)[-2]


def _first_sentence(text: str, *, limit: int = 200) -> str:
    """Первое предложение абзаца. Всегда подстрока — это часть контракта манифеста.

    Граница ищется по знакам конца предложения, но не раньше двадцатого символа:
    сокращение вроде «т. е.» иначе оборвало бы цитату на двух буквах, и она
    перестала бы что-либо доказывать.
    """
    for index, char in enumerate(text):
        if index >= 20 and char in ".!?":
            return text[: index + 1]
    return text[:limit] if len(text) > limit else text


def _paragraph_spans(
    *,
    tenant_id: UUID,
    source_kind: str,
    source_id: UUID,
    paragraphs: Sequence[str],
    subject_id: UUID | None,
    record_class: str,
    first_page: int | None,
    created_at: datetime,
) -> tuple[str, list[SpanRow]]:
    """Тело записи и её фрагменты. ``id`` фрагмента — только через ``span_id``."""
    body_parts: list[str] = []
    spans: list[SpanRow] = []
    offset = 0
    for ord_, paragraph in enumerate(paragraphs):
        if ord_:
            offset += 2  # разделитель абзацев «\n\n»
        spans.append(
            SpanRow(
                id=span_id(source_id, ord_, CHUNKER_VERSION),
                tenant_id=tenant_id,
                source_kind=source_kind,
                source_id=source_id,
                ord=ord_,
                chunker_version=CHUNKER_VERSION,
                subject_id=subject_id,
                record_class=record_class,
                char_from=offset,
                char_to=offset + len(paragraph),
                page=None if first_page is None else first_page + ord_,
                quote=_first_sentence(paragraph),
                text=paragraph,
                created_at=created_at,
            )
        )
        body_parts.append(paragraph)
        offset += len(paragraph)
    return "\n\n".join(body_parts), spans


# ---------------------------------------------------------------------------
# Онбординг контура: тенант, роли, люди
# ---------------------------------------------------------------------------


def _password_for(login: str, *, master: int) -> str:
    """Пароль синтетической учётки. Детерминирован, печатается загрузчиком вслух.

    Это не «секрет по умолчанию в поставке»: учётки заводит только команда сида,
    она предназначена для локального контура на синтетических данных, и её
    вывод прямо об этом говорит. Молчаливый общий пароль был бы дефектом,
    напечатанный синтетический — инструментом.
    """
    material = f"seed-password|{master}|{login}".encode()
    return f"seed-{login}-{hashlib.sha256(material).hexdigest()[:12]}"


def _people(
    *,
    tenant_id: UUID,
    profile: Profile,
    master: int,
    created_at: datetime,
    role_ids: dict[str, UUID],
    email_domain: str,
) -> tuple[UserRow, ...]:
    """Админ, руководитель, менеджеры и служебная учётка агента.

    Дерево подчинения строится настоящее: менеджеры подчиняются руководителю,
    руководитель — админу. Модель видимости D-17 читает именно его, и сид без
    дерева не дал бы проверить ACCESS-02 руками.
    """
    fake = faker_for("user", "roster", master=master)
    people: list[UserRow] = []

    admin_id = id_for("user", "admin", master=master)
    head_id = id_for("user", "head", master=master)

    people.append(
        UserRow(
            id=admin_id,
            tenant_id=tenant_id,
            email=f"admin@{email_domain}",
            display_name=fake.name(),
            manager_id=None,
            is_active=True,
            role_id=role_ids["admin"],
            created_at=created_at,
            password=_password_for("admin", master=master),
        )
    )
    people.append(
        UserRow(
            id=head_id,
            tenant_id=tenant_id,
            email=f"head@{email_domain}",
            display_name=fake.name(),
            manager_id=admin_id,
            is_active=True,
            role_id=role_ids["head"],
            created_at=created_at,
            password=_password_for("head", master=master),
        )
    )
    for index in range(profile.managers):
        login = f"manager-{index + 1}"
        people.append(
            UserRow(
                id=id_for("user", login, master=master),
                tenant_id=tenant_id,
                email=f"{login}@{email_domain}",
                display_name=fake.name(),
                manager_id=head_id,
                is_active=True,
                role_id=role_ids["manager"],
                created_at=created_at,
                password=_password_for(login, master=master),
            )
        )
    # Служебная учётка агента: у заметок класса `derived` обязан быть автор
    # (`note.author_user_id NOT NULL`), и приписывать вывод модели человеку
    # значило бы отменить смысл класса записи. Пароля у учётки НЕТ — войти ею
    # нельзя: вход подставляет DUMMY_HASH и проверка не сходится ни с чем.
    #
    # Роль — СВОЯ (`agent`), а не роль менеджера. До ревизии 0014 здесь стояло
    # `role_ids["manager"]`, и это был не обходной путь, а прямое опровержение
    # ACCESS-04: агент нёс права менеджера буквально, включая `client:update`
    # и `email:send`. Роль заводится ревизией и приезжает сюда сама — `role_ids`
    # строится по всем кодам `Role`.
    people.append(
        UserRow(
            id=id_for("user", "agent", master=master),
            tenant_id=tenant_id,
            email=f"agent@{email_domain}",
            display_name="Автономный агент",
            manager_id=None,
            is_active=False,
            role_id=role_ids["agent"],
            created_at=created_at,
            password=None,
        )
    )
    return tuple(people)


# ---------------------------------------------------------------------------
# Клиент со всей его историей
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ClientBundle:
    client: ClientRow
    contacts: tuple[ContactRow, ...]
    identities: tuple[IdentityRow, ...]
    interactions: tuple[InteractionRow, ...]
    notes: tuple[NoteRow, ...]
    history_events: tuple[HistoryEventRow, ...]
    spans: tuple[SpanRow, ...]
    anchors: tuple[Anchor, ...]
    marks: tuple[NoiseMark, ...]


def _client_bundle(
    client_key: str,
    *,
    tenant_id: UUID,
    profile: Profile,
    master: int,
    reference_now: datetime,
    keys: tuple[str, ...],
    managers: tuple[UserRow, ...],
    agent: UserRow,
    anchor_index: int | None,
    duplicates_enabled: bool,
    force_shared_mailbox: bool,
    force_long_legal_name: bool,
    email_domain: str,
    messenger_host: bool,
    call_host: bool,
) -> _ClientBundle:
    """Всё, что относится к одному клиенту. Зависит только от его ключа."""
    fake = faker_for("client", client_key, master=master)
    client_id = id_for("client", client_key, master=master)
    slug = _client_slug(client_key)

    contacts_count = fake.random_int(profile.contacts_min, profile.contacts_max)
    quirk = noise.identity_quirk(
        fake,
        contacts=contacts_count,
        enabled=duplicates_enabled,
        force_shared_mailbox=force_shared_mailbox,
    )

    # Название: ядро из закрытого списка, чтобы «похожие названия» отличались от
    # «разных названий» механически, а не на глаз.
    core_key = noise.twin_key(client_key, keys) if quirk.similar_name_twin else client_key
    core_fake = faker_for("client.core", core_key, master=master)
    head, tail = noise.company_core(core_fake)
    if quirk.similar_name_twin:
        tail = f"{tail} Плюс"
    # Форма берётся ДО ветвления и в ОБЕИХ ветках, хотя носителю эталонного
    # названия она не пригодится. Пропуск вызова сдвинул бы поток `fake` и
    # изменил бы ВСЕ последующие поля этого клиента — ИНН, КПП, ОГРН, адрес, —
    # тогда как задача плана изменить ровно два: `legal_name` и `short_name`.
    # По той же причине выше сохранены оба вызова `company_core`/`twin_key`.
    form = noise.legal_form(fake)
    if force_long_legal_name:
        # Носитель эталонного юрлица. Суффикс « Плюс» здесь не добавляется:
        # браузерная спека сверяет заголовок карточки со строкой посимвольно.
        form, head, tail = noise.PINNED_LONG_COMPANY
    legal_name = f"{form} «{head} {tail}»"

    created_at = reference_now - timedelta(days=fake.random_int(1085, 1095))

    contacts: list[ContactRow] = []
    identities: list[IdentityRow] = []
    for slot in range(contacts_count):
        contact_key = f"{client_key}/contact-{slot}"
        contact_fake = faker_for("contact", contact_key, master=master)
        contact_id = id_for("contact", contact_key, master=master)
        contacts.append(
            ContactRow(
                id=contact_id,
                tenant_id=tenant_id,
                client_id=client_id,
                full_name=contact_fake.name(),
                role_title=noise.contact_role(contact_fake, slot),
                created_at=created_at,
            )
        )
        slot_slug = _CONTACT_SLUGS[slot % len(_CONTACT_SLUGS)]
        primary = f"{slot_slug}@{slug}.{email_domain}"
        identities.append(
            IdentityRow(
                id=id_for("identity", f"{contact_key}/primary", master=master),
                tenant_id=tenant_id,
                contact_id=contact_id,
                kind="email",
                value=primary,
                created_at=created_at,
            )
        )
        if quirk.second_email_for == slot:
            identities.append(
                IdentityRow(
                    id=id_for("identity", f"{contact_key}/personal", master=master),
                    tenant_id=tenant_id,
                    contact_id=contact_id,
                    kind="email",
                    value=f"{slot_slug}.{slug}@mail.{email_domain}",
                    created_at=created_at,
                )
            )
    if quirk.shared_mailbox_for is not None:
        # Общий ящик — ОДНА строка identity, а не две: уникальность
        # (tenant, kind, value) держит правило «один идентификатор принадлежит
        # одному лицу», и именно поэтому слияние личностей в фазе 10 обязано
        # быть явной операцией. Двусмысленность живёт в тексте писем — там же,
        # где её и придётся разбирать identity resolution.
        identities.append(
            IdentityRow(
                id=id_for("identity", f"{client_key}/shared", master=master),
                tenant_id=tenant_id,
                contact_id=contacts[quirk.shared_mailbox_for[0]].id,
                kind="email",
                value=f"office@{slug}.{email_domain}",
                created_at=created_at,
            )
        )
    if messenger_host:
        # Идентичность канала — ``kind='account'`` (``0003`` её уже допускает,
        # миграции не нужно), значение — КЛЮЧ отправителя у платформы.
        #
        # Она кладётся ГЕНЕРАТОРОМ, а не цепочкой приёма, и это не срезание угла:
        # без строки ``public.identity`` цепочка относит реплику в ``triage`` —
        # истории клиента не появляется, фрагментов не будет, и блок «Каналы» на
        # карточке не отрисуется вовсе (P7-20 требует идентичности). Привязка
        # ключа к лицу есть решение ЧЕЛОВЕКА («over-merge дороже under-merge»,
        # решение фазы 3), и синтетический контур обязан нести это решение
        # заранее — ровно так же, как несёт адрес почты контактного лица.
        #
        # Лицо — нулевой слот: у сессии собеседник один, и распределять его по
        # слотам значило бы завести число, которое ничего не значит.
        identities.append(
            IdentityRow(
                id=id_for("identity", f"{client_key}/account", master=master),
                tenant_id=tenant_id,
                contact_id=contacts[0].id,
                kind="account",
                value=account_key(client_key, master=master),
                created_at=created_at,
            )
        )
    if call_host:
        # Телефонная идентичность — ``kind='phone'`` (``0003`` её уже допускает,
        # миграции не нужно), значение — номер второй стороны разговора.
        #
        # Кладётся ГЕНЕРАТОРОМ, а не цепочкой приёма, и по тому же доводу, что
        # идентичность канала строкой выше: без строки ``public.identity``
        # ``ingest._IDENTITY_SQL`` лица не находит, звонок остаётся без
        # ``interaction_id`` — истории клиента не появляется, фрагментов не
        # будет, и ни один из пяти пунктов § Density Acceptance мерить нечего.
        # Привязка номера к лицу есть решение ЧЕЛОВЕКА, и синтетический контур
        # обязан нести его заранее — ровно так же, как несёт адрес почты.
        #
        # Лицо — нулевой слот: у разговора собеседник один, и распределять его
        # по слотам значило бы завести число, которое ничего не значит.
        identities.append(
            IdentityRow(
                id=id_for("identity", f"{client_key}/phone", master=master),
                tenant_id=tenant_id,
                contact_id=contacts[0].id,
                kind="phone",
                value=phone_number(client_key, master=master),
                created_at=created_at,
            )
        )

    messages: list[noise.Message] = []
    messages.extend(
        noise.plain_letters(
            faker_for("letters", client_key, master=master),
            client_key=client_key,
            count=profile.letters,
            contacts=contacts_count,
        )
    )
    messages.extend(
        noise.documents(
            faker_for("documents", client_key, master=master),
            client_key=client_key,
            count=profile.documents,
            contacts=contacts_count,
        )
    )
    messages.extend(
        noise.mailbox_junk(
            faker_for("junk", client_key, master=master),
            client_key=client_key,
            count=profile.junk_letters,
            contacts=contacts_count,
            reference_now=reference_now,
        )
    )
    duplicate_letters = noise.duplicate_identity_letters(
        faker_for("duplicates", client_key, master=master), client_key=client_key, quirk=quirk
    )
    messages.extend(duplicate_letters)

    if force_long_legal_name:
        # Носитель эталонного юрлица обязан стоять ПЕРВЫМ в списке клиентов,
        # иначе он тонет в виртуализованном списке и в DOM его нет без прокрутки
        # — ровно тот отказ, который верификатор наблюдал на профиле `large`
        # (2 совпадения из 200, оба вне DOM). Список сортируется
        # `last_activity_at desc nulls last, id desc` (`app/queries/clients.py`).
        #
        # Требование удовлетворяется НАСТОЯЩЕЙ поздней записью, а не подстановкой
        # значения в поле. Прежняя реализация присваивала носителю в поле
        # последней активности саму точку отсчёта, в обход собственной ленты
        # клиента, из-за чего ровно один клиент эталонного набора утверждал
        # последнюю активность,
        # которой не соответствовала ни одна строка его истории (WR-06/WR-12
        # код-ревью фазы 1). Фаза 2 меряет retrieval на этом наборе: клиент,
        # чья карточка противоречит собственной ленте, — это не мелочь учёта, а
        # подделанное свидетельство в наборе, которым доказывают Core Value.
        #
        # Письмо строится тем же производителем текста, что и обычная переписка,
        # и отличается ровно двумя полями: натуральным ключом (иначе он совпал бы
        # с `letter-000` и обе записи склеились бы по `external_id`) и смещением
        # от точки отсчёта. Поток Faker берётся СВОЙ (`letters.latest`), поэтому
        # ни одно значение остальных писем не сдвигается.
        (latest_touch,) = noise.plain_letters(
            faker_for("letters.latest", client_key, master=master),
            client_key=client_key,
            count=1,
            contacts=contacts_count,
        )
        messages.append(
            replace(latest_touch, key="latest-touch", days_before=_LATEST_TOUCH_DAYS_BEFORE)
        )

    drafts: tuple[noise.AnchorDraft, ...] = ()
    if anchor_index is not None:
        anchor_letters, drafts = noise.anchor_messages(
            faker_for("anchors", client_key, master=master),
            client_key=client_key,
            anchor_index=anchor_index,
            contacts=contacts_count,
            reference_now=reference_now,
        )
        messages.extend(anchor_letters)

    interactions: list[InteractionRow] = []
    spans: list[SpanRow] = []
    events: list[HistoryEventRow] = []
    marks: list[NoiseMark] = []
    by_key: dict[str, tuple[InteractionRow, list[SpanRow]]] = {}

    for message in messages:
        message_key = f"{client_key}/{message.key}"
        source_id = id_for("interaction", message_key, master=master)
        contact = contacts[min(message.contact_slot, contacts_count - 1)]
        occurred_at = reference_now - timedelta(days=message.days_before)
        body, message_spans = _paragraph_spans(
            tenant_id=tenant_id,
            source_kind=message.channel,
            source_id=source_id,
            paragraphs=message.paragraphs,
            subject_id=client_id,
            record_class="observed",
            first_page=message.first_page,
            created_at=occurred_at,
        )
        interaction = InteractionRow(
            id=source_id,
            tenant_id=tenant_id,
            client_id=client_id,
            contact_id=contact.id,
            channel=message.channel,
            direction=message.direction,
            occurred_at=occurred_at,
            subject=message.subject,
            body=body,
            record_class="observed",
            external_id=f"seed:{message_key}",
            created_at=occurred_at,
        )
        interactions.append(interaction)
        spans.extend(message_spans)
        by_key[message.key] = (interaction, message_spans)
        events.append(
            HistoryEventRow(
                id=id_for("history", f"{message_key}/interaction", master=master),
                tenant_id=tenant_id,
                client_id=client_id,
                occurred_at=occurred_at,
                source_kind="interaction",
                source_id=source_id,
                actor_kind="system",
                actor_id=None,
                record_class="observed",
                title=message.subject,
                body=_first_sentence(message.paragraphs[0]),
                payload={
                    "channel": message.channel,
                    "direction": message.direction,
                    "noise": message.noise,
                },
                created_at=occurred_at,
            )
        )
        if message.noise:
            marks.append(NoiseMark(message.noise, client_key, f"{message.channel}:{message.key}"))

    if quirk.similar_name_twin:
        marks.append(NoiseMark("duplicate_identities", client_key, "similar_company_name"))
    if quirk.shared_mailbox_for is not None:
        marks.append(NoiseMark("duplicate_identities", client_key, "shared_mailbox"))

    notes, note_events, note_spans = _notes(
        client_key=client_key,
        tenant_id=tenant_id,
        client_id=client_id,
        profile=profile,
        master=master,
        reference_now=reference_now,
        author=managers[hash_slot(client_key, len(managers))],
        agent=agent,
    )
    spans.extend(note_spans)
    events.extend(note_events)

    # Последняя активность выводится из ленты, и ветки «а у этого клиента
    # иначе» здесь нет ни одной: поле, не соответствующее ни одной строке
    # истории, делает карточку опровержением собственной ленты.
    last_activity_at = max(
        [item.occurred_at for item in interactions] + [item.occurred_at for item in notes]
    )
    responsible = managers[hash_slot(client_key, len(managers))]
    client = ClientRow(
        id=client_id,
        tenant_id=tenant_id,
        legal_name=legal_name,
        short_name=tail,
        inn=fake.businesses_inn(),
        kpp=fake.kpp(),
        ogrn=fake.businesses_ogrn(),
        legal_address=fake.address().replace("\n", ", "),
        responsible_user_id=responsible.id,
        last_activity_at=last_activity_at,
        created_at=created_at,
        updated_at=last_activity_at,
        natural_key=client_key,
    )

    anchors = tuple(_resolve(draft, by_key) for draft in drafts)
    return _ClientBundle(
        client=client,
        contacts=tuple(contacts),
        identities=tuple(identities),
        interactions=tuple(interactions),
        notes=notes,
        history_events=tuple(events),
        spans=tuple(spans),
        anchors=anchors,
        marks=tuple(marks),
    )


def hash_slot(key: str, size: int) -> int:
    """Устойчивый выбор слота по ключу.

    ``hash()`` не годится: он солится на каждый процесс, и «тот же сид» давал бы
    разного ответственного при каждом запуске.
    """
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % size


def _notes(
    *,
    client_key: str,
    tenant_id: UUID,
    client_id: UUID,
    profile: Profile,
    master: int,
    reference_now: datetime,
    author: UserRow,
    agent: UserRow,
) -> tuple[tuple[NoteRow, ...], list[HistoryEventRow], list[SpanRow]]:
    """Заметки обоих классов записи (CLIENT-04).

    ``observed`` — заметка человека, автор человек. ``derived`` — имитация
    будущего вывода агента, автор служебная учётка агента. Приписывать вывод
    модели человеку значило бы отменить смысл класса записи: bootstrap poisoning
    начинается ровно с того, что производное прочитали как наблюдённое.
    """
    fake = faker_for("notes", client_key, master=master)
    notes: list[NoteRow] = []
    events: list[HistoryEventRow] = []
    spans: list[SpanRow] = []

    plan = [("observed", author, index) for index in range(profile.notes)]
    plan += [("derived", agent, index) for index in range(profile.derived_notes)]

    for record_class, who, index in plan:
        note_key = f"{client_key}/note-{record_class}-{index:03d}"
        note_id = id_for("note", note_key, master=master)
        occurred_at = reference_now - timedelta(days=fake.random_int(20, 1040))
        paragraphs: tuple[str, ...]
        if record_class == "observed":
            paragraphs = (
                f"Созвон по теме «{noise.topic(fake)}». "
                "Договорились вернуться к вопросу после демонстрации.",
                "Отдельно проговорили, кто со стороны заказчика подписывает акт.",
            )
            title = "Заметка по клиенту"
        else:
            paragraphs = (
                "Похоже, срок приёмки сдвигается: в переписке есть перенос демонстрации "
                "и нет подтверждения новой даты. Это вывод, а не факт из письма.",
            )
            title = "Наблюдение по переписке"
        body, note_spans = _paragraph_spans(
            tenant_id=tenant_id,
            source_kind="note",
            source_id=note_id,
            paragraphs=paragraphs,
            subject_id=client_id,
            record_class=record_class,
            first_page=None,
            created_at=occurred_at,
        )
        notes.append(
            NoteRow(
                id=note_id,
                tenant_id=tenant_id,
                client_id=client_id,
                author_user_id=who.id,
                body=body,
                record_class=record_class,
                occurred_at=occurred_at,
                created_at=occurred_at,
            )
        )
        spans.extend(note_spans)
        events.append(
            HistoryEventRow(
                id=id_for("history", f"{note_key}/note", master=master),
                tenant_id=tenant_id,
                client_id=client_id,
                occurred_at=occurred_at,
                source_kind="note",
                source_id=note_id,
                actor_kind="human" if record_class == "observed" else "agent",
                actor_id=who.id,
                record_class=record_class,
                title=title,
                body=_first_sentence(paragraphs[0]),
                payload={"source": "seed"},
                created_at=occurred_at,
            )
        )
    return tuple(notes), events, spans


def _resolve(
    draft: noise.AnchorDraft, by_key: Mapping[str, tuple[InteractionRow, list[SpanRow]]]
) -> Anchor:
    """Разрешить ссылки якоря в идентификаторы фрагментов и точные цитаты."""

    def to_source(ref: noise.SourceRef) -> ExpectedSource:
        interaction, spans = by_key[ref.message_key]
        span = spans[ref.ord]
        return ExpectedSource(
            source_kind=interaction.channel,
            source_id=str(interaction.id),
            ord=span.ord,
            span_id=str(span.id),
            quote=span.quote,
            why=ref.why,
        )

    return Anchor(
        id=draft.id,
        kind=draft.kind,
        question_ru=draft.question_ru,
        answer_text=draft.answer_text,
        answer_normalized=dict(draft.answer_normalized),
        expected_sources=tuple(to_source(ref) for ref in draft.sources),
        distractors=tuple(to_source(ref) for ref in draft.distractors),
        paraphrases=tuple(to_source(ref) for ref in draft.paraphrases),
        tags=draft.tags,
        unanswerable=draft.unanswerable,
    )


# ---------------------------------------------------------------------------
# Сборка набора
# ---------------------------------------------------------------------------


def build(
    *,
    profile: Profile,
    master_seed: int = DEFAULT_MASTER_SEED,
    reference_now: datetime = DEFAULT_REFERENCE_NOW,
    keys: Sequence[str] | None = None,
    tenant_slug: str = SEED_TENANT_SLUG,
    email_domain: str = EMAIL_DOMAIN,
) -> Dataset:
    """Построить набор.

    ``reference_now`` — **обязательный по смыслу** параметр: у него есть
    умолчание-константа, но не системные часы. ``keys`` принимается аргументом
    ради property-теста на перестановку: если генерация когда-нибудь вернётся к
    глобальному ``Faker.seed``, перемешанный список ключей даст другой дайджест,
    и тест это увидит.

    ``tenant_slug`` и ``email_domain`` — **идентичность тенанта параметром, а не
    константой модуля**, и умолчания сохраняют прежнее поведение БАЙТ В БАЙТ:
    дайджесты ``small`` и ``large`` от появления этих параметров не сдвигаются.
    Второй тенант в той же базе строится вызовом с другими значениями (см.
    :func:`neighbour_dataset`), а не вторым генератором.

    Домен у двух тенантов различается намеренно, и довод с плана ``11-23``
    другой. С решения ``D-11-12`` («пароль выбирает учётку», план ``11-21``:
    ``SessionStore.find_logins`` и сверка ``api.auth.confirmed_accounts``) общая
    почта у двух контуров законна. Сид держит адреса разными потому, что адрес
    обязан называть ОДИН контур человеку, проверяющему изоляцию, а печать пар
    «почта пароль» — не зависеть от того, какой пароль он наберёт.
    """
    if reference_now.tzinfo is None:
        raise ValueError("reference_now обязан быть с часовым поясом: даты сида абсолютны")
    _validate_profile(profile)

    ordered = tuple(keys) if keys is not None else client_keys(profile)
    canonical = client_keys(profile)
    if sorted(ordered) != sorted(canonical):
        raise ValueError("набор ключей клиентов не соответствует профилю")

    tenant_id = id_for("tenant", tenant_slug, master=master_seed)
    onboarded_at = reference_now - timedelta(days=1100)
    tenant = TenantRow(
        id=tenant_id,
        slug=tenant_slug,
        # Имя тоже зависит от slug, и это требование к ИНТЕРФЕЙСУ: человек,
        # пришедший проверять изоляцию, обязан отличать один контур от другого
        # глазами. Два тенанта с одинаковым «Демонстрационный контур» в шапке
        # сделали бы наблюдение изоляции неотличимым от её отсутствия.
        display_name=_TENANT_DISPLAY_NAMES.get(tenant_slug, f"Контур {tenant_slug}"),
        timezone="Europe/Moscow",
        created_at=onboarded_at,
    )

    role_ids = {code.value: id_for("role", code.value, master=master_seed) for code in Role}
    roles = tuple(
        RoleRow(
            id=role_ids[code.value],
            tenant_id=tenant_id,
            code=code.value,
            display_name=DEFAULT_ROLES[code].display_name,
            created_at=onboarded_at,
        )
        for code in Role
    )
    role_capabilities = tuple(
        RoleCapabilityRow(tenant_id=tenant_id, role_id=role_ids[code.value], capability=str(item))
        for code in Role
        for item in sorted(DEFAULT_ROLES[code].capabilities)
    )
    # Дефолтная ревизия политики агента (план 06-07): онбординг кладёт её тем же
    # путём, каким создаёт роли, — из объявления в коде. Faker здесь не
    # участвует вовсе, поэтому ни один поток существующих сущностей не
    # сдвигается: дельта дайджеста строго аддитивна (сверено прогоном, запись у
    # golden-узла). `created_by` пуст намеренно: онбординг не является действием
    # администратора, и приписать ему автора значило бы соврать.
    agent_policies = (
        AgentPolicyRow(
            id=id_for("agent_policy", tenant_slug, master=master_seed),
            tenant_id=tenant_id,
            revision=DEFAULT_POLICY_REVISION,
            paused=DEFAULT_POLICY_PAUSED,
            rules=dict(DEFAULT_POLICY_RULES),
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
            created_at=onboarded_at,
        ),
    )
    users = _people(
        tenant_id=tenant_id,
        profile=profile,
        master=master_seed,
        created_at=onboarded_at,
        role_ids=role_ids,
        email_domain=email_domain,
    )
    # Конфиг канала: ящик и шумовые правила — строки конфигурации тенанта
    # (решение CONTEXT), по набору на КАЖДЫЙ тенант: у соседа свой ящик и свои
    # правила, изоляция канала наблюдаема. Faker здесь не участвует вовсе,
    # поэтому ни один поток существующих сущностей не сдвигается — дельта
    # дайджеста строго аддитивна (сверено прогоном, запись у golden-узла).
    mailboxes = (
        MailboxRow(
            id=id_for("mailbox", mailbox_address(tenant_slug), master=master_seed),
            tenant_id=tenant_id,
            imap_host="dovecot",
            imap_port=31143,
            imap_security="unencrypted",
            # dev-sink: mailpit из compose.dev.yaml — ОБЪЯВЛЕННАЯ заглушка SMTP
            # (канон «тихих заглушек нет»); боевой SMTP тенант задаёт конфигом.
            smtp_host="mailpit",
            smtp_port=1025,
            address=mailbox_address(tenant_slug),
            username=mailbox_address(tenant_slug),
            password_file="/run/secrets/mail_password",
            folders=("INBOX", "Sent"),
            enabled=True,
            created_at=onboarded_at,
        ),
    )
    # Конфиг МЕССЕНДЖЕРНОГО канала — той же формы и тем же доводом, что ящик:
    # контур обязан быть пригоден без ручных действий. До этой строки у
    # `app.messenger_channel` не было ни одного писателя, и свежий контур отдавал
    # `not_configured` навсегда — то есть заглушка обещала «обратитесь к
    # администратору», а администратору нечего было нажать.
    #
    # Строка на КАЖДЫЙ тенант, включая соседа: канал у него свой, и изоляция
    # конфига канала наблюдаема так же, как изоляция ящика. Faker здесь не
    # участвует вовсе, поэтому ни один поток существующих сущностей не сдвигается.
    messenger_channels = (
        MessengerChannelRow(
            # Идентификатора у строки нет: первичный ключ — пара
            # ``(tenant_id, channel)`` (ревизия ``0026``), потому что у тенанта не
            # бывает двух конфигураций одного канала. Суррогатный ключ здесь был
            # бы вторым способом адресовать ту же строку.
            tenant_id=tenant_id,
            channel=MESSENGER_CHANNEL,
            enabled=True,
            token_file=MESSENGER_TOKEN_FILE,
            created_at=onboarded_at,
        ),
    )
    # Конфиг ТЕЛЕФОНИИ — третья строка конфигурации тенанта, той же формы и тем
    # же доводом, что ящик и канал мессенджера. Отличие названо у
    # :class:`TelephonyConfigRow`: без неё не работает не экран, а ЗАКОН —
    # ``retention._EXPIRED_SQL`` делает ``join app.telephony_config``, и тенант
    # без строки не отдаёт сметанию ни одного звонка. Faker здесь не участвует
    # вовсе, поэтому ни один поток существующих сущностей не сдвигается.
    telephony_configs = (
        TelephonyConfigRow(
            tenant_id=tenant_id,
            notice_text=TELEPHONY_NOTICE_TEXT,
            retention_days=TELEPHONY_RETENTION_DAYS,
            updated_at=onboarded_at,
        ),
    )
    noise_rules = tuple(
        NoiseRuleRow(
            id=id_for(
                "noise_rule",
                f"{rule.rule_kind}|{rule.header_name or ''}|{rule.match_kind}|{rule.value}",
                master=master_seed,
            ),
            tenant_id=tenant_id,
            rule_kind=rule.rule_kind,
            header_name=rule.header_name,
            match_kind=rule.match_kind,
            value=rule.value,
            enabled=rule.enabled,
            note=None,
            created_at=onboarded_at,
        )
        for rule in DEFAULT_NOISE_RULES
    )
    managers = tuple(
        user for user in users if user.role_id == role_ids["manager"] and user.password
    )
    agent = next(user for user in users if user.password is None)

    # Якоря и дубли раскладываются по клиентам ПО КЛЮЧУ, а не по позиции в
    # переданном списке: иначе перестановка порядка генерации меняла бы, у кого
    # они есть, и property-тест ловил бы это как расхождение — правильно ловил бы.
    anchor_hosts = {key: index for index, key in enumerate(canonical[: profile.anchor_clients])}
    duplicate_hosts = frozenset(canonical[: profile.duplicate_identity_clients])

    # Носители мессенджера — тоже ПО КЛЮЧУ и тем же доводом. Состав считает
    # публичная :func:`messenger_hosts`, а не выражение здесь: инвариант
    # «носители не пересекаются с якорями» проверяется узлом, и второе выражение
    # того же состава означало бы, что узел стережёт копию самого себя.
    messenger_host_keys = frozenset(messenger_hosts(profile))

    # Носители телефонии — тем же доводом и той же публичной функцией.
    call_host_keys = frozenset(call_hosts(profile))

    # Носитель эталонного юрлица (`noise.PINNED_LONG_COMPANY`). Выбор живёт в
    # публичной функции, а не в выражении здесь: инвариант «носитель свободен от
    # якорей и дублей» проверяется тестом, и второе выражение той же формулы
    # означало бы, что тест стережёт копию самого себя (WR-06).
    host_key = long_name_host(profile)

    bundles = [
        _client_bundle(
            key,
            tenant_id=tenant_id,
            profile=profile,
            master=master_seed,
            reference_now=reference_now,
            keys=canonical,
            managers=managers,
            agent=agent,
            anchor_index=anchor_hosts.get(key),
            duplicates_enabled=key in duplicate_hosts,
            # Первый клиент с дублями обязан нести общий ящик отдела: подвид
            # D-04 «двое с общего ящика» не имеет права выпасть монеткой.
            # Условие — по КЛЮЧУ, а не по позиции в переданном списке, иначе
            # перестановка порядка генерации меняла бы состав набора.
            force_shared_mailbox=bool(duplicate_hosts) and key == canonical[0],
            # Тоже по КЛЮЧУ, а не по позиции в `ordered`: иначе перестановка
            # порядка генерации меняла бы носителя, и `test_order_independent`
            # покраснел бы — правильно покраснел бы.
            force_long_legal_name=key == host_key,
            email_domain=email_domain,
            messenger_host=key in messenger_host_keys,
            call_host=key in call_host_keys,
        )
        for key in ordered
    ]

    clients = _dedup_tax_ids(tuple(bundle.client for bundle in bundles), master=master_seed)

    return Dataset(
        profile=profile,
        master_seed=master_seed,
        reference_now=reference_now,
        tenant=tenant,
        roles=roles,
        role_capabilities=role_capabilities,
        agent_policies=agent_policies,
        users=users,
        mailboxes=mailboxes,
        noise_rules=noise_rules,
        messenger_channels=messenger_channels,
        telephony_configs=telephony_configs,
        clients=clients,
        contacts=tuple(row for bundle in bundles for row in bundle.contacts),
        identities=tuple(row for bundle in bundles for row in bundle.identities),
        interactions=tuple(row for bundle in bundles for row in bundle.interactions),
        notes=tuple(row for bundle in bundles for row in bundle.notes),
        history_events=tuple(row for bundle in bundles for row in bundle.history_events),
        spans=tuple(row for bundle in bundles for row in bundle.spans),
        anchors=tuple(row for bundle in bundles for row in bundle.anchors),
        noise_marks=tuple(row for bundle in bundles for row in bundle.marks),
    )


def neighbour_profile(profile: Profile) -> Profile | None:
    """Производный профиль СОСЕДНЕГО тенанта, либо ``None``, если соседа нет.

    **Отделена от** :func:`neighbour_dataset` **затем, чтобы профиль соседа можно
    было взять БЕЗ сборки набора.** Инвариант «носитель эталонного юрлица не
    пересекается ни с якорями, ни с дублями, ни с источниками ядра для близнецов»
    утверждается обходом ВСЕХ профилей
    (``tests/seed/test_reference_client.py::_profiles``), а обход, платящий за
    каждый профиль полным :func:`build`, стоил бы секунд быстрой полосы — большой
    профиль там уже самая дорогая строка. Пока профиль соседа существовал только
    внутри сборки, обход его не видел, и ``neighbour_clients = 3`` делал носителя
    якорным клиентом без красноты где-либо (WR-04).

    ``None`` при ``neighbour_clients == 0`` — то есть у ``small`` и ``large``.

    ЧЕТЫРЕ количества урезаются (якоря, дубли, носители мессенджера и носители
    телефонии), а ``clients`` не урезается, а ПРИСВАИВАЕТСЯ из
    ``neighbour_clients``: у соседа ровно столько клиентов, сколько профиль ему
    объявил. Урезание нужно там, где перенесённое как есть значение оказалось бы
    больше числа клиентов, — такой профиль :func:`_validate_profile` отверг бы, и
    правильно отверг бы. Носители обоих каналов урезаются по ОСТАТКУ после
    занятых ключей, а не по ``clients``: их состав считается от смещения
    (:func:`messenger_hosts`, :func:`call_hosts`).

    Число в этом абзаце сверено с числом урезаний ниже. Прежняя редакция
    называла три при двух (``git show 4d2e7e1:backend/src/corecrm/seed/generator.py``,
    IN-01); после плана ``09-21`` их правда четыре.
    """
    if profile.neighbour_clients == 0:
        return None
    clients = profile.neighbour_clients
    anchors = min(profile.anchor_clients, clients)
    duplicates = min(profile.duplicate_identity_clients, clients)
    return replace(
        profile,
        name=f"{profile.name}-neighbour",
        clients=clients,
        neighbour_clients=0,
        anchor_clients=anchors,
        duplicate_identity_clients=duplicates,
        # Носители мессенджера урезаются НЕ по числу клиентов соседа, а по тому,
        # сколько ключей осталось ПОСЛЕ занятых: состав считается от смещения
        # ``max(anchor_clients, duplicate_identity_clients)``, и урезание по
        # ``clients`` дало бы профиль, который ``_validate_profile`` отверг бы, —
        # и правильно отверг бы. Третье урезание, а не второе: докстрока выше
        # называет теперь три, и число в ней сверено с числом вызовов ``min``.
        messenger_clients=min(profile.messenger_clients, clients - max(anchors, duplicates)),
        # Носители ТЕЛЕФОНИИ урезаются четвёртым и по тому же правилу, что
        # носители мессенджера: состав считается от того же смещения, и
        # урезание по ``clients`` дало бы профиль, который ``_validate_profile``
        # отверг бы. Число урезаний в докстроке выше сверено с числом вызовов
        # ``min`` ниже: их теперь ЧЕТЫРЕ.
        call_clients=min(profile.call_clients, clients - max(anchors, duplicates)),
    )


def neighbour_dataset(
    profile: Profile,
    *,
    master_seed: int = DEFAULT_MASTER_SEED,
    reference_now: datetime = DEFAULT_REFERENCE_NOW,
) -> Dataset | None:
    """Набор СОСЕДНЕГО тенанта, либо ``None``, если профиль его не объявляет.

    **Публичная функция, а не выражение внутри CLI** — по той же причине, по
    которой публична :func:`long_name_host`: инвариант «наборы двух тенантов не
    пересекаются ни идентификаторами, ни почтой» проверяется тестом, и тест,
    вычисляющий набор соседа ВТОРЫМ выражением, стерёг бы тождество своей копии
    с самой собой (WR-06).

    ``None`` при ``neighbour_clients == 0`` — то есть у ``small`` и ``large``, —
    и это условие, а не оптимизация: для них второй проход загрузки не
    запускается и вывод команды сида остаётся прежним до последнего символа.

    Соседний профиль производен (:func:`neighbour_profile`) и в
    :data:`~corecrm.seed.profiles.PROFILES` НЕ попадает: второе имя в реестре
    означало бы, что его можно загрузить самостоятельно — то есть получить контур
    соседа без контура, рядом с которым он существует. **Из отсутствия в реестре
    НЕ следует отсутствия под инвариантами:** производные профили дописываются к
    обходу отдельно, у :func:`neighbour_profile`, и как раз затем эта функция и
    отделена от сборки.
    """
    derived = neighbour_profile(profile)
    if derived is None:
        return None
    return build(
        profile=derived,
        master_seed=neighbour_master_seed(master_seed),
        reference_now=reference_now,
        tenant_slug=NEIGHBOUR_TENANT_SLUG,
        email_domain=NEIGHBOUR_EMAIL_DOMAIN,
    )


def _dedup_tax_ids(clients: tuple[ClientRow, ...], *, master: int) -> tuple[ClientRow, ...]:
    """Развести совпавшие ИНН, не завися от порядка генерации.

    ``unique (tenant_id, inn)`` объявлен ревизией 0003, и совпадение двух
    случайных ИНН уронило бы загрузку целиком. Вероятность мала, но «мала» — это
    не «нулевая», а сид обязан грузиться при любом мастер-сиде. Разрешение идёт
    по КАНОНИЧЕСКОМУ порядку ключей, поэтому его результат не зависит от того,
    в каком порядке шла генерация.

    **Число попыток ограничено** (:data:`_TAX_ID_ATTEMPTS`). Прежняя редакция
    крутила ``while`` без границы и завершалась только потому, что каждая попытка
    сеется по-новому, — то есть рассуждала о вероятности в докстроке и на ту же
    вероятность опиралась в условии выхода. Сузившийся генератор ИНН (апгрейд
    Faker, профиль с числом клиентов больше числа различимых значений) подвесил
    бы команду сида вместо отказа, а подвисшая команда диагностируется хуже
    любого исключения (WR-14).
    """
    taken: set[str] = set()
    resolved: dict[str, ClientRow] = {}
    for client in sorted(clients, key=lambda row: row.natural_key):
        inn = client.inn
        attempt = 0
        while inn in taken:
            attempt += 1
            if attempt > _TAX_ID_ATTEMPTS:
                raise RuntimeError(
                    f"не удалось развести ИНН клиента {client.natural_key!r} за "
                    f"{_TAX_ID_ATTEMPTS} попыток: развести удалось {len(taken)} "
                    f"идентификаторов из {len(clients)} требуемых — генератор ИНН "
                    "перестал давать различимые значения"
                )
            retry = faker_for("client.inn", f"{client.natural_key}#{attempt}", master=master)
            inn = retry.businesses_inn()
        taken.add(inn)
        resolved[client.natural_key] = replace(client, inn=inn)
    return tuple(resolved[client.natural_key] for client in clients)


# ---------------------------------------------------------------------------
# Почтовый материал (план 03-07): содержание писем, которые сид кладёт в Dovecot
# ---------------------------------------------------------------------------
#
# Генератор отдаёт МАТЕРИАЛ — кто, кому, что и когда написал, — а рендер .eml
# и IMAP APPEND живут в :mod:`corecrm.seed.mailseed`: то же разделение, что
# между строками таблиц здесь и записью в БД у loader'а. Дайджест набора этот
# материал не покрывает и не должен: письма не являются строками БД (в базу их
# приведёт живой ingest), а их детерминизм утверждается узлом
# ``test_seed_mail_is_deterministic`` побайтовым сравнением двух генераций.


@dataclass(frozen=True, slots=True)
class MailLetter:
    """Одно письмо сида до того, как стало байтами .eml.

    ``references``/``in_reply_to`` несут НАТУРАЛЬНЫЕ КЛЮЧИ писем, а не
    Message-ID: единственное место, где ключ превращается в идентификатор, —
    ``mailseed.message_id_for`` (``id_for('mail', key)``), и второй формулы
    этого превращения не существует.
    """

    #: Натуральный ключ письма — материал ``id_for('mail', key)``.
    key: str

    #: ``INBOX`` | ``Sent``.
    folder: str

    #: Класс письма фазы: ``chain`` | ``bridge`` | ``sent`` | ``noise_autoreply``
    #: | ``noise_bulk`` | ``noise_noreply`` | ``unknown`` | ``cp1251``.
    kind: str

    from_name: str
    from_addr: str
    to_addr: str
    subject: str
    body: str

    #: Момент отправки — производный от ``reference_now``, системных часов в
    #: пакете нет (Pitfall 3). Он же становится Date-заголовком и ``dt=`` у
    #: APPEND (INTERNALDATE, Pitfall 12).
    sent_at: datetime

    #: Кодировка тела. ``windows-1251`` у одного письма — намеренно (Pitfall 8).
    charset: str = "utf-8"

    references: tuple[str, ...] = ()
    in_reply_to: str | None = None

    #: Дополнительные заголовки (шумовые маркеры: Auto-Submitted, List-Id…).
    headers: tuple[tuple[str, str], ...] = ()

    #: IMAP-флаги APPEND: у Sent — ``\\Seen`` (письмо, отправленное нами,
    #: непрочитанным не бывает).
    flags: tuple[str, ...] = ()


def mailbox_address(tenant_slug: str) -> str:
    """Адрес подключённого ящика тенанта — ЕДИНСТВЕННАЯ формула.

    Ею пользуются и строка ``app.mailbox`` в :func:`build`, и адресация писем в
    :func:`mail_material`: два независимых выражения разошлись бы молча, и
    письма сида перестали бы приходить в ящик, который читает ingest.
    """
    return f"sales@{tenant_slug}.{MAIL_DOMAIN}"


#: Темы деловой переписки почтового сида. Закрытый список, как ``_TOPICS`` в
#: ``noise.py``: «похожие темы» и «разные темы» различаются механически.
_MAIL_TOPICS: Final[tuple[str, ...]] = (
    "сроки приёмки этапа",
    "акт сверки взаиморасчётов",
    "коммерческое предложение",
    "продление договора поддержки",
    "доступы к тестовому стенду",
    "план миграции данных",
)

#: Абзацы тел. Родовые формулировки без вокабуляра заказчика (boundary-гейт).
_MAIL_BODIES: Final[tuple[str, ...]] = (
    "Добрый день! Подтверждаем договорённости по итогам звонка.",
    "Коллеги, направляем уточнение по составу работ и срокам.",
    "Просим согласовать редакцию документа до конца недели.",
    "По результатам проверки замечаний нет, можно подписывать.",
    "Уточните, пожалуйста, состав команды на следующий этап.",
    "Счёт выставим после подписания акта, как договаривались.",
)

#: Сколько клиентов несут цепочки переписки. Первый по каноническому порядку —
#: носитель цепочки из 12 писем (узел приёмки ``03-UI-SPEC`` § Density п. 3).
_CHAIN_HOSTS: Final = 3

#: Неопознанных отправителей без identity сверх адреса-эталона и «двойника»:
#: итого 5+ писем класса «неопознанное» (план 03-07, узел покрытия классов).
_STRANGERS: Final = 3


def _mail_people(dataset: Dataset, client: ClientRow) -> tuple[tuple[str, str], ...]:
    """Пары (имя, адрес) контактных лиц клиента — отправители его писем.

    Значения — ТЕ ЖЕ identity, которые loader кладёт в ``public.identity``:
    согласованность писем и identity держится общим материалом набора, а не
    дисциплиной двух генераторов. Порядок — по адресу: устойчив к порядку
    генерации (Pitfall 1).
    """
    names = {row.id: row.full_name for row in dataset.contacts if row.client_id == client.id}
    pairs = sorted(
        (row.value, names[row.contact_id])
        for row in dataset.identities
        if row.contact_id in names and row.kind == "email"
    )
    return tuple((name, addr) for addr, name in pairs)


def _mail_body(fake: faker.Faker) -> str:
    """Два разных абзаца из закрытого списка."""
    first = str(fake.random_element(_MAIL_BODIES))
    second = str(fake.random_element(_MAIL_BODIES))
    if second == first:
        second = _MAIL_BODIES[(_MAIL_BODIES.index(first) + 1) % len(_MAIL_BODIES)]
    return f"{first}\n\n{second}"


def _chain_letters(
    client: ClientRow,
    people: tuple[tuple[str, str], ...],
    *,
    master: int,
    reference_now: datetime,
    box: str,
    pinned_twelve: bool,
) -> list[MailLetter]:
    """Класс 1 и класс 3: цепочка входящих + одно исходящее в Sent.

    Письма связаны References/In-Reply-To по правилу JWZ (каждое несёт весь
    хвост), темы с Re:-префиксом. Исходящий ответ от адреса ящика уходит в
    ``Sent`` с ``\\Seen`` — его находит Sent-scan, и направление ``out``
    наблюдаемо на живом ingest (CHAN-03).
    """
    key = client.natural_key
    fake = faker_for("mail.chain", key, master=master)
    length = 12 if pinned_twelve else fake.random_int(2, 12)
    topic = str(fake.random_element(_MAIL_TOPICS))
    root_subject = f"{topic.capitalize()} — {client.short_name}"
    days = fake.random_int(45, 900)
    started = reference_now - timedelta(days=days)

    letters: list[MailLetter] = []
    keys: list[str] = []
    for index in range(length):
        letter_key = f"{key}/chain-{index:02d}"
        name, addr = people[index % len(people)]
        letters.append(
            MailLetter(
                key=letter_key,
                folder="INBOX",
                kind="chain",
                from_name=name,
                from_addr=addr,
                to_addr=box,
                subject=root_subject if index == 0 else f"Re: {root_subject}",
                body=_mail_body(fake),
                sent_at=started + timedelta(hours=3 * index),
                references=tuple(keys),
                in_reply_to=keys[-1] if keys else None,
            )
        )
        keys.append(letter_key)

    letters.append(
        MailLetter(
            key=f"{key}/sent-00",
            folder="Sent",
            kind="sent",
            from_name="Отдел продаж",
            from_addr=box,
            to_addr=people[0][1],
            subject=f"Re: {root_subject}",
            body=_mail_body(fake),
            sent_at=started + timedelta(minutes=90),
            references=(keys[0],),
            in_reply_to=keys[0],
            flags=("\\Seen",),
        )
    )
    return letters


def _bridge_letters(
    client: ClientRow,
    people: tuple[tuple[str, str], ...],
    *,
    master: int,
    reference_now: datetime,
    box: str,
) -> list[MailLetter]:
    """Класс 2: две независимые ветки и письмо-мост, сшивающее их References.

    До моста ветки не пересекаются ни одним идентификатором — merge тредов на
    живом ingest наблюдается только на таком материале (Pattern 3, JWZ).
    """
    key = client.natural_key
    fake = faker_for("mail.bridge", key, master=master)
    days = fake.random_int(30, 400)
    started = reference_now - timedelta(days=days)

    letters: list[MailLetter] = []
    branches: dict[str, list[str]] = {}
    for branch, subject in (
        ("a", f"Согласование договора — {client.short_name}"),
        ("b", f"Закрывающие документы — {client.short_name}"),
    ):
        keys: list[str] = []
        for index in range(2):
            letter_key = f"{key}/bridge-{branch}-{index:02d}"
            name, addr = people[index % len(people)]
            letters.append(
                MailLetter(
                    key=letter_key,
                    folder="INBOX",
                    kind="bridge",
                    from_name=name,
                    from_addr=addr,
                    to_addr=box,
                    subject=subject if index == 0 else f"Re: {subject}",
                    body=_mail_body(fake),
                    sent_at=started + timedelta(hours=2 * index, minutes=7 if branch == "b" else 0),
                    references=tuple(keys),
                    in_reply_to=keys[-1] if keys else None,
                )
            )
            keys.append(letter_key)
        branches[branch] = keys

    name, addr = people[0]
    letters.append(
        MailLetter(
            key=f"{key}/bridge",
            folder="INBOX",
            kind="bridge",
            from_name=name,
            from_addr=addr,
            to_addr=box,
            subject=f"Re: Согласование договора — {client.short_name}",
            body=(
                "Сводим обе ветки в одну: договор и закрывающие связаны, "
                "отвечаю разом по обеим темам.\n\n" + _mail_body(fake)
            ),
            sent_at=started + timedelta(hours=6),
            references=tuple(branches["a"]) + tuple(branches["b"]),
            in_reply_to=branches["a"][-1],
        )
    )
    return letters


def _noise_letters(
    people: tuple[tuple[str, str], ...],
    *,
    master: int,
    reference_now: datetime,
    box: str,
) -> list[MailLetter]:
    """Класс 4: по письму на каждый вид дефолтного шума (CHAN-05).

    Автоответчик приходит С ИЗВЕСТНОГО адреса намеренно: шум решается ДО
    identity-выборки (решение 03-06), и материал обязан давать это наблюдать.
    """
    fake = faker_for("mail.noise", "tenant", master=master)
    autoreply_at = reference_now - timedelta(days=fake.random_int(3, 30))
    bulk_at = reference_now - timedelta(days=fake.random_int(3, 30))
    noreply_at = reference_now - timedelta(days=fake.random_int(3, 30))
    back_at = (autoreply_at + timedelta(days=7)).strftime("%d.%m.%Y")
    name, addr = people[0]
    return [
        MailLetter(
            key="noise/autoreply-00",
            folder="INBOX",
            kind="noise_autoreply",
            from_name=name,
            from_addr=addr,
            to_addr=box,
            subject="Автоответ: отсутствие в офисе",
            body=f"Меня нет в офисе, вернусь {back_at}. По срочным вопросам — коллеги.",
            sent_at=autoreply_at,
            headers=(("Auto-Submitted", "auto-replied"),),
        ),
        MailLetter(
            key="noise/newsletter-00",
            folder="INBOX",
            kind="noise_bulk",
            from_name="Дайджест отрасли",
            from_addr=f"digest@news.{MAIL_DOMAIN}",
            to_addr=box,
            subject="Дайджест отрасли за неделю",
            body="Подборка новостей отрасли. Вы получили это письмо по подписке.",
            sent_at=bulk_at,
            headers=(
                ("List-Id", f"<industry.news.{MAIL_DOMAIN}>"),
                ("Precedence", "bulk"),
            ),
        ),
        MailLetter(
            key="noise/noreply-00",
            folder="INBOX",
            kind="noise_noreply",
            from_name="Уведомления биллинга",
            from_addr=f"noreply@billing.{MAIL_DOMAIN}",
            to_addr=box,
            subject="Заявка принята",
            body="Ваша заявка зарегистрирована. Это письмо сформировано автоматически.",
            sent_at=noreply_at,
        ),
    ]


def _unknown_letters(
    dataset: Dataset,
    *,
    master: int,
    reference_now: datetime,
    box: str,
) -> list[MailLetter]:
    """Класс 5: пять с лишним писем с адресов, которых нет ни в одной identity.

    Первый — адрес-эталон приёмки UI. Второй несёт display-name, похожий на
    носителя эталонного юрлица (``long_name_host``), — пища для pg_trgm-подсказок
    триажа: кандидат ранжируется по похожести имени, решение остаётся за
    человеком (locked decision «over-merge дороже under-merge»).
    """
    host_key = long_name_host(dataset.profile)
    host = next((row for row in dataset.clients if row.natural_key == host_key), dataset.clients[0])
    letters = [
        MailLetter(
            key="unknown/etalon",
            folder="INBOX",
            kind="unknown",
            from_name="Анастасия Константинопольская-Вишневецкая",
            from_addr=ETALON_UNKNOWN_ADDRESS,
            to_addr=box,
            subject="По договору 14-2026",
            body="Добрый день! Пишу впервые: подскажите, кто ведёт наш договор?",
            sent_at=reference_now - timedelta(days=2, hours=5),
        ),
        MailLetter(
            key="unknown/twin",
            folder="INBOX",
            kind="unknown",
            from_name=f"{host.short_name} — отдел снабжения",
            from_addr=f"snab@po-partner.{MAIL_DOMAIN}",
            to_addr=box,
            subject="Уточнение по спецификации",
            body="Коллеги, направьте актуальную спецификацию по нашему заказу.",
            sent_at=reference_now - timedelta(days=3, hours=2),
        ),
    ]
    for index in range(_STRANGERS):
        fake = faker_for("mail.unknown", f"stranger-{index}", master=master)
        letters.append(
            MailLetter(
                key=f"unknown/stranger-{index:02d}",
                folder="INBOX",
                kind="unknown",
                from_name=fake.name(),
                from_addr=f"contact-{index}@partner-{index}.{MAIL_DOMAIN}",
                to_addr=box,
                subject=str(fake.random_element(_MAIL_TOPICS)).capitalize(),
                body=_mail_body(fake),
                sent_at=reference_now - timedelta(days=fake.random_int(4, 40)),
            )
        )
    return letters


def _cp1251_letter(
    people: tuple[tuple[str, str], ...],
    *,
    master: int,
    reference_now: datetime,
    box: str,
) -> MailLetter:
    """Класс 6: тело в cp1251 с объявленным charset (Pitfall 8).

    Отправитель ИЗВЕСТЕН (identity есть): письмо обязано доехать до истории
    клиента, то есть fallback-цепочка декодирования проверяется на полном пути,
    а не только на парсере.
    """
    fake = faker_for("mail.cp1251", "letter", master=master)
    name, addr = people[-1]
    return MailLetter(
        key="cp1251/letter-00",
        folder="INBOX",
        kind="cp1251",
        from_name=name,
        from_addr=addr,
        to_addr=box,
        subject="Согласование сроков (legacy-кодировка)",
        body="Добрый день! Это письмо намеренно отправлено в кодировке windows-1251.",
        sent_at=reference_now - timedelta(days=fake.random_int(5, 60)),
        charset="windows-1251",
    )


def mail_material(dataset: Dataset) -> tuple[MailLetter, ...]:
    """Материал почтового сида: все шесть классов писем фазы.

    Та же дисциплина, что у :func:`_client_bundle`: каждый носитель выбирается
    по КАНОНИЧЕСКОМУ порядку ключей (сортировка ``natural_key``), а не по
    позиции в кортеже набора, — перестановка порядка генерации не меняет ни
    состава, ни одного значения. Случайность — только ``faker_for``/``id_for``
    от идентичности письма.
    """
    master = dataset.master_seed
    reference_now = dataset.reference_now
    box = mailbox_address(dataset.tenant.slug)
    clients = sorted(dataset.clients, key=lambda row: row.natural_key)
    hosts = clients[: min(_CHAIN_HOSTS, len(clients))]

    letters: list[MailLetter] = []
    for index, client in enumerate(hosts):
        people = _mail_people(dataset, client)
        letters.extend(
            _chain_letters(
                client,
                people,
                master=master,
                reference_now=reference_now,
                box=box,
                pinned_twelve=index == 0,
            )
        )
    first_people = _mail_people(dataset, hosts[0])
    letters.extend(
        _bridge_letters(hosts[0], first_people, master=master, reference_now=reference_now, box=box)
    )
    letters.extend(
        _noise_letters(first_people, master=master, reference_now=reference_now, box=box)
    )
    letters.extend(_unknown_letters(dataset, master=master, reference_now=reference_now, box=box))
    letters.append(
        _cp1251_letter(first_people, master=master, reference_now=reference_now, box=box)
    )
    return tuple(letters)


# ---------------------------------------------------------------------------
# Материал мессенджера
# ---------------------------------------------------------------------------

#: Темы синтетических разговоров. Первая реплика каждой сессии берётся отсюда,
#: последующие — из :data:`_MESSENGER_FOLLOW_UPS`. Тексты короткие намеренно: в
#: чате пишут не абзацами, и сессия из трёх «писем» проверяла бы форму, которой
#: у канала не бывает.
_MESSENGER_OPENERS: Final[tuple[str, ...]] = (
    "Добрый день! Подскажите, когда ждать счёт по этапу приёмки?",
    "Здравствуйте! Мы получили доступы, начали настройку — вопросов пока нет.",
    "Добрый день, уточните, пожалуйста, срок ответа по замечаниям.",
    "Здравствуйте! Отправили правки по протоколу встречи, посмотрите?",
)

#: Продолжения. Значения подобраны так, чтобы ответ «нам» и реплика «от нас»
#: читались разговором, а не двумя монологами.
_MESSENGER_FOLLOW_UPS: Final[tuple[str, ...]] = (
    "Счёт выставим до конца недели, реквизиты те же.",
    "Спасибо, ждём.",
    "Замечания посмотрим и вернёмся с ответом в течение двух рабочих дней.",
    "Договорились, тогда созвонимся в пятницу.",
    "Правки получили, принимаем в работу.",
)

#: Сессия-ловушка, которую фаза ловит двумя ловушками роста, — ОБЪЯВЛЕННАЯ, а не
#: случайно получившаяся. Первая реплика кончается строкой-маркером («Всего
#: доброго» стоит в списке маркеров чанкера), а факт лежит во ВТОРОЙ.
#:
#: Зачем она в наборе: ``clean_body`` возвращает ПРЕФИКС сырого тела, оборванный
#: на первом маркере. Применённый к склеенному телу сессии, он выбросил бы из
#: индекса всё после «Всего доброго», не подняв ни одного исключения — то есть
#: ASK перестал бы знать то, что человек видит в карточке. Цепочка чанкует
#: РЕПЛИКУ, и ровно эта сессия делает свойство проверяемым на глаз, а не только
#: узлом.
_MESSENGER_TRAP_OPENER: Final = (
    "Добрый день! По этапу приёмки вопросов нет, спасибо за оперативность.\n"
    "Всего доброго,\nотдел закупок"
)

#: Факт, лежащий ВО ВТОРОЙ реплике сессии-ловушки. Он и есть то, что пропало бы
#: из индекса при очистке склеенного тела.
#:
#: Реплика вторая, то есть ИСХОДЯЩАЯ (стороны чередуются), поэтому текст
#: сформулирован от нас: факт, приписанный не той стороне, врал бы в провенансе —
#: там, где направление и есть проверяемое поле.
_MESSENGER_TRAP_FACT: Final = (
    "Принято. И ещё: приёмку второго этапа мы перенесли на 14 октября — "
    "подтверждение отправим письмом."
)


def messenger_material(dataset: Dataset) -> tuple[MessengerSession, ...]:
    """Материал мессенджерного сида: синтетические сессии в порядке ключей клиентов.

    **В дайджест набора эти сессии НЕ входят, и это не упущение.**
    :func:`dataset_digest` считается по строкам, которые генератор ПОРОДИЛ, а
    сессию в базу приводит ПРОДУКТОВАЯ цепочка
    (:func:`corecrm.app.messenger.ingest.record_message`) при загрузке. То же
    разделение, тот же довод и тот же прецедент, что у :func:`mail_material`:
    материал детерминирован, а строки БД появляются тем путём, каким их положил
    бы живой канал. Детерминизм СТРОК при этом не потерян — он утверждается
    сверкой содержимого таблиц после двух прогонов
    (``tests/seed/test_determinism.py``), а не тем, что строки посчитал генератор.

    Та же дисциплина, что у :func:`mail_material`: носители выбираются по
    КАНОНИЧЕСКОМУ порядку ключей, случайность — только ``faker_for``/``id_for``
    от идентичности сессии. Своим потоком Faker (``messenger``), поэтому ни одно
    значение остальных сущностей не сдвигается.
    """
    master = dataset.master_seed
    # Моментов здесь нет намеренно: материал несёт СМЕЩЕНИЕ в днях (как
    # ``noise.Message.days_before``), а абсолютный момент считает загрузчик от
    # ``dataset.reference_now``. Второе выражение точки отсчёта означало бы, что
    # смещение можно посчитать от чужого «сейчас».
    # Лицо ищется ПО КЛЮЧУ, а не по позиции в кортеже набора: порядок кортежа
    # задан порядком генерации, который property-узел перестанавливает, — и
    # «первое лицо клиента», взятое позицией, менялось бы от перестановки. Это
    # ровно та ошибка, из-за которой якоря и дубли раскладываются по ключу.
    # Идентичность канала висит на нулевом слоте (см. ``_client_bundle``),
    # поэтому ключ лица известен выражением, а не поиском.
    contacts_by_id = {row.id: row for row in dataset.contacts}

    sessions: list[MessengerSession] = []
    for host_index, client_key in enumerate(messenger_hosts(dataset.profile)):
        contact = contacts_by_id[id_for("contact", f"{client_key}/contact-0", master=master)]
        fake = faker_for("messenger", client_key, master=master)
        sender_key = account_key(client_key, master=master)
        for index in range(dataset.profile.messenger_sessions):
            replies_count = _MESSENGER_REPLY_COUNTS[index % len(_MESSENGER_REPLY_COUNTS)]
            # Ловушка ставится на ПЕРВОГО носителя и на сессию, у которой
            # заведомо больше одной реплики: факту негде лежать во второй
            # реплике сессии, состоящей из одной.
            trap = host_index == 0 and replies_count > 1 and index == 1
            replies: list[MessengerReply] = []
            for reply_index in range(replies_count):
                if trap and reply_index == 0:
                    body = _MESSENGER_TRAP_OPENER
                elif trap and reply_index == 1:
                    body = _MESSENGER_TRAP_FACT
                elif reply_index == 0:
                    body = str(fake.random_element(_MESSENGER_OPENERS))
                else:
                    body = str(fake.random_element(_MESSENGER_FOLLOW_UPS))
                replies.append(
                    MessengerReply(
                        # Первая — всегда входящая: исходящая не нашла бы лица
                        # (идентичности у бота нет) и уехала бы в `triage`.
                        # Дальше стороны чередуются — разговор, а не монолог.
                        direction="in" if reply_index % 2 == 0 else "out",
                        minutes_after=_MESSENGER_REPLY_MINUTES[
                            reply_index % len(_MESSENGER_REPLY_MINUTES)
                        ],
                        body=body,
                    )
                )
            sessions.append(
                MessengerSession(
                    client_key=client_key,
                    channel=MESSENGER_CHANNEL,
                    # Адрес чата равен ключу собеседника: у личной переписки в
                    # Bot API это одно и то же число, и синтетика повторяет
                    # форму, а не выдумывает свою.
                    chat_key=sender_key,
                    sender_key=sender_key,
                    sender_display=contact.full_name,
                    days_before=_MESSENGER_SESSION_DAYS_BEFORE[index],
                    replies=tuple(replies),
                )
            )
    return tuple(sessions)


# ---------------------------------------------------------------------------
# Материал телефонии
# ---------------------------------------------------------------------------


def _call_long_replies(
    fake: faker.Faker, *, duration_s: int, count: int
) -> tuple[CallReplyLine, ...]:
    """Длинная расшифровка — ГЕНЕРАТОРОМ реплик, а не литералом.

    Шестьсот реплик литералом — это шестьсот строк в файле, который читают
    целиком; при этом ни одна из них не несёт смысла, которого не несут семь.

    Плечи чередуются, ``ts`` растёт строго: писатель сводит дорожки в одну
    ленту по времени (``transcript.place_replies``), и две реплики с одинаковым
    началом дали бы порядок, зависящий от сортировки, а не от разговора.
    """
    step = duration_s / count
    lines: list[CallReplyLine] = []
    for index in range(count):
        internal = index % 2 == 0
        source = _CALL_INTERNAL_LINES if internal else _CALL_CLIENT_LINES
        begin = round(index * step, 3)
        lines.append(
            CallReplyLine(
                side="internal" if internal else "client",
                ts_from=begin,
                # Реплика короче шага: пауза между репликами есть у любого
                # разговора, и сегменты внахлёст читались бы как перебивание.
                ts_to=round(begin + step * 0.8, 3),
                text=str(fake.random_element(source)),
            )
        )
    return tuple(lines)


def _call_short_replies(fake: faker.Faker, *, duration_s: int) -> tuple[CallReplyLine, ...]:
    """Рядовая расшифровка: от трёх до семи реплик по тем же правилам."""
    count = int(fake.random_int(3, 7))
    return _call_long_replies(fake, duration_s=max(duration_s, count), count=count)


def call_material(dataset: Dataset) -> tuple[CallConversation, ...]:
    """Материал телефонии: синтетические разговоры в порядке ключей клиентов.

    **В дайджест набора эти разговоры НЕ входят, и это не упущение.**
    :func:`dataset_digest` считается по строкам, которые генератор ПОРОДИЛ, а
    разговор в базу приводит ПРОДУКТОВАЯ цепочка
    (:func:`corecrm.app.telephony.ingest.record_call_event` и писатели состояний
    рядом с ней) при загрузке. То же разделение, тот же довод и тот же
    прецедент, что у :func:`mail_material` и :func:`messenger_material`:
    материал детерминирован, а строки БД появляются тем путём, каким их положила
    бы АТС. Детерминизм СТРОК при этом не потерян — его утверждает сверка
    содержимого таблиц после двух прогонов (``tests/seed/test_determinism.py``,
    карта ``_READBACK`` несёт все четыре таблицы звонка), а не тем, что строки
    посчитал генератор.

    **Моментов здесь нет намеренно:** материал несёт СМЕЩЕНИЕ (дни плюс минуты),
    а абсолютное начало разговора считает загрузчик от ``dataset.reference_now``.
    Второе выражение точки отсчёта означало бы, что смещение можно посчитать от
    чужого «сейчас» — довод дословно тот же, что у мессенджера.

    Носители выбираются по КАНОНИЧЕСКОМУ порядку ключей (:func:`call_hosts`), а
    не по позиции в кортеже набора; случайность — только ``faker_for``/``id_for``
    от идентичности разговора. Поток Faker СВОЙ (``call``), третий по счёту,
    поэтому ни одно значение остальных сущностей не сдвигается.

    **Фикстуры ``backend/tests/fixtures/ari_events/*.json`` здесь не читаются и
    читаться не имеют права:** тестовая фикстура — не источник поставки. Снапшот
    канала строит :func:`call_events` по тем полям, которые читает продукт.
    """
    master = dataset.master_seed
    contacts_by_id = {row.id: row for row in dataset.contacts}

    conversations: list[CallConversation] = []
    for host_index, client_key in enumerate(call_hosts(dataset.profile)):
        # Лицо ищется ПО КЛЮЧУ, а не по позиции в кортеже набора: порядок
        # кортежа задан порядком генерации, который property-узел
        # перестанавливает. Телефонная идентичность висит на нулевом слоте
        # (см. ``_client_bundle``), поэтому ключ лица известен выражением.
        contact = contacts_by_id[id_for("contact", f"{client_key}/contact-0", master=master)]
        fake = faker_for("call", client_key, master=master)
        counterpart = phone_number(client_key, master=master)
        for index in range(dataset.profile.calls_per_client):
            ordinal = host_index * dataset.profile.calls_per_client + index
            state = _CALL_TRANSCRIPT_STATES[ordinal % len(_CALL_TRANSCRIPT_STATES)]
            # Длинная расшифровка ставится на ПЕРВЫЙ разговор первого носителя:
            # его состояние — ``done`` по построению цикла, а приёмка плотности
            # раскрывает ровно один источник (D-66).
            long_one = ordinal == 0
            waiting = state == STATE_WHILE_WAITING
            # **Несостоявшийся звонок — это ровно ``no_recording``, и связь тут
            # причинная, а не декоративная:** разговора не было, значит записи
            # не будет и быть не может. Обратная раскладка («каждый седьмой по
            # счёту не состоялся») дала бы звонок с нулевой длительностью и
            # готовой расшифровкой — на экране это читается не как
            # несостоявшийся вызов, а как дефект записи.
            #
            # Следствие, ради которого правило именно такое: ``duration_ms = 0``
            # присутствует в КАЖДОМ профиле по построению — цикл состояний несёт
            # ``no_recording``, а ``_validate_profile`` требует, чтобы разговоров
            # было не меньше длины цикла.
            answered = state != STATE_AFTER_THE_WAIT
            # Разговор, чей конец НЕ приехал, — каждый одиннадцатый: у него
            # ``duration_ms`` остаётся ``null``, и это ВТОРАЯ форма «нет
            # длительности», отличная от нуля. Длинный разговор исключён: на нём
            # меряют прокрутку, и «длительность неизвестна» там сбила бы замер.
            finished = not (ordinal % 11 == 10 and not long_one)
            duration_s = (
                _CALL_LONG_DURATION
                if long_one
                else (_CALL_DURATIONS[ordinal % len(_CALL_DURATIONS)] if answered else 0)
            )
            if long_one:
                replies = _call_long_replies(
                    fake, duration_s=_CALL_LONG_DURATION, count=_CALL_LONG_REPLIES
                )
            elif state in _CALL_STATES_WITH_TEXT:
                # Состояния с текстом состоялись по построению правила выше:
                # ``done`` и ``recording_deleted`` не входят в
                # ``{no_recording}``, и пустая расшифровка под состоянием
                # ``done`` — прямой отказ писателя (``EmptyTranscriptIsNotDone``).
                replies = _call_short_replies(fake, duration_s=duration_s)
            else:
                replies = ()
            conversations.append(
                CallConversation(
                    client_key=client_key,
                    # Ключ разговора формой повторяет ``uniqueid`` Asterisk —
                    # «секунды.счётчик», — а не выдумывает свою: по нему цепочка
                    # опознаёт повтор, и синтетика, непохожая на живой канал
                    # ровно в этом поле, проверяла бы форму, которой не бывает.
                    call_id=f"{1770000000 + ordinal * 37 + host_index}.{4000 + ordinal}",
                    counterpart=counterpart,
                    extension=_CALL_EXTENSIONS[ordinal % len(_CALL_EXTENSIONS)],
                    # Каждый третий — исходящий: звонки «мы им» и «они нам»
                    # дают РАЗНЫЕ снапшоты (вторая сторона в ``connected``
                    # против ``caller``), и набор из одних входящих проверял бы
                    # одну ветку ``call_parties`` из двух.
                    direction="out" if ordinal % 3 == 2 else "in",
                    days_before=(
                        0 if waiting else _CALL_DAYS_BEFORE[ordinal % len(_CALL_DAYS_BEFORE)]
                    ),
                    minutes_before=(
                        _CALL_WAITING_MINUTES[ordinal % len(_CALL_WAITING_MINUTES)]
                        if waiting
                        else 0
                    ),
                    duration_s=duration_s,
                    answered=answered,
                    finished=finished,
                    transcript_state=state,
                    replies=replies,
                    recording_name=f"{contact.id.hex[:12]}-{ordinal:04d}.wav",
                    # Адрес байтов производен от ключа разговора, а не случаен:
                    # два прогона сида обязаны дать одну и ту же строку в
                    # ``app.call.recording_sha256`` — её сверяет карта
                    # ``_READBACK``. Самих БАЙТОВ по этому адресу нет: разбор в
                    # докстроке ``loader.write_calls``.
                    recording_sha256=hashlib.sha256(
                        f"{master}|call-recording|{client_key}|{ordinal}".encode()
                    ).hexdigest(),
                )
            )
    return tuple(conversations)


def call_events(
    conversation: CallConversation, *, started_at: datetime
) -> tuple[dict[str, Any], ...]:
    """Пара событий ARI одного разговора: начало и — если приехал — конец.

    **Разговор кладётся ПАРОЙ событий, а не одним**, иначе у сидового звонка не
    будет длительности: ``ingest.call_report`` ставит ``ended_at`` только у
    события конца, а ``duration_ms`` строки дописывает ВТОРОЕ событие пары
    (план ``09-16``). Один ``StasisStart`` дал бы контур, в котором у каждого
    звонка «длительность неизвестна», — то есть CR-01, воспроизведённый в данных.

    **Снапшот строится по тем полям, которые ЧИТАЕТ продукт**, и по ним же
    сверен: ``channel.creationtime``, ``channel.state``,
    ``channel.channelvars['CHANNEL(linkedid)']``, ``channel.caller.number``,
    ``channel.connected.number``, ``channel.dialplan.exten``, ``timestamp``,
    ``cause``, ``cause_txt`` (``ingest.call_parties``/``call_report``). Поля
    ``id`` и ``name`` продукт не читает ВОВСЕ и стоят здесь ради узнаваемости
    снимка человеком.

    **Как получается направление.** Правило ``call_parties`` — «вторая сторона
    есть тот из двух номеров, который НЕ равен набранному»:

    * входящий: ``caller.number`` = номер клиента, ``dialplan.exten`` = внутренний
      номер ⇒ вторая сторона взялась из ``caller`` ⇒ ``in``;
    * исходящий: ``caller.number`` = внутренний номер, равный набранному,
      ``connected.number`` = номер клиента ⇒ вторая сторона взялась из
      ``connected`` ⇒ ``out``.

    Второе — снимок ПЛЕЧА, поднятого к внутреннему аппарату, и это ровно та
    граница, которую докстрока ``call_parties`` называет словами: направление
    есть свойство КАНАЛА, а не разговора.
    """
    ended_at = started_at + timedelta(seconds=conversation.duration_s)
    incoming = conversation.direction == "in"
    channel: dict[str, Any] = {
        "id": conversation.call_id,
        "name": (
            f"PJSIP/trunk-inbound-{conversation.call_id.split('.')[-1]}"
            if incoming
            else f"PJSIP/{conversation.extension}-{conversation.call_id.split('.')[-1]}"
        ),
        "state": "Up" if conversation.answered else "Ring",
        "caller": {"name": "", "number": conversation.counterpart if incoming else ""},
        "connected": {"name": "", "number": "" if incoming else conversation.counterpart},
        "accountcode": "",
        "dialplan": {
            "context": "inbound-calls" if incoming else "outbound-calls",
            "exten": conversation.extension,
            "priority": 2,
            "app_name": "Stasis",
            "app_data": "corecrm-telephony",
        },
        "creationtime": started_at.isoformat(),
        "language": "ru",
        "channelvars": {LINKEDID_VAR: conversation.call_id},
    }
    if not incoming:
        # Исходящий: в ``caller`` стоит внутренний номер, и он РАВЕН набранному.
        # Без этого равенства правило ``call_parties`` взяло бы второй стороной
        # собственный внутренний номер заказчика.
        channel["caller"] = {"name": "", "number": conversation.extension}

    start: dict[str, Any] = {
        "type": _CALL_START_EVENT,
        "application": "corecrm-telephony",
        "timestamp": started_at.isoformat(),
        "args": [],
        "channel": channel,
    }
    if not conversation.finished:
        return (start,)

    cause, cause_txt = (
        _CALL_CAUSES[0]
        if conversation.answered
        else _CALL_CAUSES[1 + (conversation.duration_s + len(conversation.call_id)) % 2]
    )
    end: dict[str, Any] = {
        "type": _CALL_END_EVENT,
        "application": "corecrm-telephony",
        "timestamp": ended_at.isoformat(),
        "cause": cause,
        "cause_txt": cause_txt,
        # Снимок канала у события конца — ТОТ ЖЕ, и это не копия ради экономии:
        # ``creationtime`` обязан совпасть до микросекунды, иначе длительность
        # считалась бы от другого начала.
        "channel": dict(channel),
    }
    return (start, end)


# ---------------------------------------------------------------------------
# Сделки
# ---------------------------------------------------------------------------
#
# ЧИСЛА ЭТОГО РАЗДЕЛА — ПРЕДПОСЫЛКА ПРИЁМКИ ПЛОТНОСТИ, А НЕ УКРАШЕНИЕ
# --------------------------------------------------------------------
#
# ``10-UI-SPEC § Density Acceptance`` п.1 дословно: «Сид кладёт не меньше 500
# сделок на 6 стадий, и хотя бы у одной стадии их больше окна (40). **Без этого
# пункты 2–4 меряют лучший случай.**» Поэтому распределение здесь объявлено
# ЧИСЛАМИ, а не «примерно поровну»: приёмка ссылается на эти числа, и
# «примерно» в ней непроверяемо.
#
# Шесть состояний Экрана 34 обязаны иметь материал, и каждое куплено своим
# правилом ниже:
#
#   * состояние 2 (пустая стадия)          — :data:`_DEAL_EMPTY_STAGE_INDEX`;
#   * состояние 4 («у {3} сумма не указана») — :data:`_DEAL_WITHOUT_AMOUNT_EVERY`;
#   * состояние 5 (две валюты в шапке)      — :data:`_DEAL_SECOND_CURRENCY_EVERY`;
#   * состояние 6 («на стадии с сегодня»)   — ноль в :data:`_DEAL_DAYS_ON_STAGE`;
#   * строка «дольше всех» среза «Воронка»  — 87 и 151 там же;
#   * состояние 2 Экрана 35 (``AgentFactRow``) — :data:`_DEAL_AGENT_MOVE_EVERY`.
#
# **В дайджест набора сделки НЕ входят, и это не упущение.** :func:`dataset_digest`
# считается по строкам, которые генератор ПОРОДИЛ, а сделку в базу приводит
# ПРОДУКТОВАЯ цепочка (``deal.create`` / ``deal.move_stage`` через шину) уже
# после загрузки. Тот же довод и тот же прецедент, что у :func:`call_material`,
# :func:`messenger_material` и :func:`mail_material`. Детерминизм СТРОК при этом
# не потерян — его утверждает сверка содержимого таблиц после двух прогонов
# (``tests/seed/test_determinism.py``, карта ``_READBACK`` несёт ``app.pipeline``,
# ``app.stage`` и ``app.deal``), а не тем, что строки посчитал генератор.
#
# **Моментов здесь нет намеренно:** материал несёт СМЕЩЕНИЕ в днях, а
# абсолютный ``stage_entered_at`` считает проход от ``dataset.reference_now``.
# Второе выражение точки отсчёта означало бы, что смещение можно посчитать от
# чужого «сейчас» — довод дословно тот же, что у мессенджера и у звонков.

#: Короткие имена сделок. Родовые понятия сделки в B2B-разработке ПО (``D-01``),
#: ни одного имени заказчика и ни одного его жаргона (``PLAT-05``). Слова
#: «этап», «статус», «пайплайн», «канбан», «лид», «оффер» не употребляются —
#: ``P10-30``: у предмета одно имя, и это «стадия».
_DEAL_TITLES: Final[tuple[str, ...]] = (
    "Поставка системы учёта договоров",
    "Интеграция с бухгалтерским контуром",
    "Перенос архива обращений в новое хранилище",
    "Годовое сопровождение и поддержка",
    "Доработка отчётности по филиалам",
    "Пилот на одном подразделении",
    "Расширение числа рабочих мест",
)

#: Длина ЭТАЛОННОГО длинного имени сделки, знаков.
#:
#: Восемьдесят — число ``§ Density Acceptance`` п.2, а не вкус: медиана карточки
#: (132 ± 20) меряется на профиле, где есть И короткие, И ПЕРЕНОСЯЩИЕСЯ имена, а
#: набор из одних коротких дал бы медиану, которой на контуре заказчика не
#: бывает. Соблюдение длины утверждает узел, а не этот комментарий: строка,
#: подправленная на одну букву, перестала бы быть эталонной молча.
DEAL_LONG_TITLE_CHARS: Final = 80

#: Эталонные длинные имена — ровно :data:`DEAL_LONG_TITLE_CHARS` знаков каждое.
_DEAL_LONG_TITLES: Final[tuple[str, ...]] = (
    "Внедрение системы электронного документооборота в распределённой сети подрядчика",
    "Сопровождение и развитие контура отчётности на три года с расширением до отделов",
    "Подготовка и проведение приёмочных испытаний на площадках с участием подрядчиков",
    "Замена самописного учёта обращений на готовое решение с полным переносом архивов",
)

#: Каждое ТРЕТЬЕ имя — длинное. Не каждое: набор из одних эталонных строк мерил
#: бы худший случай вместо реального, и медиана карточки уехала бы вверх целиком.
_DEAL_LONG_TITLE_EVERY: Final = 3

#: Суммы В РУБЛЯХ и СТРОКАМИ, а не ``Decimal`` и не ``float``.
#:
#: Строка — потому что ``Decimal`` строится из ТЕКСТА, а не из ``float``
#: (правило границы денег ``10-09``: из базы суммы читаются ``numeric::text`` по
#: этой же причине). Рубли, а не копейки: единица объявлена
#: ``app/deals/deal.py`` и командой ``deal.create``, и второй единицы у продукта
#: нет.
_DEAL_AMOUNTS: Final[tuple[str, ...]] = (
    "450000.00",
    "1280000.50",
    "96000.00",
    "3750000.00",
    "215000.00",
    "12500000.00",
    "780000.00",
)

#: Основная валюта контура.
DEAL_MAIN_CURRENCY: Final = "RUB"

#: Вторая валюта. Нужна СОСТОЯНИЮ 5 Экрана 34: шапка колонки печатает столько
#: сегментов, сколько валют, и конвертации нет ни одной (``P10-08``). На наборе
#: из одной валюты этот рубеж зелен у любой реализации, включая ту, которая
#: складывает всё подряд.
DEAL_SECOND_CURRENCY: Final = "EUR"

#: У каждой СЕДЬМОЙ сделки суммы НЕТ. Состояние 4 Экрана 34 («у {3} сумма не
#: указана»): без таких сделок голая сумма по одиннадцати выглядела бы как сумма
#: по четырнадцати, и третья строка шапки была бы непроверяема.
_DEAL_WITHOUT_AMOUNT_EVERY: Final = 7

#: Каждая ЧЕТВЁРТАЯ из оставшихся — во второй валюте.
#:
#: **Четыре, а НЕ пять, и это найдено ПРОГОНОМ ПРОДУКТА, а не рассуждением.**
#: Первая редакция ставила пять, и прогон ``corecrm seed --profile large`` дал::
#:
#:     Первый контакт         112, EUR 96
#:     Выявление потребности  112, EUR  0
#:     Предложение            112, EUR  0
#:     Переговоры             112, EUR  0
#:     Оплата                 112, EUR  0
#:
#: Причина арифметическая: целевых стадий ПЯТЬ (шесть минус пустая), стадия
#: берётся как ``ordinal % 5``, и признак ``ordinal % 5 == 0`` совпадает с
#: «стадия нулевая» ТОЖДЕСТВЕННО. Вся вторая валюта собралась в одной колонке,
#: то есть состояние 5 Экрана 34 («сегментов столько, сколько валют») было бы
#: наблюдаемо ровно на одной колонке из пяти — а приёмка плотности мерит доску.
#:
#: Условие, которое обязано держаться: **модуль взаимно прост с числом целевых
#: стадий**. Четыре и пять взаимно просты, семь и пять — тоже, поэтому оба
#: признака встречаются и порознь, и вместе; первый сильнее — сделка без суммы
#: валюты не имеет вовсе (``deal_amount_has_currency_ck``). Условие стережёт
#: узел, а не этот комментарий: список целевых стадий изменится раньше, чем о
#: нём вспомнят.
_DEAL_SECOND_CURRENCY_EVERY: Final = 4

#: Сколько дней сделка стоит на своей стадии, цикл.
#:
#: Ноль обязателен — состояние 6 («на стадии с сегодня»), и «ноль дней» продукт
#: печатает СЛОВОМ, а не цифрой (``P10-06``). 87 и 151 обязательны — строка
#: «дольше всех» среза «Воронка» на наборе, где все сделки ровесники, не
#: различает ничего.
#:
#: **Отсчёт идёт от** ``dataset.reference_now``, **а доска считает дни от
#: ``now()`` базы** (``queries/deals.py``: ``now()::date -
#: stage_entered_at::date``). На контуре, засеянном с умолчанием
#: ``DEFAULT_REFERENCE_NOW``, «сегодня» превращается в возраст этого умолчания —
#: ровно как «последнее касание вчера» у карточки клиента с фазы 2. Ноль на
#: доске даёт единственная команда: ``corecrm seed --reference-now <сегодня>``.
#: Это свойство СИДА целиком, а не сделок: инвариант «все метки производны от
#: ``reference_now``» объявлен модулем, и отменять его ради одной колонки
#: значило бы завести второй источник «сейчас».
_DEAL_DAYS_ON_STAGE: Final[tuple[int, ...]] = (0, 2, 6, 13, 27, 44, 87, 151)

#: Индекс стадии, которая остаётся ПУСТОЙ, — состояние 2 Экрана 34.
#:
#: Четвёртая по счёту (нумерация с нуля), то есть НЕ первая и НЕ последняя: у
#: первой сделки появляются по построению (``deal.create`` кладёт на первую
#: живую стадию), а пустая последняя читалась бы как «до конца ещё никто не
#: дошёл» — то есть как свойство воронки, а не как пустая колонка.
_DEAL_EMPTY_STAGE_INDEX: Final = 4

#: Каждый ДЕВЯТЫЙ перенос делает АГЕНТ — со ссылкой на наблюдённый факт.
#:
#: Не каждый: ``P10-13`` запрещает пометку «двигал агент» на карточке доски
#: именно потому, что провенанс на каждой карточке обесценивает себя; набор, где
#: агент двигал ВСЁ, противоречил бы разделу труда «пороговое здесь, полное там».
#: Девять и восемь (длина цикла дней) взаимно просты, поэтому перенос агента
#: попадает на разные сроки стояния, а не на один.
_DEAL_AGENT_MOVE_EVERY: Final = 9

#: Потолок агентских переносов во ВСЁМ материале.
#:
#: **Число берётся ИЗ ПРОДУКТА, и это замер, а не осторожность.** Седьмой
#: потолок политики (``MAX_ACTIONS_PER_HOUR``, «Действий в час — не больше 40»,
#: ``06-UI-SPEC``) считается запросом к ``app.action_log`` за скользящий час, а
#: журнал сид НЕ убирает и убирать не может (``D-15``). Первая редакция
#: материала объявляла каждый девятый перенос агентским БЕЗ потолка — на
#: профиле ``large`` это 50 переносов при потолке 40, — и прогон упал::
#:
#:     corecrm.app.policy.PolicyDenied: deal.move_stage:
#:     потолок действий агента за час исчерпан
#:
#: Отказ пришёл не из-за большого профиля: он пришёл на МАЛОМ, после того как
#: сид прогнали подряд несколько раз (замер: 40 строк ``outcome='ok'`` за час у
#: одного тенанта). То есть предел тратится ИСТОРИЕЙ КОНТУРА, а не одним
#: прогоном.
#:
#: Половина потолка, а не весь: два прогона подряд обязаны уложиться в окно,
#: иначе узел детерминизма («два прогона дают один дайджест») краснел бы на
#: втором прогоне и краснел бы недетерминированно — по часам, а не по данным.
DEAL_AGENT_MOVES_MAX: Final = MAX_ACTIONS_PER_HOUR // 2

#: На сколько дней сделка заведена РАНЬШЕ, чем зашла на текущую стадию, цикл.
#:
#: Нужно ровно затем, чтобы в ленте клиента две строки одной сделки («Сделка
#: заведена» и «Стадия изменена») не пришлись на ОДИН момент: лента
#: упорядочена по ``occurred_at``, и при совпадении порядок пары определялся бы
#: тай-брейком, а не событиями. У сделки, оставшейся на первой стадии, возраст
#: равен сроку стояния по построению: ``deal.create`` ставит ``created_at`` и
#: ``stage_entered_at`` ОДНИМ ``now()`` в одном операторе, и разводить их
#: значило бы сочинить перенос, которого не было.
_DEAL_AGE_LEAD_DAYS: Final[tuple[int, ...]] = (19, 38, 71, 124)


@dataclass(frozen=True, slots=True)
class DealSeed:
    """Одна будущая сделка: чем её завести и куда перенести.

    **Строкой таблицы это НЕ является**, и отличие от :class:`ClientRow` здесь
    содержательное, а не стилистическое: ``app.deal`` заполняет команда
    ``deal.create`` (идентификатор воронки и стадии она читает из базы сама), а
    стадию меняет ``deal.move_stage``. Материал называет НАМЕРЕНИЕ — «эта
    сделка стоит на четвёртой стадии двадцать семь дней», — а как оно
    выражается строкой, знает продукт. Та же форма, что у
    :class:`CallConversation` и :class:`MessengerSession`.
    """

    #: Натуральный ключ клиента-носителя.
    client_key: str

    #: Порядковый номер сделки во всём наборе. Из него производны и
    #: идентификатор, и каждое правило раскладки — то есть добавление клиента
    #: не сдвигает значений у существующих сделок только при ФИКСИРОВАННОМ
    #: порядке ключей, и это ровно то свойство, которое property-узел проверяет
    #: перестановкой.
    ordinal: int

    #: Идентификатор сделки. Производный (``uuid5``), а не ``uuid4``: два
    #: прогона сида обязаны дать одну и ту же строку в ``app.deal.id`` — её
    #: сверяет карта ``_READBACK``.
    deal_id: UUID

    title: str

    #: Сумма В РУБЛЯХ строкой либо ``None``. ``None`` — состояние 4 Экрана 34.
    amount: str | None

    #: Код валюты либо ``None``. ``None`` ровно тогда, когда нет суммы:
    #: пара проверяется и командой, и ``CHECK``-ограничением ревизии ``0036``.
    currency: str | None

    #: Индекс целевой стадии в порядке ``position``. Ноль означает «остаётся
    #: там, куда её положила ``deal.create``», то есть переноса не будет вовсе.
    stage_index: int

    #: Сколько дней сделка стоит на целевой стадии, от ``reference_now``.
    days_on_stage: int

    #: Сколько дней назад сделка ЗАВЕДЕНА, от ``reference_now``. Не меньше
    #: :attr:`days_on_stage`: зайти на стадию раньше собственного заведения
    #: сделка не может, и обратный порядок в ленте читался бы как дефект данных.
    created_days_before: int

    #: Делает ли перенос АГЕНТ. У агента ссылка на факт ОБЯЗАТЕЛЬНА
    #: (``D-10-12``, ``Meta.agent_required``), поэтому истина здесь возможна
    #: только вместе с непустым :attr:`span_id`.
    by_agent: bool

    #: Фрагмент наблюдённой истории ЭТОГО клиента — основание переноса.
    #: ``None`` у человеческих переносов: человек сам себе факт, его личность и
    #: образы строки уже лежат в ``action_log`` и ``audit.change_log``.
    span_id: UUID | None


def deal_hosts(profile: Profile) -> tuple[str, ...]:
    """Ключи клиентов, у которых есть сделки.

    Берутся с НАЧАЛА канонического порядка, а не с конца и не вразбивку: у
    сделок нет инварианта «носитель не пересекается с якорями» — в отличие от
    эталонного юрлица (:func:`long_name_host`), где пересечение тихо испортило
    бы данные соседнего теста. Здесь пересечение желательно: якорный клиент со
    сделками — это ровно та карточка, на которой в браузере видно и историю, и
    блок сделок сразу.
    """
    _validate_profile(profile)
    return client_keys(profile)[: profile.deal_clients]


def _deal_target_stages() -> tuple[int, ...]:
    """Индексы стадий, на которые сделки попадают. Пустая исключена.

    Состав воронки берётся из ПРОДУКТА — по ДЛИНЕ
    :data:`~corecrm.app.deals.stages.DEFAULT_STAGE_NAMES`. Самих названий сид не
    знает и знать не должен: их заводит ``corecrm pipeline init``, и второй
    список имён разошёлся бы с первым молча. Отсутствие названий в пакете сида
    утверждает гейт ``tests/boundary/test_seed_deal_path.py``.
    """
    return tuple(
        index for index in range(len(DEFAULT_STAGE_NAMES)) if index != _DEAL_EMPTY_STAGE_INDEX
    )


def deal_material(dataset: Dataset) -> tuple[DealSeed, ...]:
    """Материал сделок в порядке ключей клиентов.

    Раскладка по стадиям — по ОСТАТКУ порядкового номера на числе целевых
    стадий, а не случайная: приёмка плотности ссылается на числа, и случайная
    раскладка означала бы, что «у одной стадии больше сорока» верно с некоторой
    вероятностью.

    Ссылка на факт для переноса агентом берётся из НАБЛЮДЁННЫХ фрагментов
    ЭТОГО клиента и берётся детерминированно — сортировкой по ``(source_id,
    ord)``, а не позицией в кортеже набора: порядок кортежа задан порядком
    генерации, который property-узел перестанавливает.

    **Клиент без единого наблюдённого фрагмента переноса агентом не получает**,
    и это не молчаливый пропуск: число агентских переносов объявлено отчётом
    прохода и проверяется узлом. Выдуманный ``span_id`` команда отвергла бы
    (``deal_move_stage._SPAN_SQL`` требует принадлежности истории клиента), и
    узнать это надо здесь, а не в браузере.
    """
    master = dataset.master_seed
    clients_by_key = {row.natural_key: row for row in dataset.clients}
    spans_by_client: dict[UUID, list[SpanRow]] = {}
    for span in dataset.spans:
        if span.subject_id is None or span.record_class != "observed":
            continue
        spans_by_client.setdefault(span.subject_id, []).append(span)
    for rows in spans_by_client.values():
        rows.sort(key=lambda row: (str(row.source_id), row.ord))

    targets = _deal_target_stages()
    deals: list[DealSeed] = []
    agent_moves = 0
    for host_index, client_key in enumerate(deal_hosts(dataset.profile)):
        client = clients_by_key[client_key]
        facts = spans_by_client.get(client.id, [])
        for index in range(dataset.profile.deals_per_client):
            ordinal = host_index * dataset.profile.deals_per_client + index
            without_amount = ordinal % _DEAL_WITHOUT_AMOUNT_EVERY == _DEAL_WITHOUT_AMOUNT_EVERY - 1
            second_currency = ordinal % _DEAL_SECOND_CURRENCY_EVERY == 0
            stage_index = targets[ordinal % len(targets)]
            by_agent = (
                stage_index != 0
                and bool(facts)
                and agent_moves < DEAL_AGENT_MOVES_MAX
                and ordinal % _DEAL_AGENT_MOVE_EVERY == _DEAL_AGENT_MOVE_EVERY - 1
            )
            agent_moves += int(by_agent)
            days_on_stage = _DEAL_DAYS_ON_STAGE[ordinal % len(_DEAL_DAYS_ON_STAGE)]
            title = (
                _DEAL_LONG_TITLES[ordinal % len(_DEAL_LONG_TITLES)]
                if ordinal % _DEAL_LONG_TITLE_EVERY == 0
                else _DEAL_TITLES[ordinal % len(_DEAL_TITLES)]
            )
            deals.append(
                DealSeed(
                    client_key=client_key,
                    ordinal=ordinal,
                    deal_id=id_for("deal", f"{client_key}/deal-{index}", master=master),
                    title=title,
                    amount=None if without_amount else _DEAL_AMOUNTS[ordinal % len(_DEAL_AMOUNTS)],
                    currency=(
                        None
                        if without_amount
                        else (DEAL_SECOND_CURRENCY if second_currency else DEAL_MAIN_CURRENCY)
                    ),
                    stage_index=stage_index,
                    days_on_stage=days_on_stage,
                    created_days_before=(
                        days_on_stage
                        if stage_index == 0
                        else days_on_stage + _DEAL_AGE_LEAD_DAYS[ordinal % len(_DEAL_AGE_LEAD_DAYS)]
                    ),
                    by_agent=by_agent,
                    span_id=facts[ordinal % len(facts)].id if by_agent else None,
                )
            )
    return tuple(deals)


# ---------------------------------------------------------------------------
# Дайджест набора
# ---------------------------------------------------------------------------

#: Порядок таблиц в канонической сериализации. Список закрытый: таблица,
#: появившаяся в сиде и забытая здесь, не попала бы в дайджест — то есть
#: изменилась бы молча, ровно вопреки DATA-02.
_DIGEST_TABLES: Final[tuple[str, ...]] = (
    "tenant",
    "roles",
    "role_capabilities",
    # Дефолтная ревизия политики (план 06-07). В дайджесте ОБЯЗАНА быть: сеемая
    # таблица вне него менялась бы молча, ровно вопреки DATA-02 — и молча
    # менялся бы именно тот рубеж, который фаза объявила названным.
    "agent_policies",
    "users",
    "mailboxes",
    "noise_rules",
    # Конфиг мессенджерного канала (ревизия 0026, ПИШЕТСЯ с плана 07-18). В
    # дайджесте ОБЯЗАН быть по тому же доводу, по которому в нём ящик: сеемая
    # таблица вне дайджеста менялась бы молча, ровно вопреки DATA-02 — и молча
    # менялось бы «включён ли канал», то есть единственное, что отличает
    # работающий контур от контура, навсегда отдающего `not_configured`.
    "messenger_channels",
    # Конфиг ТЕЛЕФОНИИ (ревизия 0031, ПИШЕТСЯ с плана 09-21). В дайджесте
    # ОБЯЗАН быть по тому же доводу, по которому в нём ящик и канал мессенджера:
    # сеемая таблица вне дайджеста менялась бы молча, ровно вопреки DATA-02 — и
    # молча менялся бы СРОК ХРАНЕНИЯ записей, то есть единственное, по чему
    # продукт решает, когда удалить персональные данные (152-ФЗ).
    #
    # **Сами ЗВОНКИ сюда не входят и входить не должны** — тот же довод, что у
    # сессий и писем: их в базу приводит продуктовая цепочка, а не генератор.
    # Дайджест считает то, что произвёл ГЕНЕРАТОР; что легло в базу, сверяет
    # карта `_READBACK` узла детерминизма. Это два разных прибора, и подмена
    # одного другим и была бы дефектом.
    "telephony_configs",
    "clients",
    "contacts",
    "identities",
    "interactions",
    "notes",
    "history_events",
    "spans",
)


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def _rows(dataset: Dataset, table: str) -> list[dict[str, Any]]:
    rows: list[Any] = [dataset.tenant] if table == "tenant" else list(getattr(dataset, table))
    return sorted(
        ({key: _plain(item) for key, item in asdict(row).items()} for row in rows),
        key=lambda row: json.dumps(row, ensure_ascii=False, sort_keys=True),
    )


def dataset_digest(dataset: Dataset) -> str:
    """``sha256`` канонической сериализации всего набора.

    Сортировка — по содержанию строки, а не по порядку вставки: дайджест обязан
    совпадать у двух прогонов, сгенерировавших одно и то же в разном порядке.
    Пароли учёток входят: они детерминированы и внутри хеша ничего не раскрывают.
    Хеши паролей не входят и не могут: argon2 солится случайно.
    """
    payload = {table: _rows(dataset, table) for table in _DIGEST_TABLES}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def generated_block(dataset: Dataset) -> dict[str, Any]:
    """Блок ``generated`` манифеста — паспорт прогона.

    ``faker_version`` здесь обязателен и не является украшением: Faker не
    гарантирует стабильность вывода при одном сиде между версиями, поэтому
    эталонный набор фазы 2 без записанной версии генератора неинтерпретируем
    (Pitfall 2).
    """
    return {
        "master_seed": dataset.master_seed,
        "profile": dataset.profile.name,
        "reference_now": dataset.reference_now.isoformat(),
        "generator_version": GENERATOR_VERSION,
        "faker_version": faker.VERSION,
        "chunker_version": CHUNKER_VERSION,
        "dataset_digest": dataset_digest(dataset),
    }
