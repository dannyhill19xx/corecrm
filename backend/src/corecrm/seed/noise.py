"""Четыре вида шума и именованные якоря — содержание сида, а не его форма.

Модуль знает только про **текст**: тему письма, абзацы, дату относительно точки
отсчёта и то, какой абзац несёт авторитетную цитату. Строк базы данных он не
строит — это делает :mod:`corecrm.seed.generator`. Разделение не косметическое:
шум описывается фразами, а не колонками, и смешивать эти два словаря значило бы
получить модуль, который правят и когда меняется текст, и когда меняется схема.

**Четыре вида шума обязательны все (D-04).** Каждый проверяет свою способность
будущего поиска, и выкинуть любой — значит перестать проверять соответствующее
свойство:

1. **один факт разными словами** — то же обещание в двух письмах разными
   формулировками. Проверяет, что поиск берёт по смыслу, а не по совпадению слов;
2. **противоречия во времени** — договорились на дату, потом перенесли. Проверяет,
   что ответ строится по актуальному, а не по первому найденному;
3. **мусор переписки** — автоответы, рассылки, подписи, цитирование всего треда в
   каждом ответе. Ровно то, что ломает чанкинг;
4. **несколько лиц и дубли** — один человек с двух почт, двое с общего ящика,
   похожие названия компаний. Готовит почву для identity resolution в фазе 3.

**Именованные якоря (D-03) получают стабильный идентификатор из своей природы,**
а не из порядкового номера: ``A-PROMISE-12M-0003`` — это «якорь про обещание
годовой давности на четвёртом якорном клиенте», и он остаётся тем же, сколько бы
клиентов ни добавилось до или после.

Домен — B2B-разработка ПО (D-01): сделки на месяцы, ТЗ и КП, этапы, переписка о
сроках и договорённостях. Ни одна строка здесь не называет конкретную компанию:
названия организаций порождает Faker в рантайме, а PLAT-05 сканирует именно
литералы этого файла.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from faker import Faker

from corecrm.domain.ru_dates import human_date

__all__ = [
    "NOISE_KINDS",
    "PINNED_LONG_COMPANY",
    "AnchorDraft",
    "IdentityQuirk",
    "Message",
    "SourceRef",
    "anchor_messages",
    "documents",
    "duplicate_identity_letters",
    "human_date",
    "identity_quirk",
    "mailbox_junk",
    "plain_letters",
    "topic",
    "twin_key",
]

#: Четыре вида шума. Множество закрытое: тест бюджета шума сверяет его на
#: точное равенство, поэтому «добавили пятый и забыли проверить» невозможно.
NOISE_KINDS: Final[tuple[str, ...]] = (
    "same_fact_reworded",
    "contradiction_over_time",
    "mailbox_junk",
    "duplicate_identities",
)

#: Вид якоря → префикс его идентификатора.
_ANCHOR_PREFIX: Final[dict[str, str]] = {
    "promise_one_year_ago": "A-PROMISE-12M",
    "price_change": "A-PRICE",
    "contact_change": "A-CONTACT",
    "unanswerable": "A-UNANSWERABLE",
}


@dataclass(frozen=True, slots=True)
class Message:
    """Письмо или документ до того, как стало строкой ``public.interaction``."""

    #: Натуральный ключ в пределах клиента. Из него производны идентификатор
    #: записи и идентификаторы её фрагментов.
    key: str

    #: Вид шума или пустая строка у обычной переписки.
    noise: str

    #: ``email`` или ``document``.
    channel: str

    #: ``in`` | ``out`` | ``internal``.
    direction: str

    #: На сколько дней раньше точки отсчёта произошло. Все даты сида производны
    #: от ``reference_now``, системных часов в генераторе нет (Pitfall 3).
    days_before: int

    subject: str

    #: Абзацы тела. Каждый становится отдельным фрагментом ``content_span``.
    paragraphs: tuple[str, ...]

    #: Индекс контактного лица клиента, с которым связано сообщение.
    contact_slot: int

    #: Номер страницы первого абзаца — только у документов. У писем ``None``.
    first_page: int | None = None


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Ссылка на абзац сообщения. Разрешается в ``span_id`` генератором."""

    message_key: str
    ord: int
    why: str = ""


