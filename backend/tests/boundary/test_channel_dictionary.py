"""CHAN-07/CHAN-13: словарь подписей каналов не может отстать от реестра МОЛЧА.

Звено 11 цепочки критерия 2 (``07-UI-SPEC`` § Цепочка звеньев). Оно
единственное, которое превращает молчание звена 8 в красный узел: ключ канала,
у которого нет подписи в ``FEED_CHANNELS``, не даёт ни ошибки, ни машинного
имени — сегмент вида просто ИСЧЕЗАЕТ из строки ленты. Замер фазы 6: подписей
не хватало ОДИННАДЦАТИ, и дефект был невидим по построению — лента выглядела
нормальной, просто беднее.

**Почему гейт живёт в бэкенде, а не рядом со словарём.** Правда о том, какие
каналы существуют, живёт в реестре (:func:`~corecrm.app.messenger.channels.label_keys`)
и в перечислении причин (:class:`~corecrm.app.messenger.stub.ChannelStubReason`).
Гейт на стороне фронтенда читал бы КОПИЮ этого списка (фикстуру, снимок, свой
перечень) и оставался бы зелёным на устаревшей копии — то есть проверял бы
согласие копии с копией. Здесь он импортирует источник правды и читает
``copy.ts`` КАК ТЕКСТ: тот же приём и та же причина, что у
``test_agent_action_labels.py``.

**Красный в ОБЕ стороны, и это несущее свойство.** Сверка идёт на ТОЧНОЕ
равенство множеств, а не на включение:

* нет подписи у канала реестра — сегмент вида исчезает молча (звено 8);
* есть подпись у канала, которого в реестре нет, — словарь пережил сужение
  продукта молча, и интерфейс обещает канал, у которого нет ни кода приёма, ни
  кода отправки.

**Почему ``email`` входит в множество подписей, но НЕ входит в реестр каналов.**
Почта — не мессенджер: у неё своя вкладка настроек, свой приёмник и своя
провенанс-таблица, и в ``CHANNELS`` её нет намеренно. Но подпись вида записи ей
нужна из ТОГО ЖЕ единственного словаря: строка идентичности лица выглядит как
«Почта · m.sokolova@…» рядом с «Telegram · @…» (``07-UI-SPEC`` § Экран 14),
и второго словаря имён каналов в продукте не заводится. Различие записано не
здесь, а в :func:`~corecrm.app.messenger.channels.label_keys` — гейт спрашивает
ЕЁ, а не собирает множество у себя: собранное на месте множество совпадает с
самим собой всегда, в том числе в день, когда реестр прибавит канал.

**Вырожденный заголовок заглушки исключён ПОИМЁННО, и его существование
утверждается.** У текста «канал не работает, а причина неизвестна» нет дома в
словаре: гейт полноты запрещает записи вне перечисления причин, то есть
положить его В ``CHANNEL_STUB`` нельзя, — а не положить никуда нельзя тоже,
иначе неизвестный ключ вырождается в пустоту, то есть в тихую заглушку
заглушки. Поэтому он объявлен отдельной константой
:data:`UNKNOWN_TITLE_CONST`, исключён отсюда по имени, и УЗЕЛ утверждает, что
константа есть: исключение, снятое вместе с константой, вернуло бы вырожденный
заголовок в состояние «нигде», и оба конца этой правки выглядели бы зелёными.

ЧТО ЭТОТ ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Проба срывом всей цепочки названа контрактом и состоит из ДВУХ половин: снять
подпись канала из ``FEED_CHANNELS`` — гейт обязан покраснеть, И сегмент вида в
ленте обязан стать «переписка», а не исчезнуть. **Здесь стоит только первая
половина.** Вторая — узел компонента строки ленты, и она адресована плану
``07-14`` поимённо (`FeedItem.tsx`, `channelLabel` спрашивается ПЕРЕД
`FEED_SOURCES`). Гейт, честно называющий, чего он не доказывает, стоит трёх,
которые молчат, — но только если объявление стоит ПОД УЗЛОМ, а не остаётся
прозой: проза выпадает молча вместе с первым рефакторингом докстроки. Поэтому
раздел проверяется узлом
:func:`test_the_gate_declares_the_boundary_of_its_own_proof`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.messenger.channels import CHANNELS, MAIL_LABEL_KEY, label_keys, labels
from corecrm.app.messenger.stub import STUB_SOURCES, ChannelStubReason

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Словарь строк интерфейса. Живёт у потребителя контракта — там же, где
#: `openapi.json`, и по той же причине.
COPY_TS: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib" / "copy.ts"

#: Имена объявлений, которые читает гейт. Константами, а не литералами в теле
#: узлов: переименование словаря обязано ломать ОДНО место, иначе половина
#: узлов останется зелёной на промахнувшемся парсере.
CHANNELS_DICT: Final[str] = "FEED_CHANNELS"
STUB_DICT: Final[str] = "CHANNEL_STUB"

#: Вырожденный заголовок. Исключается из множества гейта ПО ИМЕНИ — довод в
#: докстроке модуля.
UNKNOWN_TITLE_CONST: Final[str] = "CHANNEL_STUB_UNKNOWN"

#: Три обязательные части формы заглушки (``07-UI-SPEC`` § Форма заглушки).
REQUIRED_STUB_PARTS: Final[frozenset[str]] = frozenset({"what", "why", "next"})

#: Необязательная четвёртая. Дом у неё ровно один — :data:`STUB_SOURCES`.
OPTIONAL_STUB_PART: Final[str] = "basis"

#: План, который заводит ВТОРУЮ половину пробы срывом цепочки.
SECOND_HALF_OWNER: Final[str] = "07-14"

#: Как чинить. Тест, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX_CHANNELS: Final[str] = (
    "приведите FEED_CHANNELS в frontend/src/lib/copy.ts в соответствие с "
    "channels.label_keys(): у КАЖДОГО канала реестра (плюс email) обязана быть "
    "русская подпись, и ни одной подписи у ключа вне реестра "
    "(07-UI-SPEC § Каналы — один словарь на весь продукт)"
)

FIX_STUB: Final[str] = (
    "приведите CHANNEL_STUB в frontend/src/lib/copy.ts в соответствие с "
    "ChannelStubReason: пяти ключам — пять текстов, каждый из частей what/why/next, "
    "и основание ровно у тех причин, у которых его объявил STUB_SOURCES "
    "(07-UI-SPEC § Заглушка канала)"
)

#: Отсутствие фронтенда — НАЗВАННЫЙ пропуск, а не тихий проход. Пропущенный гейт
#: и зелёный гейт неразличимы в отчёте, если причина не напечатана.
needs_frontend = pytest.mark.skipif(
    not COPY_TS.exists(),
    reason=f"{COPY_TS} отсутствует — прогон вне репозитория, сверять нечего",
)


def strip_comments(text: str) -> str:
    """Убрать комментарии, сохранив длину строк.

    Без этого гейт читал бы ключи из ПОЯСНЕНИЯ к словарю — а пояснение рядом со
    словарём обязано называть ключи, иначе оно ничего не объясняет. Тот же приём
    и та же причина, что у ``stripComments`` в ``design-lint.test.ts`` и у
    ``_strip_comments`` в ``test_agent_action_labels.py``.
    """
    without_blocks = re.sub(
        r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S
    )
    return re.sub(
        r"(^|[^:])//[^\n]*",
        lambda m: m.group(1) + " " * (len(m.group()) - len(m.group(1))),
        without_blocks,
    )


def declaration_body(source: str, name: str) -> str | None:
    """Тело объявления ``export const {name} = { … }`` или ``None``.

    ``None`` и «тело пусто» — разные ответы намеренно: именно это различие
    проверяет :func:`test_the_parser_is_not_blind`. Парсер, промахнувшийся мимо
    переименованной константы, сделал бы гейт зелёным на ПУСТОМ множестве, то
    есть выключил бы его молча.
    """
    match = re.search(
        rf"export const {re.escape(name)}\b[^=]*=\s*\{{(?P<body>.*?)^\}}",
        strip_comments(source),
        flags=re.S | re.M,
    )
    return None if match is None else match.group("body")


#: Пара «ключ: 'значение'» плоского объектного литерала. Ключ бывает закавычен и
#: не закавычен — читаются обе формы: парсер, знающий половину синтаксиса, отдаёт
#: УСЕЧЁННЫЙ словарь, и гейт краснеет не о том.
_TS_PAIR = re.compile(
    r"^\s*(?:'(?P<quoted>[^']+)'|(?P<bare>[A-Za-z_]\w*))\s*:\s*'(?P<value>(?:[^'\\]|\\.)*)'",
    re.M,
)


def object_pairs(source: str, name: str) -> dict[str, str]:
    """Пары плоского словаря: ключ → строковый ЛИТЕРАЛ.

    **Значение обязано быть литералом, и это не ограничение парсера, а условие
    единственности дома.** Подпись, собранная из другой константы
    (``email: SETTINGS_TAB_MAIL``), читалась бы отсюда как отсутствующая — и
    правильно: словарь каналов и есть тот единственный дом, откуда имя канала
    берут все поверхности, а ссылка наружу делает его вторым домом чужого
    решения.
    """
    body = declaration_body(source, name)
    if body is None:
        return {}
    return {
        (match.group("quoted") or match.group("bare")): match.group("value")
        for match in _TS_PAIR.finditer(body)
    }


def _mask_strings(text: str) -> str:
    """Заменить СОДЕРЖИМОЕ строковых литералов пробелами, сохранив длину.

    Нужно ровно затем, чтобы счёт скобок был достоверен: тело записи заглушки
    содержит шаблонную строку с подстановкой (``` `${channel} не подключён` ```),
    и её фигурные скобки — не структура объекта. Кавычки остаются на месте,
    поэтому позиции символов и номера строк не сдвигаются.
    """
    out = list(text)
    index = 0
    size = len(text)
    while index < size:
        char = text[index]
        if char not in "'\"`":
            index += 1
            continue
        quote = char
        index += 1
        while index < size:
            current = text[index]
            if current == "\\":
                out[index] = " "
                if index + 1 < size and text[index + 1] != "\n":
                    out[index + 1] = " "
                index += 2
                continue
            if current == quote:
                break
            if current != "\n":
                out[index] = " "
            index += 1
        index += 1
    return "".join(out)


def _depths(masked: str, position: int) -> tuple[int, int]:
    """Глубина по фигурным и по круглым скобкам до позиции."""
    return (
        masked.count("{", 0, position) - masked.count("}", 0, position),
        masked.count("(", 0, position) - masked.count(")", 0, position),
    )


def object_fields(source: str, name: str) -> dict[str, frozenset[str]]:
    """Вложенный словарь: ключ записи → имена ЕЁ полей.

    Разбор идёт по РАЗОБРАННОЙ структуре (глубина скобок), а не поиском
    подстроки в тексте файла: гейт, красный на собственном объяснении в
    комментарии, живёт недолго — его сужают, потом выключают (дважды случалось
    в фазе 6).

    **Круглые скобки считаются наравне с фигурными**, и это не аккуратность:
    часть текстов заглушки — функции от подписи канала
    (``what: (channel: string) => …``), и аннотация параметра выглядит как поле
    записи. Парсер, знающий только фигурные скобки, объявил бы у записи
    несуществующее поле ``channel`` и промолчал бы о настоящем.
    """
    body = declaration_body(source, name)
    if body is None:
        return {}
    masked = _mask_strings(body)
    entries: dict[str, set[str]] = {}
    current: str | None = None
    for match in re.finditer(r"(?P<key>[A-Za-z_]\w*)\s*:", masked):
        braces, parens = _depths(masked, match.start())
        if parens != 0:
            continue
        if braces == 0:
            current = match.group("key")
            entries.setdefault(current, set())
        elif braces == 1 and current is not None:
            entries[current].add(match.group("key"))
    return {key: frozenset(fields) for key, fields in entries.items()}


def exported_string(source: str, name: str) -> str | None:
    """Значение объявления ``export const {name} = '…'`` или ``None``."""
    match = re.search(
        rf"export const {re.escape(name)}\b[^=]*=\s*'(?P<value>(?:[^'\\]|\\.)*)'",
        strip_comments(source),
    )
    return None if match is None else match.group("value")


def copy_source() -> str:
    return COPY_TS.read_text(encoding="utf-8")


def registry_labels() -> frozenset[str]:
    """Ключи, которым словарь интерфейса обязан дать подпись."""
    return frozenset(label_keys())


def enum_reasons() -> frozenset[str]:
    """Пять причин заглушки — значениями, в которых они уезжают в контракт."""
    return frozenset(reason.value for reason in ChannelStubReason)


@needs_frontend
def test_every_channel_of_the_registry_has_a_label() -> None:
    """У каждого канала реестра (плюс почта) есть подпись. Прибавится — красный."""
    labels = object_pairs(copy_source(), CHANNELS_DICT)
    missing = sorted(registry_labels() - set(labels))
    assert not missing, (
        f"каналы без подписи в словаре интерфейса: {missing}. Сегмент вида у такой "
        f"записи не станет машинным именем — он ИСЧЕЗНЕТ из строки, и лента будет "
        f"выглядеть нормальной, просто беднее. {FIX_CHANNELS}"
    )
    blank = sorted(key for key, value in labels.items() if not value.strip())
    assert not blank, (
        f"подпись объявлена ПУСТОЙ строкой: {blank}. Это тот же исчезнувший сегмент, "
        f"только с домом в словаре — гейт полноты такую запись видит, а человек нет"
    )


@needs_frontend
def test_no_label_survives_a_channel_that_is_not_in_the_registry() -> None:
    """Лишняя подпись — тоже красный: сужение продукта не пройдёт молча."""
    labels = frozenset(object_pairs(copy_source(), CHANNELS_DICT))
    extra = sorted(labels - registry_labels())
    assert not extra, (
        f"подписи без канала в реестре: {extra}. Либо канал сняли и словарь не заметил, "
        f"либо подпись выдумана: интерфейс называет канал, у которого нет ни кода "
        f"приёма, ни кода отправки. {FIX_CHANNELS}"
    )


@needs_frontend
def test_the_label_itself_agrees_and_not_only_the_key() -> None:
    """Сверяются ЗНАЧЕНИЯ подписей, а не только их ключи.

    До плана ``07-07`` имя канала, каким его читает человек, жило ровно в одном
    доме — ``FEED_CHANNELS``. С ``07-07`` его читает и бэкенд: заголовок сессии
    (``history_event.title``, P7-04) называет канал и уезжает в список
    источников ответа ASK, а заголовок ЗАМОРОЖЕН — правится только миграцией
    данных. Значит домов стало ДВА, и прибор между ними обязателен.

    Без этого узла расхождение было бы ровно того класса, который фаза уже
    ловила дважды (``D9``, одиннадцать подписей фазы 6): два списка одного
    факта молчат, пока не разойдутся в чужом месте. Симптом здесь — лента
    называет канал «Telegram», а ссылка ответа ASK «телеграм», и это один и тот
    же разговор.

    Сверка на РАВЕНСТВО отображений: лишняя подпись и недостающая — разные
    дефекты, и оба обязаны краснеть.
    """
    assert object_pairs(copy_source(), CHANNELS_DICT) == dict(labels()), (
        f"подписи каналов разошлись между реестром бэкенда и {CHANNELS_DICT}. "
        f"Дом подписи — corecrm.app.messenger.channels.labels(); словарь "
        f"интерфейса обязан повторять ЕГО значения, а не только его ключи. "
        f"{FIX_CHANNELS}"
    )


@needs_frontend
def test_the_two_label_functions_speak_about_one_set_of_keys() -> None:
    """``labels()`` и ``label_keys()`` — об одном множестве, иначе прибор слеп.

    Узел выше сверяет словарь интерфейса с :func:`labels`, узлы полноты — с
    :func:`label_keys`. Разойдись эти две функции, каждый узел остался бы
    зелёным на своей половине.
    """
    assert frozenset(labels()) == frozenset(label_keys())


@needs_frontend
def test_the_mail_label_is_asked_of_the_registry_and_not_assumed_here() -> None:
    """Почта в подписях есть, в реестре мессенджеров — нет. Оба факта проверяются.

    Узел стоит отдельно от равенства множеств, потому что равенство зелено и в
    том случае, когда ``label_keys()`` однажды перестанет добавлять почту, а
    словарь потеряет её той же правкой. Разошлись бы они молча — а вместе с
    почтой из подписи идентичности исчез бы вид записи (``07-UI-SPEC``
    § Экран 14).
    """
    assert MAIL_LABEL_KEY in registry_labels(), (
        "label_keys() перестала называть почту — подпись вида «Почта» останется "
        "без источника правды, и словарь имён каналов раздвоится"
    )
    assert MAIL_LABEL_KEY not in CHANNELS, (
        "почта появилась в реестре МЕССЕНДЖЕРОВ — это меняет предмет реестра, а не "
        "деталь: у почты свой приёмник, своя вкладка и своя провенанс-таблица"
    )
    assert MAIL_LABEL_KEY in object_pairs(copy_source(), CHANNELS_DICT), (
        f"подпись почты исчезла из {CHANNELS_DICT}. {FIX_CHANNELS}"
    )


@needs_frontend
def test_every_stub_reason_has_a_text() -> None:
    """Пяти ключам — пять текстов. Шестая причина без текста — красный."""
    texts = object_fields(copy_source(), STUB_DICT)
    missing = sorted(enum_reasons() - set(texts))
    assert not missing, (
        f"причины заглушки без текста: {missing}. Заглушка вырождается в заголовок "
        f"без «что дальше» — то есть ровно в тот общий текст «канал недоступен», "
        f"ради отказа от которого ключей пять. {FIX_STUB}"
    )


@needs_frontend
def test_no_stub_text_survives_a_reason_outside_the_enum() -> None:
    """Шестой текст — красный: перечисление закрыто, и «прочего» в нём нет."""
    texts = frozenset(object_fields(copy_source(), STUB_DICT))
    extra = sorted(texts - enum_reasons())
    assert not extra, (
        f"тексты заглушки без причины в перечислении: {extra}. Либо причину убрали и "
        f"словарь не заметил, либо интерфейс объясняет человеку состояние, которого "
        f"продукт не порождает. {FIX_STUB}"
    )


@needs_frontend
def test_the_degenerate_title_has_a_home_outside_the_dictionary() -> None:
    """Вырожденный заголовок исключён по имени — и он СУЩЕСТВУЕТ.

    Обе половины несущие. Исключение без константы вернуло бы текст «канал не
    работает, причина неизвестна» в состояние «нигде»: неизвестный ключ дал бы
    пустоту, то есть тихую заглушку заглушки — прямое нарушение ограничения
    продукта («„тихих“ заглушек нет»). Константа без исключения покраснела бы
    как шестой текст словаря.
    """
    source = copy_source()
    title = exported_string(source, UNKNOWN_TITLE_CONST)
    assert title, (
        f"{UNKNOWN_TITLE_CONST} не объявлен в copy.ts. Неизвестный ключ канала "
        f"вырождается в ПУСТОТУ, а не в заголовок без причины — это тихая заглушка"
    )
    assert title.strip() == title and title and not title.endswith("."), (
        f"{UNKNOWN_TITLE_CONST} = {title!r}: это заголовок, а не тело — без точки "
        f"и без обрамляющих пробелов (07-UI-SPEC § Форма заглушки)"
    )
    assert UNKNOWN_TITLE_CONST not in object_fields(source, STUB_DICT), (
        f"{UNKNOWN_TITLE_CONST} оказался записью {STUB_DICT} — это текст ОТСУТСТВИЯ "
        f"ключа, а не текст ключа, и гейт полноты запрещает записи вне перечисления"
    )
    assert UNKNOWN_TITLE_CONST not in enum_reasons(), (
        f"в перечислении появилась причина с именем {UNKNOWN_TITLE_CONST} — тогда "
        f"исключение по имени стало бы дырой в гейте полноты"
    )


@needs_frontend
def test_the_form_of_every_stub_text_is_three_parts_and_a_basis_of_two() -> None:
    """Форма заглушки: what/why/next у всех, basis — ровно у объявивших основание.

    Обе половины обязательны. Основание у причины, под которой акта нет, —
    украшение, выглядящее так же солидно и не адресующее ничего; причина,
    названная без адреса, через полгода становится преданием.
    """
    texts = object_fields(copy_source(), STUB_DICT)
    assert texts, f"{STUB_DICT} прочитан пустым — проверьте имя константы в copy.ts"

    incomplete = {
        key: sorted(REQUIRED_STUB_PARTS - fields)
        for key, fields in texts.items()
        if REQUIRED_STUB_PARTS - fields
    }
    assert not incomplete, (
        f"у заглушки нет обязательной части: {incomplete}. Без «что дальше» человек "
        f"не различит «чинится администратором», «не появится никогда» и «пишите "
        f"почтой» — три исхода, ради которых ключей пять. {FIX_STUB}"
    )

    with_basis = {key for key, fields in texts.items() if OPTIONAL_STUB_PART in fields}
    declared = {reason.value for reason in STUB_SOURCES}
    assert with_basis == declared, (
        f"основание стоит не у тех причин: только в интерфейсе "
        f"{sorted(with_basis - declared)}, только в STUB_SOURCES "
        f"{sorted(declared - with_basis)}. Основание — акт и дата, а не оформление: "
        f"оно обязано стоять ровно там, где акт есть. {FIX_STUB}"
    )
    assert len(declared) == 2, (
        "оснований стало не два — проверьте STUB_SOURCES: P7-17 объявляет их у "
        "forbidden_by_law и policy_uncertain, и число входит в форму заглушки"
    )


def test_the_parser_is_not_blind() -> None:
    """Канарейка: парсер обязан отличать «словарь пуст» от «объявление не найдено».

    Без неё зелёный гейт неотличим от гейта, промахнувшегося мимо
    переименованной константы: пустое множество вычитается из чего угодно без
    остатка ровно в одну сторону, а вторая проверка становится тавтологией. Тот
    же отказ уже наблюдался у гейта внешних доменов в ``01-01``.
    """
    flat = "\n".join(
        [
            "/** 'sms': 'подпись из пояснения' */",
            "export const FEED_CHANNELS: Readonly<Record<string, string>> = {",
            "  email: 'Почта',",
            "  // telegram: 'выключенная подпись',",
            "  whatsapp: 'WhatsApp',",
            "}",
            "",
            "export const OTHER: Readonly<Record<string, string>> = {",
            "  fax: 'чужой словарь',",
            "}",
        ]
    )
    assert object_pairs(flat, "FEED_CHANNELS") == {"email": "Почта", "whatsapp": "WhatsApp"}
    assert object_pairs(flat, "FEED_CHANNELS_RENAMED") == {}

    nested = "\n".join(
        [
            "export const CHANNEL_STUB: Readonly<Record<string, ChannelStubCopy>> = {",
            "  not_configured: {",
            "    // basis: 'основание из комментария',",
            "    what: (channel: string) => `${channel} не подключён`,",
            "    why: 'Канал подключается конфигурацией системы.',",
            "    next: 'Обратитесь к администратору.',",
            "  },",
            "  forbidden_by_law: {",
            "    what: () => 'Канал запрещён для вашей организации',",
            "    why: 'Переписка запрещена вашему классу организаций.',",
            "    next: 'Пишите клиенту по почте или звоните.',",
            "    basis: 'Основание: 41-ФЗ',",
            "  },",
            "}",
            "",
            "export const CHANNEL_STUB_UNKNOWN = 'Канал не работает'",
        ]
    )
    parsed = object_fields(nested, "CHANNEL_STUB")
    assert set(parsed) == {"not_configured", "forbidden_by_law"}
    # Подстановка `${channel}` не становится структурой, аннотация параметра
    # `channel: string` не становится полем, комментарий не становится основанием.
    assert parsed["not_configured"] == frozenset({"what", "why", "next"})
    assert parsed["forbidden_by_law"] == frozenset({"what", "why", "next", "basis"})
    assert object_fields(nested, "CHANNEL_STUB_RENAMED") == {}
    assert exported_string(nested, "CHANNEL_STUB_UNKNOWN") == "Канал не работает"
    assert exported_string(nested, "CHANNEL_STUB_MISSING") is None


@needs_frontend
def test_the_gate_reads_a_non_empty_registry_and_a_non_empty_dictionary() -> None:
    """Гейт, направленный в пустоту, зелен по той же причине, что выключенный."""
    source = copy_source()
    assert len(registry_labels()) >= 3, "реестр отдал подозрительно мало ключей подписей"
    assert len(enum_reasons()) == 5, "причин заглушки стало не пять — проверьте перечисление"
    assert len(object_pairs(source, CHANNELS_DICT)) >= 3, (
        f"{CHANNELS_DICT} прочитан пустым — проверьте имя константы в copy.ts"
    )
    assert len(object_fields(source, STUB_DICT)) == 5, (
        f"{STUB_DICT} прочитан не как пять записей — проверьте имя константы в copy.ts"
    )


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Объявление границы стоит ПОД УЗЛОМ, а не остаётся прозой.

    Гейт доказывает ПЕРВУЮ половину пробы срывом цепочки (словарь отстал —
    красный) и не доказывает вторую (сегмент вида стал «переписка», а не исчез).
    Вторая живёт в компоненте строки ленты и адресована плану ``07-14``.
    Проза, оставшаяся прозой, выпадает молча вместе с первым рефакторингом
    докстроки — это тот же класс, что одиннадцать невидимых подписей
    (находка ``07-03``).
    """
    doc = __doc__ or ""
    for required in (
        "Здесь стоит только первая",
        "а не исчезнуть",
        SECOND_HALF_OWNER,
        "FeedItem.tsx",
    ):
        assert required in doc, (
            f"из объявления границы гейта исчезло {required!r}: гейт перестал называть, "
            f"чего он НЕ доказывает, и начал выдавать себя за гейт всей цепочки"
        )


