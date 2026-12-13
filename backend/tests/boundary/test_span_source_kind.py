"""``content_span.source_kind`` несёт КАНАЛ, и канал этот приходит из реестра.

Предмет гейта — согласие ДВУХ домов: реестра каналов
(:mod:`corecrm.app.messenger.channels`) и вставки фрагмента. Поэтому он живёт в
``tests/boundary/``, а не рядом с одним из них: узел, стоящий у вставки,
проверял бы вставку саму с собой.

**Почему это вообще рубеж.** ``source_kind`` — не имя таблицы.
``app/queries/history_search.py`` говорит это дословно: «в ``content_span`` он
несёт КАНАЛ (``email``, ``document``), а не имя таблицы», и ссылка ответа ASK
адресуется парой ``(source_kind, source_id)``. Фрагмент, записанный с чужим
видом источника, **не падает**: он просто не находится соединением на выдаче —
то есть реплика есть в базе, есть в ленте, и её нет в ответе. Симптом читается
как «ASK не знает того, что человек видит в карточке».

ПОЧЕМУ У МЕССЕНДЖЕРА СВОЯ ВСТАВКА, И ЭТО НЕ НАРУШЕНИЕ D-11
----------------------------------------------------------

D-11 требует **одного ЧАНКЕРА** (``corecrm.app.chunking``), а не одного
SQL-литерала. Докстрока ``_INSERT_SPAN_SQL`` почты запрещает вторую форму
вставки **у одного канала** и называет второго писателя (приёмник почты)
заранее — то есть копирование формы вставки под ДРУГОЙ канал ею предусмотрено,
а не обойдено.

**Почему общая параметризованная вставка на два канала была бы хуже.** Она
потребовала бы общего модуля над ``app/mail/`` и ``app/messenger/`` — границы
слоёв такого модуля не предполагают, и он стал бы местом, куда стекается всё
общее у двух каналов: разбор, привязка личности, направление. Цена «одного
INSERT» — общий модуль, который придётся делить каждому следующему каналу.
Нарезка при этом остаётся одна: обе вставки кладут результат ОДНОГО
``chunk_record`` с ОДНИМ ``span_id``, и это проверяет чужой узел
(``test_mail_contract``, ``test_messenger_ingest``), а не докстрока.

ЧТО ЭТОТ ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Доказывается, что **множество значений, которые продукт способен записать в
``source_kind``, равно объявленному** — и что значение канала у мессенджера
ПОРОЖДЕНО реестром, а не совпадает с ним. Различие несущее: односторонняя
проба здесь слепа. Прибитый в SQL литерал ``'telegram'`` сегодня совпадает с
ключом реестра, и узел «значение лежит в реестре» останется зелёным — он
покраснеет только в день переименования ключа, то есть на три плана позже и не
у того, кто сломал.

НЕ доказывается, что фрагмент действительно доедет до ответа ASK: это соединение
на выдаче, и его предмет — ``tests/integration/test_mail_to_ask.py``. Здесь
проверяется только согласие двух домов о значении.

ЖИВАЯ ДЫРА, КОТОРУЮ ЭТОТ ГЕЙТ НЕ ВИДЕЛ, И КАК ОНА ЗАКРЫТА (D-16)
-----------------------------------------------------------------

Значение ``document`` лежало в ``content_span.source_kind`` с фазы 2 и объявлено
не было НИГДЕ. Гейт этого не видел по построению: пишет его генератор сида
(``seed/noise.py``) ВЫЧИСЛЕННЫМ выражением ``source_kind=str(channel)``, а
:func:`literal_source_kinds` и :func:`keyword_source_kinds` измеряют литералы и
КОНСТАНТНЫЕ ключевые аргументы. Равенство множеств сравнивало объявленное с
измеримым, а не с записываемым.

План ``08-04`` закрыл обе половины ОДНОЙ волной: подпись «Документ» приехала в
:func:`~corecrm.app.messenger.channels.label_keys`, а в дерево — вставка спана с
ЛИТЕРАЛОМ ``'document'`` (``app/documents/intake.py``). Порознь они ехать не
могли: объявление без вставки красит гейт по ветке «недостающие», вставка без
объявления — по ветке «лишние». Путь мимо разбора при этом не закрыт и закрыт
быть не может — сид остаётся вычисленным выражением, и это записанная слепая
зона (см. раздел границы выше), а не забытая проверка.

ХОЛОСТАЯ ПРОБА, НАЙДЕННАЯ НА ЭТОМ ГЕЙТЕ, И ЕЁ РАЗБОР
----------------------------------------------------

План предписывал пробу срывом: «переименовать ключ канала в реестре ⇒ гейт
краснеет, потому что записанное значение больше не из реестра». Прогнана —
**ЗЕЛЕНО, 9 из 9**. Разбор: случай №3 каталога («узел построен так, что проба
над ним не властна»), и причина в том, что посылка пробы неверна. Пока вставка
параметризована, переименование ключа уводит за собой И записанное значение, И
ожидание — расхождения не возникает вовсе. То есть проба требовала покраснеть
от того самого свойства, которое гейт и доказывает.

Той же природы вторая половина формулировки — «новый канал без вставки обязан
покрасить»: цепочка канало-независима, и канал, прибавленный в реестр,
получает вставку сам собой. Это случай №5 («обе половины пробы недостижимы»)
для буквальной формулировки.

Достижимые формулировки найдены и прогнаны, и они РАЗНЫЕ:

* прибить литерал ``'telegram'`` И переименовать ключ — 4 красных из 9;
* прибить литерал ``'telegram'`` и ключ НЕ трогать — 3 красных, причём
  ``[telegram]`` остался ЗЕЛЁНЫМ: прибитое значение сегодня совпадает с ключом.
  Ровно это и означает «односторонняя проба слепа», и держит здесь не живой
  замер, а :func:`test_no_literal_channel_is_nailed_into_the_span_insert_of_the_messenger`;
* цепочка обходит один канал реестра особым случаем (``if channel == …``) —
  2 красных, и это достижимая форма дефекта «канал без входа в индекс».

Раздел проверяется узлом
:func:`test_the_gate_declares_the_boundary_of_its_own_proof` — объявление,
оставшееся прозой, выпадает молча вместе с первым рефакторингом докстроки.
"""

