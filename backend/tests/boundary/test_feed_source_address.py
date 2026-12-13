"""Адрес источника в ленте и заглушка пустого тела: два рубежа одной починки.

Гейт стоит в ``tests/boundary/``, потому что предметы у него — согласие ДВУХ
домов. У первого это объявление команды (:class:`FeedSpec`) и единственный
писатель строки ленты (``bus._write_feed``); у второго — два запроса, читающие
одно и то же сырое тело записи. Узел, стоящий у одного из домов, проверял бы
его сам с собой.

**Почему рубежи вообще нужны.** До плана ``08-07`` шина не писала
``history_event.source_id`` вовсе (``D-08-08``): колонки не было ни во вставке,
ни в :class:`FeedFacts`. Следствие — документ, загруженный ЧЕРЕЗ ПРОДУКТ, не
резолвился по ``?span=``: обе выборки провенанса разрешают фрагмент не сам по
себе, а через запись ленты (``e.source_id = s.source_id``), и соединение с
``NULL`` не срабатывает никогда. Дефект прожил две фазы молча.

**Шесть потребителей ``source_id`` просыпаются ОДНИМ INSERT'ом**, и второго
рубежа, за которым починку можно было бы выпустить по частям, не существует.
Единственный способ наблюдать каждого отдельно — поставить рубежи ЗАРАНЕЕ,
отдельным коммитом, не меняющим поведения нигде. Этот файл и есть первый из
них.

КЛАССИФИКАЦИЯ ВИДОВ ИСТОЧНИКА
------------------------------

Гарантию даёт не подпись ``FeedFacts`` (у ``source_id`` есть умолчание, и это
решение), а разбиение объявленных видов на три множества, закрытое этим гейтом:
адреса быть не должно · адрес ждётся, но не подаётся · адрес обязателен. Каждый
член среднего множества обязан нести номер преемника из ``deferred-items.md``:
заглушка без адреса возврата неотличима от забытой работы.

ЗАГЛУШКА ПУСТОГО ТЕЛА ДОКУМЕНТА
--------------------------------

Тем же INSERT'ом просыпаются читатели ``interaction.body`` документа, где лежит
литерал ``''`` (``intake.py``), потому что текст документа живёт постранично в
``app.document_page``. Предикат, превращающий эту заглушку обратно в ``null``,
обязан иметь ОДИН дом на оба запроса — ``_SOURCE_SQL`` ленты и ``ts_headline``
поиска. Два ручных списывания разошлись бы молча, и обе копии остались бы
синтаксически верными.
"""

from __future__ import annotations

import pathlib
import uuid
from typing import Final

import pytest

from corecrm.app import bus
from corecrm.app.commands.base import (
    FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS,
    FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS,
    CommandContractError,
    FeedFacts,
    FeedSpec,
)
from corecrm.app.documents.intake import DOCUMENT_CHANNEL
from corecrm.app.queries import history_feed, history_search

#: Файл отложенных записей фазы: номера преемников заглушек живут там.
DEFERRED: Final[pathlib.Path] = (
    pathlib.Path(__file__).resolve().parents[3]
    / ".planning"
    / "phases"
    / "08-documents"
    / "deferred-items.md"
)

#: Исходник объявления классификации. Множества — ``frozenset``, докстроки у
#: экземпляра нет: объявление живёт комментарием ``#:`` рядом с ним, и читается
#: оно отсюда.
BASE_SOURCE: Final[str] = (
    pathlib.Path(bus.__file__).resolve().parent / "commands" / "base.py"
).read_text(encoding="utf-8")


def declared_source_kinds() -> dict[str, str]:
    """Вид источника каждой ЗАРЕГИСТРИРОВАННОЙ команды: ``имя → source_kind``.

    Через реестр, а не разбором ``app/commands/*.py``: команда, объявленная в
    чужом модуле или собранная фабрикой, для разбора невидима, а для шины —
    видима, и ленту она писать будет. Реестр же гарантированно полон —
    ``registered_commands()`` поднимает модули сам.
    """
    return {
        name: command.Meta.feed.source_kind for name, command in bus.registered_commands().items()
    }