# ---------------------------------------------------------------------------
# Словарь состояний разбора: тот же контракт, что у причин заглушки (план 08-07)
# ---------------------------------------------------------------------------

#: Словарь состояний разбора во фронтенде. Читается КАК ТЕКСТ — по тому же
#: доводу, что и словари выше: импортировать TypeScript в Python нечем, а
#: рукописный список был бы ТРЕТЬИМ домом перечисления.
PARSE_DICT: Final[str] = "PARSE_STATES"

#: Вырожденный заголовок состояния. Исключается по ИМЕНИ — как и у заглушки.
PARSE_UNKNOWN_CONST: Final[str] = "PARSE_STATE_UNKNOWN"

FIX_PARSE: Final[str] = (
    "приведите PARSE_STATES в frontend/src/lib/copy.ts в соответствие с "
    "app.documents.report.PARSE_STATES: четырём состояниям — четыре ключа, и "
    "`clean` объявлен null ЯВНО («строки нет» и «ключ забыли» — разные "
    "утверждения, 08-UI-SPEC § Отчёт разбора)"
)


@needs_frontend
def test_every_parse_state_of_the_server_has_a_key_in_the_dictionary() -> None:
    """Четыре состояния сервера — четыре ключа словаря, без остатка.

    **Утверждение докстроки `PARSE_STATES` перестаёт быть прозой.** Она говорит
    «словарь сверяется с закрытым перечислением на сервере (`CHECK` ревизии
    `0028`)», и до этого гейта сверять было нечем: два списка одного факта без
    прибора между ними — тот самый дефект, который фаза 7 ловила дважды (`D9`).

    Ключ, потерянный во фронтенде, не падает: строка отчёта вырождается в
    «Состояние разбора неизвестно» — то есть человек, чей документ разобран
    ЧАСТИЧНО, видит вместо «Ответы по этим страницам неполны» слова, из которых
    не следует ничего.
    """
    from corecrm.app.documents.report import PARSE_STATES as SERVER_STATES

    source = copy_source()
    # Словарь ВЛОЖЕННЫЙ (запись = «что» + «последствие»), поэтому читается тем
    # же разбором по глубине скобок, что и заглушка канала: плоский парсер пар
    # вернул бы поля ЗАПИСИ вместо ключей словаря.
    declared = frozenset(object_fields(source, PARSE_DICT))
    assert declared, f"{PARSE_DICT} прочитан пустым — проверьте имя константы в copy.ts"
    assert declared == frozenset(SERVER_STATES), (
        f"словарь состояний разбора разошёлся с сервером: "
        f"лишние {sorted(declared - frozenset(SERVER_STATES))}, "
        f"недостающие {sorted(frozenset(SERVER_STATES) - declared)}. {FIX_PARSE}"
    )