from __future__ import annotations

import ast
import pathlib
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import pytest

from corecrm.app.messenger.channels import CHANNELS, UnknownChannel, label_keys

#: Корень пакета продукта. Гейт разбирает ИСХОДНИКИ, а не импортирует всё
#: подряд: модуль, который ещё не написан, не должен ронять сборку узлов —
#: иначе гейт молчит ровно в тот момент, когда он полезнее всего.
SOURCE_ROOT: Final = pathlib.Path(__file__).resolve().parents[2] / "src" / "corecrm"

#: Таблица, о которой идёт речь. Одно объявление: строка, повторённая в пяти
#: местах узла, разъезжается тише всего.
SPAN_TABLE: Final = "insert into public.content_span"

#: Значения ``source_kind``, которые НЕ являются каналами и объявлены раньше
#: фазы 7. Сегодня ровно одно: заметка клиента (пишет загрузчик сида
#: ключевым аргументом ``source_kind="note"``, а не литералом в SQL).
#:
#: Список закрытый и поимённый. Открытый («всё, что уже лежит в базе») проверял
#: бы состояние машины, а не решение продукта: значение, записанное однажды по
#: ошибке, узаконивало бы само себя.
NON_CHANNEL_SOURCE_KINDS: Final = frozenset({"note"})


def _declared() -> frozenset[str]:
    """Объявленное множество: ключи реестра ∪ {email} ∪ не-канальные.

    Спрашивается :func:`~corecrm.app.messenger.channels.label_keys`, а не
    собирается здесь: собранное на месте множество совпадает с самим собой
    всегда, в том числе в день, когда реестр прибавит канал (случай №4
    каталога).
    """
    return frozenset(label_keys()) | NON_CHANNEL_SOURCE_KINDS