def test_every_declared_source_kind_lies_in_exactly_one_of_the_three_sets() -> None:
    """Три множества делят ВСЕ объявленные виды без остатка и без пересечения.

    Разбиение — не стиль, а способ, которым ``_write_feed`` решает, требовать
    адрес или запрещать его. Вид, не попавший никуда, молча получил бы правило
    «адрес обязателен» (ветка ``else``), и первая же команда с новым видом упала
    бы на контракте в рантайме — то есть у пользователя, а не здесь. Пересечение
    двух множеств означало бы два ответа на один вопрос.
    """
    overlap = FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS & FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS
    assert overlap == frozenset(), (
        f"вид источника объявлен в двух множествах сразу: {sorted(overlap)} — "
        "на вопрос «нужен ли адрес» стало два ответа"
    )

    kinds = declared_source_kinds()
    assert kinds, "реестр команд пуст — гейт был бы вакуумным"

    requiring = sorted(
        {
            kind
            for kind in kinds.values()
            if kind not in FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS
            and kind not in FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS
        }
    )
    assert requiring == ["interaction"], (
        f"множество видов, у которых адрес ОБЯЗАТЕЛЕН, изменилось: {requiring}. "
        "Это не опечатка в узле: обе выборки провенанса на вид источника НЕ ключуются, "
        "и подача адреса у нового вида немедленно включает разрешение его фрагментов "
        "по ?span= — у такого поведения обязан быть свой узел"
    )


def test_every_kind_awaiting_an_address_carries_the_number_of_its_successor() -> None:
    """У заглушки есть НОМЕР, и запись с этим номером существует.

    Заглушка без преемника — это «забыли», записанное как «решили». Требование
    номера делает вторую формулировку проверяемой: снять вид из множества молча
    нельзя, а оставить его без адреса можно ровно до тех пор, пока запись
    объясняет, чем это оборачивается и когда закрывается.
    """
    assert FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS, (
        "множество ожидающих адреса опустело. Пустое множество — это утверждение "
        "«адреса подают ВСЕ», и оно обязано быть верным в момент, когда его пишут: "
        "проверьте client.add_note, а не удаляйте этот узел"
    )
    # От начала комментария ДО самого объявления: первое вхождение имени в файле
    # — это строка `__all__`, и срез по нему отрезал бы объявление целиком.
    marker = "#: Виды источника, которые"
    opening = BASE_SOURCE.index(marker)
    closing = BASE_SOURCE.index("FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS: Final", opening)
    declaration = BASE_SOURCE[opening:closing]

    deferred = DEFERRED.read_text(encoding="utf-8")
    for kind in sorted(FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS):
        assert kind in declaration, (
            f"вид {kind!r} ждёт адреса и в объявлении множества словами не назван — "
            "читатель не узнает, ЧТО именно отложено"
        )
    #: Разметка вокруг номера бывает любой (``**D-08-13**``, ``(D-08-13)``,
    #: ``«D-08-13»``), и номер обязан находиться при любой: узел, привязанный к
    #: одному написанию, покраснел бы на переформулировке, а не на пропаже.
    edges = "`.,:;()*«»"
    numbers = sorted(
        {word.strip(edges) for word in declaration.split() if word.strip(edges).startswith("D-08-")}
    )
    assert numbers, (
        "у множества ожидающих адреса нет ни одного номера преемника: "
        "заглушка без адреса возврата неотличима от забытой работы"
    )
    for number in numbers:
        assert f"## {number}" in deferred, (
            f"номер преемника {number} назван, а записи с таким номером в deferred-items.md нет"
        )