@needs_frontend
def test_the_clean_state_is_declared_silent_and_not_merely_absent() -> None:
    """Молчание `clean` ОБЪЯВЛЕНО значением `null`, а не выражено отсутствием.

    Различие несущее: «строки нет» и «ключ забыли» — разные утверждения, и
    различить их отсутствием нечем. Объявленное молчание переживает гейт полноты
    выше, забытый ключ — нет; но без ЭТОГО узла оба выглядели бы одинаково, если
    бы `clean` удалили из словаря вместе с требованием полноты.
    """
    source = copy_source()
    entries = object_fields(source, PARSE_DICT)
    assert entries.get("clean") == frozenset(), (
        "ключ `clean` в PARSE_STATES перестал быть ЯВНЫМ null: у молчания чистого "
        "разбора (P8-08) появились поля, то есть оно начало говорить"
    )
    body = declaration_body(source, PARSE_DICT) or ""
    assert re.search(r"\bclean\s*:\s*null\b", body), (
        "молчание `clean` выражено не значением `null`, а чем-то другим: «строки нет» "
        "и «ключ забыли» перестали различаться"
    )
    speaking = {key: fields for key, fields in entries.items() if key != "clean"}
    assert len(speaking) == 3, speaking
    for key, fields in speaking.items():
        assert {"what", "consequence"} <= fields, (
            f"состояние {key!r} говорит не обеими половинами: «что» называет состояние "
            f"документа, «последствие» — что из этого следует для ответов. {FIX_PARSE}"
        )


@needs_frontend
def test_the_unknown_parse_state_degenerates_visibly_and_is_declared() -> None:
    """Вырождение неизвестного ключа НАЗВАНО константой и не является пустотой.

    Тот же контракт и тот же довод, что у :data:`UNKNOWN_TITLE_CONST`: тишина на
    неизвестном ключе была бы неотличима от объявленного молчания `clean`, а у
    продукта «тихих» заглушек нет.
    """
    text = exported_string(copy_source(), PARSE_UNKNOWN_CONST)
    assert text is not None, (
        f"{PARSE_UNKNOWN_CONST} не объявлен в copy.ts: неизвестный ключ состояния "
        f"разбора вырождался бы в ПУСТОТУ — тихую заглушку заглушки"
    )
    assert text.strip() != "", f"{PARSE_UNKNOWN_CONST} объявлен пустой строкой"