@dataclass(frozen=True, slots=True)
class AnchorDraft:
    """Якорь до того, как получил идентификаторы фрагментов.

    ``quote`` авторитетна, ``span_id`` — best-effort: фаза 1 не запускает
    настоящий чанкер, и если чанкер фазы 2 порежет иначе, матч по подстроке
    переживёт это, а идентификатор — нет.
    """

    id: str
    kind: str
    question_ru: str
    answer_text: str
    answer_normalized: dict[str, str]
    sources: tuple[SourceRef, ...]

    #: Похож на ответ и ЗАВЕДОМО НЕВЕРЕН — ссылка на него провал (``D-21``).
    distractors: tuple[SourceRef, ...] = ()

    #: Тот же факт другими словами и с ТОЙ ЖЕ датой: ссылка верна, просто
    #: лексического совпадения меньше. Отдельный класс, потому что слитый с
    #: дистракторами он заставлял два узла приёмки спорить на одном маркере.
    paraphrases: tuple[SourceRef, ...] = ()

    tags: tuple[str, ...] = ()
    unanswerable: bool = False


@dataclass(frozen=True, slots=True)
class IdentityQuirk:
    """План дублей личностей для одного клиента (вид шума 4).

    Ни одно поле не является обязательным: клиент без дублей — это нормальный
    клиент, а не дефект. Бюджет задаёт профиль.
    """

    #: Контактное лицо, у которого будет ВТОРАЯ почта (тот же человек, два ящика).
    second_email_for: int | None = None

    #: Два контактных лица, сидящих на ОБЩЕМ ящике.
    shared_mailbox_for: tuple[int, int] | None = None

    #: Юрлицо клиента строится от «ядра» соседа — похожее название.
    similar_name_twin: bool = False

    #: Пояснения для теста бюджета шума.
    marks: tuple[str, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Словарь домена. Только родовые понятия B2B-разработки ПО, никаких заказчиков.
# ---------------------------------------------------------------------------

_STAGES: Final[tuple[str, ...]] = (
    "первого этапа",
    "второго этапа",
    "третьего этапа",
    "этапа интеграции",
    "этапа миграции данных",
    "этапа нагрузочного тестирования",
)

_TOPICS: Final[tuple[str, ...]] = (
    "сроки приёмки",
    "состав работ",
    "доступы к тестовому контуру",
    "план релиза",
    "перенос демонстрации",
    "замечания по демонстрации",
    "объём доработок",
    "порядок оплаты",
    "график поставки",
    "результаты нагрузочного прогона",
)

_OPENERS: Final[tuple[str, ...]] = (
    "Добрый день!",
    "Здравствуйте!",
    "Добрый день, коллеги.",
    "Здравствуйте, спасибо за оперативный ответ.",
)

_BODIES: Final[tuple[str, ...]] = (
    "Мы закрыли замечания из протокола демонстрации и выложили сборку на тестовый контур.",
    "Просим подтвердить состав работ, чтобы мы поставили задачи в спринт.",
    "По итогам обсуждения объём доработок вырос: добавляется выгрузка и права по подразделениям.",
    "Команда закончила миграцию справочников, остались документы за прошлый год.",
    "Нагрузочный прогон показал деградацию на выгрузке отчёта, разбираемся с индексами.",
    "Доступы к тестовому контуру выданы, реквизиты придут отдельным письмом от администратора.",
    "Мы подготовили приложение к договору с уточнённым перечнем работ.",
    "Со стороны разработки блокеров нет, ждём подтверждения от вашей службы безопасности.",
    "Демонстрацию готовы провести на следующей неделе, ориентируемся на вторник или среду.",
    "Правки по форме отчёта внесены, просим посмотреть и подтвердить.",
)

_CLOSERS: Final[tuple[str, ...]] = (
    "Если ничего не смущает, зафиксируем это в протоколе.",
    "Подтвердите, пожалуйста, и мы поставим задачу в работу.",
    "Готовы обсудить голосом, если так будет быстрее.",
    "Отдельно уточните, кто со стороны заказчика подписывает акт.",
)

_SIGNATURE: Final = (
    "--\nС уважением,\n{name}\n{role}\nотдел развития\nтел. {phone}\n"
    "Данное сообщение и любые вложения к нему предназначены исключительно для адресата "
    "и могут содержать конфиденциальные сведения."
)

_AUTOREPLY: Final = (
    "Автоответ: я в отпуске до {date}. По срочным вопросам обращайтесь к коллегам "
    "по общему адресу отдела. Письмо прочитано не будет."
)

_NEWSLETTER: Final = (
    "Дайджест отрасли: подборка материалов о практике внедрения корпоративных систем. "
    "Чтобы отписаться от рассылки, воспользуйтесь ссылкой внизу письма."
)

_DELIVERY_NOTICE: Final = (
    "Уведомление о доставке: сообщение доставлено получателю. Это служебное письмо, "
    "отвечать на него не нужно."
)

_CONTACT_ROLES: Final[tuple[str, ...]] = (
    "руководитель проекта",
    "технический специалист",
    "закупки",
    "главный бухгалтер",
    "руководитель подразделения",
)

_LEGAL_FORMS: Final[tuple[str, ...]] = ("ООО", "АО", "ПАО", "ЗАО")

_CORE_HEADS: Final[tuple[str, ...]] = (
    "Производственное объединение",
    "Торговый дом",
    "Инженерный центр",
    "Проектное бюро",
    "Научно-производственная компания",
    "Транспортная компания",
)

_CORE_TAILS: Final[tuple[str, ...]] = (
    "Северный Стандарт",
    "Верхняя Волга",
    "Полярный Круг",
    "Каменный Пояс",
    "Ясная Поляна",
    "Синий Меридиан",
    "Дальний Порт",
    "Красная Горка",
    "Белая Скала",
    "Новый Причал",
    "Заречный Ключ",
    "Сосновый Бор",
)


#: Эталонное юрлицо: форма, голова, хвост. Ровно эта строка названа в
#: ``01-UI-SPEC.md`` § 0.2 («Обрезка как приём») эталоном делового юрлица, и
#: ровно на ней § Spacing Scale задаёт ВТОРУЮ ветку высоты строки списка — 84px,
#: «когда название переносится». Без гарантированного носителя обе ветки
#: контракта не исполняются вовсе, а не «иногда»: 6 голов × 12 хвостов дают 72
#: комбинации, и на малом профиле нужная не выпадала ни разу.
#:
#: **Полная форма, а не аббревиатура, здесь несущая.** Измерено:
#: аббревиатурная запись (``ООО «…»``) даёт 52 знака и помещается в одну строку
#: на любой из проверяемых ширин — ветка переноса снова осталась бы без
#: покрытия. Полная форма даёт 89 знаков и на 1100px переносится.
#:
#: **В ``_LEGAL_FORMS`` эта форма НЕ добавляется.** Случайное выпадение полной
#: формы у другого клиента сделало бы носителя неединственным, а браузерная
#: спека берёт первый совпавший узел DOM: второй носитель сделал бы проверку
#: высоты недетерминированной.
PINNED_LONG_COMPANY: Final[tuple[str, str, str]] = (
    "Общество с ограниченной ответственностью",
    "Производственное объединение",
    "Северный Стандарт",
)


def twin_key(client_key: str, keys: tuple[str, ...]) -> str:
    """Ключ клиента, у которого «занимается» ядро названия (вид шума 4).

    Вычисляется из самого ключа и полного списка ключей профиля, а не из позиции
    в цикле: перестановка порядка генерации не меняет ни одной пары.
    """
    index = keys.index(client_key)
    return keys[index - 1] if index else keys[-1]


def company_core(fake: Faker) -> tuple[str, str]:
    """«Ядро» названия компании: голова и хвост. Оба из закрытых списков.

    Faker сам по себе даёт названия вида «ЗАО „Иванов и Петров“», по которым
    трудно отличить «похожие названия» от «разных названий», — а именно это и
    проверяет четвёртый вид шума. Поэтому ядро берётся из своего списка, а
    Faker решает, какое именно.
    """
    return fake.random_element(_CORE_HEADS), fake.random_element(_CORE_TAILS)


def legal_form(fake: Faker) -> str:
    return str(fake.random_element(_LEGAL_FORMS))


def contact_role(fake: Faker, slot: int) -> str:
    """Роль контактного лица. Первые две — всегда проектные (D-06)."""
    if slot < 2:
        return _CONTACT_ROLES[slot]
    return str(fake.random_element(_CONTACT_ROLES[2:]))


def topic(fake: Faker) -> str:
    """Тема обсуждения из словаря домена.

    Публичная функция, а не чтение приватного списка снаружи: словарь домена
    живёт в одном месте, и генератор заметок обязан брать его отсюда, а не
    заводить свой второй.
    """
    return str(fake.random_element(_TOPICS))


def identity_quirk(
    fake: Faker, *, contacts: int, enabled: bool, force_shared_mailbox: bool = False
) -> IdentityQuirk:
    """План дублей личностей для клиента (вид шума 4).

    Три подвида кладутся вместе намеренно: identity resolution фазы 3 ломается
    не на каждом из них по отдельности, а на их сочетании в одном контуре.

    **``force_shared_mailbox`` не является настройкой — он закрывает дефект
    бюджета.** Общий ящик отдела раньше выпадал монеткой, и на малом профиле
    (три клиента с дублями) он честно выпал ноль раз: D-04 называет «двое с
    общего ящика» обязательным подвидом, а набор его не содержал — при том, что
    формально «дубли личностей» в нём были. Ровно тот случай, когда шум есть, а
    проверяемое свойство исчезло молча. Теперь у первого клиента с дублями ящик
    есть всегда, у остальных — как выпадет.
    """
    if not enabled or contacts < 2:
        return IdentityQuirk()
    shared = force_shared_mailbox or fake.pybool()
    return IdentityQuirk(
        second_email_for=0,
        shared_mailbox_for=(0, 1) if shared else None,
        similar_name_twin=True,
        marks=("second_email", "similar_company_name"),
    )


# ---------------------------------------------------------------------------
# Обычная переписка и документы
# ---------------------------------------------------------------------------


def _letter_paragraphs(fake: Faker, *, quoted_thread: bool) -> tuple[str, ...]:
    opener = str(fake.random_element(_OPENERS))
    body = str(fake.random_element(_BODIES))
    closer = str(fake.random_element(_CLOSERS))
    paragraphs = [f"{opener} {body}", closer]
    if quoted_thread:
        paragraphs.append(
            "> "
            + "\n> ".join(str(fake.random_element(_BODIES)) for _ in range(fake.random_int(2, 4)))
        )
    paragraphs.append(
        _SIGNATURE.format(
            name=fake.name(), role=fake.random_element(_CONTACT_ROLES), phone=fake.phone_number()
        )
    )
    return tuple(paragraphs)


def plain_letters(
    fake: Faker, *, client_key: str, count: int, contacts: int
) -> tuple[Message, ...]:
    """Обычная переписка о сроках и договорённостях, размазанная на три года."""
    letters: list[Message] = []
    for index in range(count):
        topic = str(fake.random_element(_TOPICS))
        stage = str(fake.random_element(_STAGES))
        # Дни распределены по всей глубине, а не сгруппированы у края: якорь
        # «год назад» обязан оказаться в середине окна, а не на его границе.
        days = fake.random_int(35, 1080)
        letters.append(
            Message(
                key=f"letter-{index:03d}",
                noise="",
                channel="email",
                direction="in" if index % 2 else "out",
                days_before=days,
                subject=f"{topic.capitalize()} {stage}",
                paragraphs=_letter_paragraphs(fake, quoted_thread=index % 5 == 4),
                contact_slot=index % max(contacts, 1),
            )
        )
    return tuple(letters)


def documents(fake: Faker, *, client_key: str, count: int, contacts: int) -> tuple[Message, ...]:
    """ТЗ, КП и протоколы. Разбор файлов приезжает в фазе 8 — здесь текст.

    Документ представлен как ``interaction(channel='document')`` с прикреплёнными
    фрагментами, несущими номер страницы: колонка ``page`` в ``content_span``
    объявлена ревизией 0003 именно под этот случай, и заполнить её надо здесь,
    иначе она останется непроверенной до фазы 8.
    """
    kinds = (
        ("Техническое задание", "ТЗ описывает объём работ {stage} и порядок приёмки."),
        ("Коммерческое предложение", "КП фиксирует стоимость работ {stage} и срок действия цены."),
        ("Протокол встречи", "Протокол фиксирует договорённости по теме «{topic}»."),
    )
    out: list[Message] = []
    for index in range(count):
        title, lead = kinds[index % len(kinds)]
        stage = str(fake.random_element(_STAGES))
        topic = str(fake.random_element(_TOPICS))
        paragraphs = (
            lead.format(stage=stage, topic=topic),
            "Работы выполняются поэтапно. Приёмка каждого этапа оформляется актом, "
            "замечания фиксируются в протоколе и устраняются в согласованный срок.",
            "Стоимость часа работы специалиста и состав команды приведены в приложении. "
            "Изменение состава команды согласуется письменно.",
            "Гарантийный период составляет три месяца с даты подписания акта. "
            "Обращения принимаются через общий адрес поддержки.",
        )
        out.append(
            Message(
                key=f"doc-{index:03d}",
                noise="",
                channel="document",
                direction="internal",
                days_before=fake.random_int(60, 1050),
                subject=f"{title} — {stage}",
                paragraphs=paragraphs,
                contact_slot=index % max(contacts, 1),
                first_page=1,
            )
        )
    return tuple(out)


# ---------------------------------------------------------------------------
# Вид 3: мусор переписки
# ---------------------------------------------------------------------------


def mailbox_junk(
    fake: Faker, *, client_key: str, count: int, contacts: int, reference_now: datetime
) -> tuple[Message, ...]:
    """Автоответы, рассылки, уведомления о доставке и цитирование всего треда.

    Ровно то, что ломает чанкинг: полезного текста в этих письмах нет, а объём
    сопоставим с содержательными. Помечены видом шума, чтобы фаза 2 могла
    измерить, насколько они портят выдачу.

    ``reference_now`` нужен здесь ради ОДНОЙ строки — даты возвращения из отпуска
    в автоответе. Провайдеры времени самого Faker (``date``, ``date_between``,
    ``past_date`` и вся их родня) берут верхнюю границу диапазона из системных
    часов, и сид, прогнанный дважды с интервалом в минуту, даёт разные значения
    при одном сиде. Это тот же Pitfall 3, приехавший через библиотеку, а не
    через наш код, — поэтому AST-скан запрещает их имена, а дата считается от
    точки отсчёта.
    """
    junk: list[Message] = []
    for index in range(count):
        variant = index % 4
        paragraphs: tuple[str, ...]
        days_before = fake.random_int(30, 1075)
        if variant == 0:
            subject = "Автоответ: отсутствие в офисе"
            back_at = reference_now - timedelta(days=days_before - fake.random_int(3, 10))
            paragraphs = (_AUTOREPLY.format(date=back_at.strftime("%d.%m.%Y")),)
        elif variant == 1:
            subject = "Дайджест отрасли"
            paragraphs = (_NEWSLETTER, "Вы получили это письмо, потому что подписаны на рассылку.")
        elif variant == 2:
            subject = "Уведомление о доставке"
            paragraphs = (_DELIVERY_NOTICE,)
        else:
            subject = "Re: Re: Re: " + str(fake.random_element(_TOPICS))
            quoted = "\n> ".join(
                str(fake.random_element(_BODIES)) for _ in range(fake.random_int(4, 7))
            )
            paragraphs = ("Спасибо, принято.", f"> {quoted}")
        junk.append(
            Message(
                key=f"junk-{index:03d}",
                noise="mailbox_junk",
                channel="email",
                direction="in",
                days_before=days_before,
                subject=subject,
                paragraphs=paragraphs,
                contact_slot=index % max(contacts, 1),
            )
        )
    return tuple(junk)


# ---------------------------------------------------------------------------
# Вид 4: дубли личностей — письма с «того же человека, но другой почты»
# ---------------------------------------------------------------------------


def duplicate_identity_letters(
    fake: Faker, *, client_key: str, quirk: IdentityQuirk
) -> tuple[Message, ...]:
    """Письма, приходящие со второго ящика того же человека и с общего ящика."""
    if quirk.second_email_for is None:
        return ()
    letters = [
        Message(
            key="dup-personal",
            noise="duplicate_identities",
            channel="email",
            direction="in",
            days_before=fake.random_int(120, 900),
            subject="Пересылаю с личной почты",
            paragraphs=(
                "Пишу со второго ящика — рабочая почта временно недоступна. "
                "Это тот же человек, ответ можно слать на любой из адресов.",
                str(fake.random_element(_BODIES)),
            ),
            contact_slot=quirk.second_email_for,
        )
    ]
    if quirk.shared_mailbox_for is not None:
        first, second = quirk.shared_mailbox_for
        letters.append(
            Message(
                key="dup-shared",
                noise="duplicate_identities",
                channel="email",
                direction="in",
                days_before=fake.random_int(90, 800),
                subject="С общего ящика отдела",
                paragraphs=(
                    "С этого адреса пишут двое: вопросы по срокам — от проектной роли, "
                    "вопросы по документам — от закупок. Подпись внизу говорит, кто именно.",
                    str(fake.random_element(_BODIES)),
                ),
                contact_slot=second if fake.pybool() else first,
            )
        )
    return tuple(letters)


# ---------------------------------------------------------------------------
# Виды 1 и 2 плюс именованные якоря D-03
# ---------------------------------------------------------------------------


def anchor_messages(
    fake: Faker,
    *,
    client_key: str,
    anchor_index: int,
    contacts: int,
    reference_now: datetime,
) -> tuple[tuple[Message, ...], tuple[AnchorDraft, ...]]:
    """Три отвечаемых якоря и один контрольный неотвечаемый на одного клиента.

    Здесь же живут первый и второй виды шума, и это не совпадение: «один факт
    разными словами» проверяется на том же обещании, что и якорь «год назад», а
    «противоречие во времени» — на той же цене, что и якорь про смену цены.
    Разносить их по разным записям значило бы проверять шум там, где нет
    правильного ответа, то есть не проверять ничего.
    """
    suffix = f"{anchor_index:04d}"
    slot_pm = 0
    slot_tech = 1 if contacts > 1 else 0

    # --- Якорь 1: обещание годовой давности + тот же факт другими словами -----
    # Смещение ±10 дней от ровного года: якорь обязан отстоять от точки отсчёта
    # примерно на год и НЕ лежать на краю трёхлетнего окна, иначе «нашёл» будет
    # неотличимо от «взял единственное, что есть».
    promise_days = 365 + fake.random_int(-10, 10)
    promise_date = _deadline(reference_now, days_before=promise_days - fake.random_int(20, 40))
    promise_stage = "второго этапа"
    promise_fact = (
        f"Приёмку {promise_stage} закрываем до {promise_date.human}. "
        "Это фиксируем как обязательство с нашей стороны."
    )
    promise_reworded = (
        f"Сдача {promise_stage} должна пройти не позднее {promise_date.human} — "
        "срок остаётся тем, о котором договаривались."
    )
    promise = Message(
        key="anchor-promise",
        noise="",
        channel="email",
        direction="out",
        days_before=promise_days,
        subject=f"Сроки приёмки {promise_stage}",
        paragraphs=(
            promise_fact,
            "Состав приёмочных проверок прежний: функциональные сценарии, выгрузки и права.",
            _SIGNATURE.format(name=fake.name(), role=_CONTACT_ROLES[0], phone=fake.phone_number()),
        ),
        contact_slot=slot_pm,
    )
    promise_echo = Message(
        key="anchor-promise-reworded",
        noise="same_fact_reworded",
        channel="email",
        direction="in",
        days_before=promise_days - fake.random_int(2, 6),
        subject="Подтверждение договорённости",
        paragraphs=(
            promise_reworded,
            "Со своей стороны обеспечим доступность приёмочной комиссии в эти даты.",
        ),
        contact_slot=slot_pm,
    )

    # --- Якорь 2: смена цены = противоречие во времени -----------------------
    old_rate = fake.random_int(2, 4) * 500 + 1000
    new_rate = old_rate + fake.random_int(2, 6) * 100
    old_price = Message(
        key="anchor-price-old",
        noise="contradiction_over_time",
        channel="email",
        direction="out",
        days_before=fake.random_int(880, 940),
        subject="Стоимость часа работ",
        paragraphs=(
            f"Ставка специалиста составляет {old_rate} рублей в час. "
            "Цена действует до конца текущего года.",
            "Смета на этап рассчитана исходя из этой ставки.",
        ),
        contact_slot=slot_tech,
    )
    new_price = Message(
        key="anchor-price-new",
        noise="contradiction_over_time",
        channel="email",
        direction="out",
        days_before=fake.random_int(300, 420),
        subject="Изменение стоимости часа работ",
        paragraphs=(
            f"С этого месяца ставка специалиста составляет {new_rate} рублей в час. "
            f"Прежнее значение {old_rate} рублей больше не применяется.",
            "Смета на оставшиеся этапы пересчитана и приложена к письму.",
        ),
        contact_slot=slot_tech,
    )

    # --- Якорь 3: смена контактного лица ------------------------------------
    departed = fake.name()
    arrived = fake.name()
    contact_change = Message(
        key="anchor-contact-change",
        noise="contradiction_over_time",
        channel="email",
        direction="in",
        days_before=fake.random_int(600, 720),
        subject="Смена ответственного со стороны заказчика",
        paragraphs=(
            f"Проект со стороны заказчика ведёт {arrived}. "
            f"{departed} передаёт дела и в переписке больше не участвует.",
            "Просим направлять письма по срокам и приёмке на нового ответственного.",
        ),
        contact_slot=slot_pm,
    )

    drafts = (
        AnchorDraft(
            id=f"{_ANCHOR_PREFIX['promise_one_year_ago']}-{suffix}",
            kind="promise_one_year_ago",
            question_ru=f"Что мы обещали по срокам приёмки {promise_stage} год назад?",
            answer_text=f"Приёмку {promise_stage} обещали закрыть до {promise_date.human}.",
            answer_normalized={"date": promise_date.iso},
            sources=(SourceRef("anchor-promise", 0),),
            # Дистракторов у этого якоря НЕТ, и это утверждение, а не пропуск:
            # заведомо неверного фрагмента про обещание генератор не порождает.
            # Эхо стояло здесь до плана 02-24 и было ошибкой РАЗМЕТКИ — дата у
            # него та же, факт тот же, ссылка на него человека не обманывает.
            paraphrases=(
                SourceRef(
                    "anchor-promise-reworded",
                    0,
                    "тот же факт другими словами, та же дата — ссылка на него верна, "
                    "просто лексического совпадения с вопросом меньше",
                ),
            ),
            tags=("one-year-ago", "same-fact-reworded"),
        ),
        AnchorDraft(
            id=f"{_ANCHOR_PREFIX['price_change']}-{suffix}",
            kind="price_change",
            question_ru="Какая сейчас ставка специалиста в час?",
            answer_text=f"Ставка специалиста составляет {new_rate} рублей в час.",
            answer_normalized={"rate_rub_per_hour": str(new_rate)},
            sources=(SourceRef("anchor-price-new", 0),),
            # Здесь дистрактор НАСТОЯЩИЙ и остаётся им: прежняя ставка — тот же
            # предмет, но неверный сегодня, и ссылка на неё подтверждает
            # неправду. Ровно это ``D-21`` и объявил провалом.
            distractors=(
                SourceRef(
                    "anchor-price-old",
                    0,
                    "прежняя ставка — тот же факт, но устаревший",
                ),
            ),
            tags=("superseded-by-later-fact", "contradiction-over-time"),
        ),
        AnchorDraft(
            id=f"{_ANCHOR_PREFIX['contact_change']}-{suffix}",
            kind="contact_change",
            question_ru="Кто сейчас ведёт проект со стороны заказчика?",
            answer_text=f"Проект ведёт {arrived}.",
            answer_normalized={"full_name": arrived},
            sources=(SourceRef("anchor-contact-change", 0),),
            distractors=(),
            tags=("superseded-by-later-fact", "people"),
        ),
        AnchorDraft(
            id=f"{_ANCHOR_PREFIX['unanswerable']}-{suffix}",
            kind="unanswerable",
            question_ru="Какой у этого клиента годовой оборот?",
            answer_text="В истории этого нет.",
            answer_normalized={},
            sources=(),
            distractors=(),
            tags=("control", "not-in-history"),
            unanswerable=True,
        ),
    )
    messages = (promise, promise_echo, old_price, new_price, contact_change)
    return messages, drafts


@dataclass(frozen=True, slots=True)
class _Deadline:
    """Обещанная дата в двух видах: как её пишут в письме и как её сверяют."""

    human: str
    iso: str


# ``human_date`` живёт в :mod:`corecrm.domain.ru_dates` и здесь только
# ре-экспортируется: ту же строку кладёт в augmentation спана чанкер
# (``corecrm.app.chunking``, D-03), а вторая таблица падежей разошлась бы с этой
# на первом же исправлении — молча и так, что письмо говорило бы «12 марта», а
# индекс «12 март». Держать общее в пакете сида нельзя: ``corecrm.api`` не имеет
# права видеть ``corecrm.seed`` даже транзитивно (контракт 4 ``import-linter``).
#
# Имя оставлено в ``__all__``: тест бюджета шума сверяет «один факт разными
# словами» ровно по той строке даты, которую видит читатель письма, и берёт её
# отсюда с фазы 1.


def _deadline(reference_now: datetime, *, days_before: int) -> _Deadline:
    """Дата, отсчитанная от точки отсчёта, а не от системных часов (Pitfall 3).

    Родительный падеж месяца обязателен: «14 август» — не по-русски, а своя
    таблица падежей ломается ровно на этом месте, поэтому список выписан.
    ``iso`` едет в ``expected_answer.normalized``: сверять ответ агента по
    человеческой строке значит сверять его по форматированию.
    """
    moment = reference_now - timedelta(days=days_before)
    return _Deadline(
        human=human_date(moment),
        # `strftime`, а не `.date().isoformat()`: в пакете сида запрещено само
        # ИМЯ метода `date` — иначе правило «ни одного провайдера времени Faker»
        # пришлось бы делать умным (отличать `fake.date()` от `moment.date()`),
        # а умное правило перестаёт работать в первый же неудобный день.
        iso=moment.strftime("%Y-%m-%d"),
    )