def test_the_bus_asks_the_classification_and_not_the_command_name() -> None:
    """Решение принимает МНОЖЕСТВО, а не список имён команд внутри шины.

    Шина не знает команд по именам — правило старше этого плана
    (``_agent_domain_action`` объявляет его дословно). Ветка
    ``if meta.name == "document.attach"`` вернула бы знание команды в шину и
    сделала бы следующую команду с адресом невидимой для гейта.
    """
    source = pathlib.Path(bus.__file__).read_text(encoding="utf-8")
    assert "FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS" in source, (
        "шина не спрашивает классификацию видов — проверка пары вид/адрес "
        "либо отсутствует, либо написана по именам команд"
    )
    assert "FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS" in source
    assert '"document.attach"' not in source, (
        "имя команды появилось в шине: решение о ленте снова знает про конкретную команду"
    )


@pytest.mark.parametrize(
    ("kind", "address", "expected"),
    [
        ("action", None, None),
        ("action", uuid.UUID(int=1), "адреса не имеет"),
        ("agent_run", None, None),
        ("agent_run", uuid.UUID(int=2), "адреса не имеет"),
        ("note", None, None),
        ("note", uuid.UUID(int=3), "ОЖИДАЮЩИМ адреса"),
        ("interaction", uuid.UUID(int=4), None),
        ("interaction", None, "требует адреса"),
    ],
)
def test_the_pair_of_kind_and_address_is_checked_in_both_directions(
    kind: str, address: uuid.UUID | None, expected: str | None
) -> None:
    """Восемь пар — по две на каждый из четырёх объявленных видов.

    Проверка стоит на самой функции, а не только на её присутствии в исходнике:
    узел, утверждающий имя множества в тексте модуля, зелен и у проверки,
    которая ничего не решает. Здесь красным становится каждая пропавшая ветка
    по отдельности.

    Обязательный вид БЕЗ адреса и запрещённый вид С адресом одинаково являются
    ДЕФЕКТОМ, а не ``NULL``'ом в базе: обе выборки провенанса на вид источника не
    ключуются, поэтому лишний адрес включает разрешение фрагментов побочным
    эффектом, а недостающий — выключает его молча.
    """

    class Meta:
        name = "проба.срывом"
        feed = FeedSpec(source_kind=kind)

    facts = FeedFacts(title="заголовок", source_id=address)
    if expected is None:
        bus._check_source_address(Meta, facts)  # type: ignore[arg-type]
        return
    with pytest.raises(CommandContractError, match=expected):
        bus._check_source_address(Meta, facts)  # type: ignore[arg-type]


def test_the_feed_facts_carry_the_address_as_a_declared_field() -> None:
    """Адрес едет ОБЪЯВЛЕННЫМ полем контракта, а не ключом ``payload``.

    Провоз через ``facts.payload`` дал бы ту же строку в базе — и оставил бы
    контракт НЕОБЪЯВЛЕННЫМ: ни ``mypy``, ни этот гейт, ни докстрока не заметили
    бы команды, которая ключ забыла или назвала иначе. Ровно этим механизмом —
    фактом, живущим в словаре вместо поля, — дефект ``D-08-08`` прожил две фазы.
    """
    assert set(FeedFacts.__dataclass_fields__) == {"title", "body", "payload", "source_id"}
    doc = FeedFacts.__doc__ or ""
    assert "payload" in doc, (
        "в докстроке FeedFacts не отвергнут провоз адреса через payload — "
        "следующий читатель выберет его как более дешёвый"
    )
    # Умолчание есть, и это решение: без него правке подлежали бы все места
    # создания FeedFacts, а гарантию даёт не подпись, а классификация выше.
    assert FeedFacts("заголовок").source_id is None


def test_the_document_command_declares_the_kind_that_needs_an_address() -> None:
    """``document.attach`` объявляет ``interaction`` — и потому обязан подать адрес.

    Утверждение стоит отдельно от классификации: та говорит про МНОЖЕСТВА, это —
    про единственную сегодня команду, у которой адрес обязателен. Смена её вида
    источника (скажем, на ``note``) сделала бы продуктовый узел
    ``test_document_feed_row`` зелёным по НЕВЕРНОЙ причине: требование адреса
    просто перестало бы к нему применяться.
    """
    kinds = declared_source_kinds()
    assert kinds["document.attach"] == "interaction"
    assert FeedSpec().source_kind in FEED_SOURCE_KINDS_WITHOUT_AN_ADDRESS, (
        "умолчание FeedSpec перестало быть видом без адреса — тогда КАЖДАЯ команда, "
        "не объявившая вид, обязана подавать адрес, и это не то, что написано в шине"
    )