# ---------------------------------------------------------------------------
# разбор: значение ищется в РАЗОБРАННОМ коде, а не подстрокой в тексте файла
# ---------------------------------------------------------------------------


def _sql_constants(tree: ast.AST) -> Iterator[str]:
    """Строковые константы модуля, КРОМЕ голых строк-выражений.

    Голое строковое выражение — это докстрока модуля, класса, функции или
    пояснение между объявлениями. Гейт, красный на собственном объяснении,
    живёт недолго: его сужают, потом выключают (случалось дважды в фазе 6).
    Комментарии в AST не попадают вовсе, и это здесь свойство, а не удача.
    """
    bare: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            bare.add(id(node.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in bare:
            yield node.value


_COLUMNS_RE: Final = re.compile(r"insert\s+into\s+public\.content_span\s*\((?P<cols>[^)]*)\)", re.I)
_VALUES_RE: Final = re.compile(r"values\s*\((?P<vals>[^)]*)\)", re.I)


def span_insert_source_kind(sql: str) -> str | None:
    """Что стоит в позиции ``source_kind`` вставки фрагмента.

    Возвращает литерал без кавычек, ``"%s"`` для параметра, либо ``None``, если
    строка не является вставкой в ``public.content_span``. Позиция ищется ПО
    ИМЕНИ КОЛОНКИ, а не по номеру: порядок колонок — деталь вставки, и узел,
    считающий четвёртую запятую, сломался бы от перестановки, ничего не сказав
    о предмете.
    """
    flat = " ".join(sql.split())
    columns = _COLUMNS_RE.search(flat)
    if columns is None:
        return None
    values = _VALUES_RE.search(flat, columns.end())
    if values is None:
        return None
    names = [name.strip().lower() for name in columns.group("cols").split(",")]
    items = [item.strip() for item in values.group("vals").split(",")]
    if "source_kind" not in names or len(names) != len(items):
        return None
    item = items[names.index("source_kind")]
    return item.strip("'") if item.startswith("'") else item


def column_index(sql: str, name: str) -> int:
    """Номер позиции колонки ``name`` в списке колонок вставки фрагмента.

    **Обобщено планом ``08-04``, и обобщено НАМЕРЕННО, а не ради удобства.**
    Гейт звена 14 (``test_document_provenance.py``) читает позицию ``page`` тем
    же способом, каким этот гейт читает ``source_kind``: две функции, ищущие
    позицию в одном и том же списке колонок, разъехались бы молча — и разошлись
    бы ровно в день, когда во вставку добавят колонку, то есть в единственный
    день, ради которого чтение ПО ИМЕНИ и выбрано.

    ``ValueError``, а не ``None``, если колонки нет: «колонки нет во вставке» и
    «колонка на нулевой позиции» обязаны отличаться, а ``None`` в арифметике
    индексов молча становится ошибкой типа где-то дальше.
    """
    flat = " ".join(sql.split())
    columns = _COLUMNS_RE.search(flat)
    assert columns is not None, flat
    names = [column.strip().lower() for column in columns.group("cols").split(",")]
    return names.index(name.lower())


def placeholder_index(sql: str, name: str) -> int:
    """Номер колонки ``name`` в КОРТЕЖЕ ПАРАМЕТРОВ, а не в списке колонок.

    **Два номера — разные, и путать их дорого.** Во вставке фрагмента часть
    значений литералы (``'document'``, ``'observed'``, ``now()``), и они в
    кортеж параметров не попадают: ``page`` стоит десятой колонкой и восьмым
    параметром. Функция считает ``%s`` СЛЕВА от нужной колонки — то есть
    отвечает на вопрос «какой элемент ``params`` соответствует этой колонке».

    До этого плана разница была невидима по удаче: единственный литерал
    почтовой и мессенджерной вставки (``'observed'``) стоит ПРАВЕЕ
    ``source_kind``, и номера совпадали. Первая же вставка с литералом слева
    показала бы значение соседней колонки — и показала бы его молча, как
    «страница есть, но не та».

    ``ValueError``, если колонка сама литерал: у неё параметра нет вовсе, и
    вернуть для неё номер значило бы вернуть чужой.
    """
    flat = " ".join(sql.split())
    columns = _COLUMNS_RE.search(flat)
    values = None if columns is None else _VALUES_RE.search(flat, columns.end())
    assert columns is not None and values is not None, flat
    names = [column.strip().lower() for column in columns.group("cols").split(",")]
    items = [item.strip() for item in values.group("vals").split(",")]
    if len(names) != len(items):
        raise ValueError(f"колонок {len(names)}, значений {len(items)}: {flat}")
    where = names.index(name.lower())
    if items[where] != "%s":
        raise ValueError(f"колонка {name!r} — литерал {items[where]!r}, параметра у неё нет")
    return sum(1 for item in items[:where] if item == "%s")


def _source_kind_index(sql: str) -> int:
    """Номер ``source_kind`` в кортеже параметров. Обёртка над :func:`placeholder_index`.

    Остаётся именем, потому что её зовёт :meth:`_RecordingUoW.span_source_kinds`,
    и «позиция вида источника» там читается словом, а не строковым аргументом.
    """
    return placeholder_index(sql, "source_kind")


def _module_trees() -> Iterator[tuple[pathlib.Path, ast.AST]]:
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def literal_source_kinds() -> dict[pathlib.Path, str]:
    """Значения ``source_kind``, прибитые ЛИТЕРАЛОМ в SQL вставки фрагмента."""
    found: dict[pathlib.Path, str] = {}
    for path, tree in _module_trees():
        for sql in _sql_constants(tree):
            value = span_insert_source_kind(sql)
            if value is not None and value != "%s":
                found[path] = value
    return found


def writes_spans(tree: ast.AST) -> bool:
    """Есть ли в модуле вставка в ``public.content_span``.

    Существует ради сужения ниже, и сужение это НЕ косметическое: слово
    ``source_kind`` называет в продукте ДВЕ РАЗНЫЕ колонки с разными словарями.
    У ``public.history_event`` это закрытый CHECK-перечень из четырёх значений
    (``action``, ``note``, ``interaction``, ``agent_run``) — вид ЗАПИСИ ленты.
    У ``public.content_span`` — КАНАЛ, и CHECK'а на нём нет вовсе.

    Найдено этим гейтом на первом же прогоне против реализации: не сужённый
    перебор притащил ``interaction`` и ``agent_run`` из ``FeedSpec(...)``
    команд, то есть сравнил словарь ленты со словарём каналов. Молчаливое
    расширение объявленного множества этими двумя значениями было бы худшим
    исходом: гейт остался бы зелёным и перестал бы ловить именно то, ради чего
    заведён.
    """
    return any(SPAN_TABLE in " ".join(sql.split()).lower() for sql in _sql_constants(tree))


def keyword_source_kinds() -> set[str]:
    """Константы, приезжающие в ключевом аргументе ``source_kind=``.

    Второй способ записать вид источника мимо SQL-литерала: у загрузчика сида
    вставка параметризована, а значение приходит ключевым аргументом. Узел,
    смотрящий только в SQL, не увидел бы его вовсе.

    Перебираются ТОЛЬКО модули, которые сами пишут фрагменты (:func:`writes_spans`)
    — довод в её докстроке. Аргумент с НЕконстантным значением сюда не
    попадает намеренно: параметризованное значение меряется живым замером, а не
    разбором, потому что разбор не знает, что в него приедет.
    """
    found: set[str] = set()
    for _path, tree in _module_trees():
        if not writes_spans(tree):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "source_kind":
                    continue
                if isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
                    found.add(keyword.value.value)
    return found


# ---------------------------------------------------------------------------
# живой замер: что цепочка ДЕЙСТВИТЕЛЬНО кладёт в source_kind
# ---------------------------------------------------------------------------


TENANT = UUID(int=0x7E)
CONTACT = UUID(int=0xC0)
CLIENT = UUID(int=0xC1)
SENT_AT = datetime(2026, 9, 8, 14, 32, tzinfo=UTC)


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


class _RecordingUoW:
    """Тот же приём, что в ``tests/unit/test_messenger_contract.py``: пишем вызовы."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split()).lower()
        self.calls.append((flat, tuple(params or ())))
        if "insert into app.messenger_message" in flat:
            return _Cursor((params[0],))
        if "insert into public.interaction" in flat:
            return _Cursor((params[0],))
        if flat.startswith("select i.contact_id"):
            return _Cursor((str(CONTACT), str(CLIENT)))
        return _Cursor(None)

    def span_source_kinds(self) -> list[str]:
        """Что уехало в ``source_kind`` — литералом из SQL либо параметром.

        Позиция параметра считается ПО ИМЕНИ КОЛОНКИ той же функцией разбора,
        что и литерал: два способа найти одну позицию разъехались бы молча.
        """
        values: list[str] = []
        for query, params in self.calls:
            if SPAN_TABLE not in query:
                continue
            position = span_insert_source_kind(query)
            if position == "%s":
                values.append(str(params[_source_kind_index(query)]))
            elif position is not None:
                values.append(position)
        return values


def _parsed(channel: str) -> Any:
    from corecrm.app.messenger.parse import ParsedMessage

    return ParsedMessage(
        external_key=f"{channel}-chat:1",
        chat_key=f"{channel}-chat",
        sender_key="77712",
        sender_display="Марина Соколова",
        text="Добрый день! Подтверждаем срок поставки.",
        occurred_at=SENT_AT,
        direction="in",
        truncated=False,
    )


async def observed_source_kind(channel: str) -> list[str]:
    """Что цепочка кладёт в ``source_kind`` для названного канала.

    Импорт ЛЕНИВЫЙ: модуля цепочки может ещё не быть, и в этот момент гейт
    обязан краснеть ОДНИМ узлом, а не отказом сборки всего файла. Иначе прогон
    на пустом разборе не показывает, какие узлы гейта зелены БЕЗ реализации, —
    а это ровно то, ради чего гейт заводится первым (урок ``07-04``).
    """
    from corecrm.app.messenger import ingest

    uow = _RecordingUoW()
    await ingest.record_message(
        uow,  # type: ignore[arg-type]
        tenant_id=TENANT,
        channel=channel,
        parsed=_parsed(channel),
        raw={"update_id": 1},
    )
    return uow.span_source_kinds()


# ---------------------------------------------------------------------------
# узлы
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("channel", sorted(CHANNELS))
async def test_the_span_carries_the_channel_key_produced_by_the_registry(channel: str) -> None:
    """Значение ``source_kind`` РАВНО ключу реестра — и взято у него.

    Ожидание считается из ``CHANNELS[channel].key``, а не написано литералом:
    литерал совпадал бы сам с собой, и обе половины пробы срывом прошли бы
    зелёными.

    Проба (а) — переименовать ключ канала в реестре: ожидание уезжает вместе с
    реестром, записанное значение — нет, узел краснеет.
    Проба (б) — прибить литерал в SQL И переименовать ключ: то же неравенство,
    плюс краснеет :func:`test_no_literal_channel_is_nailed_into_the_span_insert`.
    """
    written = await observed_source_kind(channel)
    assert written, f"канал «{channel}» не записал ни одного фрагмента: вход индекса пуст"
    assert set(written) == {CHANNELS[channel].key}, written


async def test_a_channel_outside_the_registry_never_reaches_the_insert() -> None:
    """Вторая половина: канал вне реестра обязан отказать ГРОМКО, а не записать.

    Без неё гейт доказывал бы только «известное пишется правильно» и молчал бы о
    том, что неизвестное пишется вообще.
    """
    with pytest.raises(UnknownChannel):
        await observed_source_kind("signal")


async def test_the_set_of_writable_source_kinds_equals_the_declared_one() -> None:
    """Равенство множеств, а не включение — и красное в обе стороны.

    * значение, которое продукт способен записать, но которое не объявлено, —
      это фрагмент, до которого не дойдёт соединение выдачи;
    * объявленное значение, которого не пишет никто, — это канал без входа в
      индекс, то есть переписка, невидимая для ASK. Второе тише первого и
      потому опаснее.
    """
    observed: set[str] = set(literal_source_kinds().values()) | keyword_source_kinds()
    for channel in sorted(CHANNELS):
        observed.update(await observed_source_kind(channel))
    assert observed == _declared(), {
        "лишние": sorted(observed - _declared()),
        "недостающие": sorted(_declared() - observed),
    }


def test_no_literal_channel_is_nailed_into_the_span_insert_of_the_messenger() -> None:
    """У мессенджера значение приходит ПАРАМЕТРОМ; литерал здесь — дефект.

    У почты литерал ``'email'`` законен и остаётся: канал у неё один, и
    параметр там был бы параметром с единственным значением. Сужение поимённое,
    и обе его половины проверяются: почтовый литерал обязан ПРОЙТИ, любой
    другой — покраснеть.
    """
    literals = literal_source_kinds()
    messenger = {
        path: value for path, value in literals.items() if "messenger" in path.as_posix().lower()
    }
    assert messenger == {}, messenger
    mail = {path.name: value for path, value in literals.items() if path.name == "ingest.py"}
    assert mail == {"ingest.py": "email"}, mail


def test_the_document_chain_is_seen_by_the_parser_under_its_own_module_name() -> None:
    """``document`` измерен РАЗБОРОМ, и мина имени модуля обезврежена именем.

    Две вещи разом, и вторая не выводится из первой.

    Первая: запись ``intake.py → document`` действительно НАЙДЕНА
    :func:`literal_source_kinds`. Равенство множеств выше зелено и в том случае,
    когда значение приехало из ``keyword_source_kinds`` или из живого замера, —
    то есть оно не говорит, что документная вставка вообще попала под разбор.

    Вторая: узел мессенджера, ключующий по ``path.name``, продолжает видеть
    ровно ``{"ingest.py": "email"}``. Документный модуль называется ``intake.py``
    НАМЕРЕННО (докстрока ``app/documents/intake.py`` объявляет это частью
    контракта): назови его ``ingest.py`` — и чужой узел покраснел бы не по
    своему предмету, а по совпадению имён файлов в разных пакетах.
    """
    literals = literal_source_kinds()
    documents = {path.name: value for path, value in literals.items() if path.name == "intake.py"}
    assert documents == {"intake.py": "document"}, (
        f"документная вставка не найдена разбором: {documents}. Значение, "
        f"которое гейт не видит, он и не охраняет"
    )
    assert "document" in _declared(), "значение пишется и не объявлено — ветка «лишние»"


def test_the_parser_reads_code_and_not_prose() -> None:
    """Канарейка разбора: подсаженный литерал находится, тот же текст в прозе — нет.

    Без неё гейт был бы зелен на дереве, где вставок нет вовсе, и покраснел бы
    впервые через три плана. Проверяются ОБЕ половины: слепой парсер (находит
    ноль) и жадный (находит докстроку) одинаково бесполезны.
    """
    planted = ast.parse(
        "SQL = ('insert into public.content_span (id, source_kind, ord)'"
        "       \" values (%s, 'канарейка', %s)\")\n"
    )
    assert [
        span_insert_source_kind(sql)
        for sql in _sql_constants(planted)
        if span_insert_source_kind(sql)
    ] == ["канарейка"]

    prose = ast.parse(
        '"""insert into public.content_span (id, source_kind, ord)'
        ' values (%s, \'канарейка\', %s) — так делать нельзя."""\n'
    )
    assert [sql for sql in _sql_constants(prose) if span_insert_source_kind(sql)] == []

    parameterized = "insert into public.content_span (id, source_kind, ord) values (%s, %s, %s)"
    assert span_insert_source_kind(parameterized) == "%s"
    assert span_insert_source_kind("insert into public.interaction (id) values (%s)") is None


def test_the_gate_does_not_confuse_the_two_columns_that_share_the_name() -> None:
    """``source_kind`` называет ДВЕ колонки, и гейт обязан читать одну.

    Словарь ``public.history_event.source_kind`` — закрытый CHECK из четырёх
    значений, вид ЗАПИСИ ленты. Словарь ``public.content_span.source_kind`` —
    канал, и CHECK'а на нём нет. Совпадение имён стоило этому гейту первого
    прогона: перебор без сужения притащил ``interaction`` и ``agent_run`` из
    ``FeedSpec(...)`` и предложил объявить их каналами.

    Обе половины сужения проверяются подсадкой: модуль СО вставкой фрагментов
    отдаёт своё значение, модуль БЕЗ неё — не отдаёт ничего, хотя ключевой
    аргумент в нём тот же самый.
    """
    with_span = ast.parse(
        "SQL = 'insert into public.content_span (id, source_kind) values (%s, %s)'\n"
        "write(source_kind='канарейка')\n"
    )
    without_span = ast.parse("feed(source_kind='agent_run')\n")
    assert writes_spans(with_span)
    assert not writes_spans(without_span)

    feed_dictionary = {"action", "note", "interaction", "agent_run"}
    leaked = (keyword_source_kinds() | set(literal_source_kinds().values())) & feed_dictionary - {
        "note"
    }
    assert leaked == set(), (
        f"словарь ленты протёк в множество каналов: {sorted(leaked)}. «note» законен и "
        f"объявлен NON_CHANNEL_SOURCE_KINDS — он единственное значение, живущее в ОБЕИХ "
        f"колонках; остальные три к content_span отношения не имеют"
    )


def test_the_gate_reads_a_non_empty_registry_and_finds_at_least_one_insert() -> None:
    """Гейт, зелёный на пустом входе, не гейт.

    Пустой реестр или дерево без единой вставки сделали бы равенство множеств
    сравнением пустоты с пустотой — зелёным и бессмысленным.
    """
    assert len(CHANNELS) >= 2
    assert _declared() >= {"email", "note"}
    assert literal_source_kinds(), "во всём дереве не нашлось ни одной вставки фрагмента"


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Четыре утверждения раздела границы стоят под узлом, а не в прозе."""
    doc = __doc__ or ""
    _, _, d11 = doc.partition("ПОЧЕМУ У МЕССЕНДЖЕРА СВОЯ ВСТАВКА")
    assert "одного ЧАНКЕРА" in d11, "довод про D-11 исчез"
    assert "у одного канала" in d11
    assert "общего модуля" in d11, "довод против общей вставки исчез"

    _, _, boundary = doc.partition("ЧТО ЭТОТ ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ")
    assert "ПОРОЖДЕНО реестром" in boundary
    assert "односторонняя" in boundary.lower()
    assert "test_mail_to_ask.py" in boundary, "чужой предмет назван не был"

    _, _, hollow = doc.partition("ХОЛОСТАЯ ПРОБА, НАЙДЕННАЯ НА ЭТОМ ГЕЙТЕ")
    assert "случай №3" in hollow, "разбор холостой пробы потерял номер случая каталога"
    assert "случай №5" in hollow
    assert "остался ЗЕЛЁНЫМ" in hollow, (
        "исчезло единственное место, где сказано, ЧТО именно осталось зелёным на "
        "достижимой пробе — а зелёное там важнее красного"
    )