def test_the_empty_body_stub_has_exactly_one_home_shared_by_both_readers() -> None:
    """``RECORD_BODY_SQL`` — один символ, и ОБА читателя берут именно его.

    Читателя два: «Показать исходник» (``_SOURCE_SQL``) и вырезка поиска «В
    истории» (``ts_headline``). Списанный второй раз руками предикат был бы
    вторым домом одного факта: один из двух запросов начал бы утверждать, что
    исходник документа пуст, — и остался бы синтаксически верным.

    Проверяется ИМЕНЕМ в исходнике, а не только значением: сравнение двух
    готовых текстов SQL прошло бы и на двух копиях, случайно совпавших сегодня.
    """
    feed_source = pathlib.Path(history_feed.__file__).read_text(encoding="utf-8")
    search_source = pathlib.Path(history_search.__file__).read_text(encoding="utf-8")

    assert "RECORD_BODY_SQL" in feed_source
    assert "from corecrm.app.queries.history_feed import RECORD_BODY_SQL" in search_source, (
        "поиск не импортирует объявленный дом предиката — значит списал его руками"
    )
    assert "coalesce(i.body, n.body, e.body" not in search_source, (
        "в поиске остался прежний предикат: заглушка пустого тела документа "
        "читается как утверждение «текст пуст»"
    )
    assert history_feed.RECORD_BODY_SQL in history_feed._SOURCE_SQL
    assert history_feed.RECORD_BODY_SQL in history_search.HISTORY_SEARCH_SQL


def test_the_stub_predicate_guards_by_channel_and_nullifies_inside_that_guard() -> None:
    """``nullif`` стоит ВНУТРИ охраны по каналу, и канал взят из объявления.

    Две соседние формы выглядят правильными и не являются ею, и обе названы в
    докстроке предиката. Здесь утверждается форма: охрана по каналу есть,
    ``nullif`` под ней, а сплошного обнуления (``then null``) нет — оно стёрло
    бы ЧЕТЫРЕ настоящих абзаца сидового документа и жёстко покрасило бы чужой
    узел ``test_history_feed``, требующий ``raw is not None`` у каждой записи
    вида ``interaction``.
    """
    predicate = history_feed.RECORD_BODY_SQL
    assert f"i.channel = '{DOCUMENT_CHANNEL}'" in predicate, (
        "предикат не охраняется каналом документа — значит применяется ко всем"
    )
    assert "nullif(i.body, '')" in predicate
    assert "then null " not in predicate and not predicate.rstrip().endswith("then null"), (
        "сплошное обнуление по каналу: настоящий текст сидовых документов исчез бы "
        "из «Показать исходник»"
    )
    # И вне охраны прежнее поведение сохранено ДОСЛОВНО: заметка по-прежнему
    # читается, пустая строка письма по-прежнему остаётся пустой строкой — то
    # самое различение, ради которого написана докстрока `raw_body`.
    assert "else coalesce(i.body, n.body) end" in predicate


def test_the_channel_of_the_predicate_is_not_a_second_literal() -> None:
    """Канал документа берётся из :data:`DOCUMENT_CHANNEL`, а не списан строкой.

    Второй литерал ``'document'`` в дереве означал бы второе объявление того,
    какой канал у документа, — и разошлись бы они в день переименования канала,
    оставив предикат синтаксически верным и ни на что не влияющим.
    """
    feed_source = pathlib.Path(history_feed.__file__).read_text(encoding="utf-8")
    assert "DOCUMENT_CHANNEL" in feed_source, (
        "имя канала списано литералом: у факта «какой канал у документа» стало два дома"
    )
    marker = "RECORD_BODY_SQL: Final[LiteralString] = ("
    assert marker in feed_source
    declaration = feed_source.split(marker, 1)[1].split(")", 1)[0]
    assert "'document'" not in declaration, declaration
