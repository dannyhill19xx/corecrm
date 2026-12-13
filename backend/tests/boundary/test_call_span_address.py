"""Звенья 13 и 14: у фрагмента звонка АДРЕС есть, у реплики звонка СТОРОНА есть.

**Почему это рубеж, а не деталь вставки.** Колонки ``content_span.ts_from`` и
``ts_to`` заведены ревизией ``0003`` ПРЯМО ПОД ЗВОНОК (комментарий миграции
говорит это дословно) и до плана ``09-08`` не заполнялись ничем. Критерий 3 фазы
звучит «ответ ASK по звонку ведёт на МОМЕНТ разговора, а не „в звонок“», и
держится он ровно на этой колонке: фрагмент, записанный без неё, **не падает**.
Он ложится в индекс, находится по вопросу, показывается человеку — и ведёт «в
звонок». Симптом читается как «ссылка неточная», то есть как качество, а не как
поломка. Это дословно тот же класс, что звено 14 фазы 8 на колонке ``page``, и
гейт написан ЕГО формой намеренно: третья форма гейта провенанса стоила бы
читателю сверки трёх мест.

Реплика без стороны ломается по-другому и так же тихо: критерий 2 («человек
видит, кто из двух сторон говорит») оказывается закрытым НАПОЛОВИНУ — текст
будет, авторства не будет, и красным не станет ничего. Поэтому звено 14 стоит
здесь же, а не «когда-нибудь у экрана».

ДВЕ ПОЛОВИНЫ, И НИ ОДНА НЕ ЗАМЕНЯЕТ ВТОРУЮ
-------------------------------------------

(а) **Продуктовая цепочка КЛАДЁТ адрес.** Измеряется ЖИВЫМ прогоном через
записывающую транзакцию: узел, читающий только текст SQL, остался бы зелен у
цепочки, которая колонку объявила и значения в неё не подала.

(б) **Значение не ``None``.** Колонка ``nullable``, и ``None`` в кортеже прошёл
бы и вставку, и разбор SQL, и первую половину этого гейта. Именно так выглядит
самый вероятный дефект: адрес потерян где-то между распознаванием и записью, а
структура вставки цела.

Позиция читается **ПО ИМЕНИ КОЛОНКИ**. У вставки фрагмента — функцией
:func:`~tests.boundary.test_span_source_kind.placeholder_index`, той же, которой
соседние гейты читают ``source_kind`` и ``page``. У вставки реплики — местной
:func:`value_index`, и она НЕ копия по удобству: общий разбор прибит регулярным
выражением к имени ``public.content_span``, а реплика живёт в ``app.call_reply``.
Согласие двух форм проверяется узлом на ОДНОЙ и той же вставке, а не глазами.

ГРАНИЦА ГЕЙТА, ОБЪЯВЛЕННАЯ УЗЛОМ, А НЕ ПРОЗОЙ
----------------------------------------------

Гейт смотрит на ПРОДУКТОВУЮ вставку цепочки расшифровки и **не смотрит на сид**:
сид пишет свои спаны своей вставкой и звука не знает вовсе. Он не смотрит и на
письмо — и это не пропуск, а обратная сторона, которую надо утверждать:
**пустой ``ts_from`` у фрагмента письма ЗАКОНЕН**. Гейт, краснеющий на письме,
остановил бы весь продукт и был бы «починен» снятием — то есть исчез бы вместе
со звеном 13.

Гейт НЕ доказывает, что момент доедет до экрана: это цепочка выдачи
(``SpanQuote`` → ``AgentFact`` → ``openapi.json`` → ``api-types.d.ts``), и её
предмет — ``tests/integration/test_span_timecode.py`` того же плана. Он не
доказывает и ЕДИНИЦУ: секунды против миллисекунд — предмет узла на известном
значении (``tests/integration/test_telephony_schema.py``). Здесь проверяется
только то, что координата ЗАПИСАНА и что сторона ЗАПИСАНА.
"""

from __future__ import annotations

import ast
import pathlib
import uuid
from typing import Any, Final

import pytest

from tests.boundary.test_span_source_kind import (
    SPAN_TABLE,
    placeholder_index,
    span_insert_source_kind,
)

TENANT: Final = uuid.UUID("7e000000-0000-4000-8000-00000000000d")
CALL: Final = uuid.UUID("ca110000-0000-4000-8000-00000000000d")
CLIENT: Final = uuid.UUID("c1000000-0000-4000-8000-00000000000d")
INTERACTION: Final = uuid.UUID("11000000-0000-4000-8000-00000000000d")

REPLY_TABLE: Final = "insert into app.call_reply"

#: Дом закрытого перечня сторон ОДИН — ``check (side in (…))`` ревизии ``0031``.
#: Читается разбором исходника ревизии, а не переписывается сюда: перечень,
#: набранный в гейте заново, совпадал бы с самим собой всегда, в том числе в
#: день, когда кто-нибудь допишет третье значение в миграцию.
_REVISION: Final = (
    pathlib.Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0031_telephony.py"
)


def declared_sides() -> tuple[str, ...]:
    """Значения ``CALL_SIDES`` ревизии ``0031``, прочитанные разбором.

    Разбор, а не импорт: модуль ревизии тянет ``alembic.op`` и существует ради
    применения к базе, а гейту нужен ОДИН кортеж. ``ast`` вдобавок не исполняет
    ничего — то есть гейт не зависит от того, в каком состоянии ревизия оставит
    глобальное состояние alembic.
    """
    tree = ast.parse(_REVISION.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "CALL_SIDES" for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            return tuple(str(item) for item in value)
    raise LookupError(f"в {_REVISION.name} нет объявления CALL_SIDES — дом перечня сторон исчез")


#: Две реплики и ровно две, обе с ДРОБНЫМ адресом, и вторая НЕ в начале записи.
#: Адрес первой реплики близок к нулю намеренно: ноль — законное значение, и
#: гейт, написанный через истинность, зеленел бы на нём молча.
FIRST_AT: Final = 0.0
SECOND_AT: Final = 41.25


def value_index(sql: str, column: str) -> int:
    """Номер колонки ``column`` в КОРТЕЖЕ ПАРАМЕТРОВ произвольной вставки.

    Общая форма (``test_span_source_kind.placeholder_index``) прибита регулярным
    выражением к имени ``public.content_span`` и на ``app.call_reply`` вернула бы
    не позицию, а отказ разбора. Здесь та же арифметика без привязки к таблице:
    считаются ``%s`` СЛЕВА от нужной колонки, потому что литералы в кортеж
    параметров не попадают, и номер колонки с номером параметра расходятся.

    Согласие с общей формой проверяется узлом
    :func:`test_the_local_reader_agrees_with_the_shared_one` на одной и той же
    вставке — иначе две арифметики разъехались бы молча.
    """
    flat = " ".join(sql.split())
    head = flat.split("(", 1)[1].split(")", 1)[0]
    names = [name.strip().lower() for name in head.split(",")]
    tail = flat.split(" values ", 1)[1].strip()
    items = [item.strip() for item in tail[1 : tail.rindex(")")].split(",")]
    if len(names) != len(items):
        raise ValueError(f"колонок {len(names)}, значений {len(items)}: {flat}")
    if column.lower() not in names:
        raise ValueError(f"колонки {column!r} во вставке нет: {flat}")
    where = names.index(column.lower())
    if items[where] != "%s":
        raise ValueError(f"колонка {column!r} — литерал {items[where]!r}")
    return sum(1 for item in items[:where] if item == "%s")


class _Cursor:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.__row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.__row


class RecordingUoW:
    """Транзакция, записывающая свои операторы вместе с параметрами.

    Копия класса, а не импорт, — дословно по доводу ``test_document_provenance``:
    двойник мессенджерной цепочки знает её запросы, и знание чужой цепочки внутри
    общего двойника было бы ровно тем, от чего эти двойники и отделены.

    Ответов три и ровно три: строка звонка (``client_id``/``interaction_id``),
    отсутствие прежней версии и хвост нумерации фрагментов. Всё остальное —
    записи, и именно они предмет гейта.

    ``client_id``/``interaction_id`` параметризованы не ради гибкости: узел
    единицы (``tests/integration/test_telephony_schema.py``) исполняет строки
    писателя на ЖИВОЙ базе, где адреса карточки заданы внешними ключами. Двойник
    с зашитыми адресами заставил бы завести его ВТОРУЮ копию — то есть второй дом
    знания о том, как отвечает транзакция писателю.
    """

    def __init__(
        self,
        *,
        client_id: uuid.UUID = CLIENT,
        interaction_id: uuid.UUID = INTERACTION,
    ) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.client_id = client_id
        self.interaction_id = interaction_id

    async def execute(self, query: str, params: Any = None, /) -> _Cursor:
        flat = " ".join(query.split())
        self.calls.append((flat, tuple(params or ())))
        low = flat.lower()
        if low.startswith("update app.call set transcript_state"):
            return _Cursor((str(self.client_id), str(self.interaction_id)))
        if "from app.call_transcript" in low:
            return _Cursor(None)
        if "coalesce(max(ord)" in low:
            return _Cursor((0,))
        return _Cursor(None)

    def inserts(self, table: str) -> list[tuple[str, tuple[Any, ...]]]:
        return [(sql, params) for sql, params in self.calls if table in sql.lower()]


async def written(*, sides: tuple[str, str] = ("client", "internal")) -> RecordingUoW:
    """Что цепочка расшифровки кладёт в базу — ЖИВЫМ прогоном.

    Импорт ЛЕНИВЫЙ: модуля цепочки может не быть, и в этот момент гейт обязан
    краснеть ОДНИМ узлом, а не отказом сборки всего файла. Иначе прогон на пустом
    дереве не показывает, какие узлы гейта зелены БЕЗ реализации, — а это ровно
    то, ради чего гейт заводится первым (урок ``07-04``).

    ``sides`` параметризован не ради гибкости, а ради канарейки: третье значение
    обязано красить гейт, и проверить это можно только прогоном, который его
    произведёт.
    """
    from corecrm.app.telephony.transcript import (
        RecognisedModel,
        RecognisedReply,
        RecognisedToken,
        RecognisedTrack,
        record_transcript,
    )

    model = RecognisedModel(
        model="gigaam-v3-e2e-rnnt",
        model_revision="cd60b3764a83",
        quantization="fp32",
        package_version="onnx-asr-0.12.0",
    )

    def reply(*, side: str, ts_from: float, ts_to: float, text: str) -> RecognisedReply:
        words = text.split()
        step = (ts_to - ts_from) / max(len(words), 1)
        return RecognisedReply(
            side=side,
            ts_from=ts_from,
            ts_to=ts_to,
            text=text,
            tokens=tuple(
                RecognisedToken(text=word, at=ts_from + step * index)
                for index, word in enumerate(words)
            ),
        )

    tracks = (
        RecognisedTrack(
            side=sides[0],
            author="Марина Соколова",
            model=model,
            replies=(
                reply(side=sides[0], ts_from=FIRST_AT, ts_to=3.10, text="Добрый день!"),
                reply(
                    side=sides[0],
                    ts_from=SECOND_AT,
                    ts_to=48.5,
                    text="Приёмку по договору закрываем тридцатого апреля.",
                ),
            ),
        ),
        RecognisedTrack(
            side=sides[1],
            author="Пётр Одинцов",
            model=model,
            replies=(reply(side=sides[1], ts_from=12.0, ts_to=18.4, text="Здравствуйте, слушаю."),),
        ),
    )

    uow = RecordingUoW()
    await record_transcript(
        uow,  # type: ignore[arg-type]
        tenant_id=TENANT,
        call_uuid=CALL,
        tracks=tracks,
        transcript_state="done",
    )
    return uow


# ---------------------------------------------------------------------------
# Проверки. Вынесены функциями, потому что ИМИ ЖЕ проверяются канарейки: гейт,
# чья канарейка проверяет КОПИЮ проверки, доказывает работу копии.
# ---------------------------------------------------------------------------


def assert_every_call_span_carries_an_address(inserts: list[tuple[str, tuple[Any, ...]]]) -> None:
    """Звено 13: у каждого записанного фрагмента звонка временной адрес ЕСТЬ."""
    assert inserts, "цепочка расшифровки не записала ни одного фрагмента"
    for sql, params in inserts:
        assert span_insert_source_kind(sql) == "call", (
            f"вставка фрагмента расшифровки перестала называть вид источника литералом "
            f"'call': {span_insert_source_kind(sql)!r} — гейт смотрит не на того писателя"
        )
        address = params[placeholder_index(sql, "ts_from")]
        assert address is not None, (
            f"спан {params[0]} (`source_kind='call'`) не имеет временного адреса: колонка "
            f"nullable, вставка не упадёт, и ссылка поведёт «в звонок» вместо момента "
            f"разговора — то есть дефект прочтётся как качество, а не как поломка"
        )
        assert isinstance(address, int | float), (
            f"спан {params[0]} (`source_kind='call'`) несёт адрес {address!r} типа "
            f"{type(address).__name__}: временной адрес — ЧИСЛО секунд, а не подпись"
        )


def assert_every_reply_carries_a_side(
    inserts: list[tuple[str, tuple[Any, ...]]], sides: tuple[str, ...]
) -> None:
    """Звено 14: у каждой записанной реплики сторона ЕСТЬ и она из перечня."""
    assert inserts, "цепочка расшифровки не записала ни одной реплики"
    for sql, params in inserts:
        side = params[value_index(sql, "side")]
        assert side is not None, (
            f"реплика {params[0]} звонка записана без стороны: текст на экране будет, "
            f"авторства не будет, и критерий 2 окажется закрытым наполовину"
        )
        assert side in sides, (
            f"реплика {params[0]} записана со стороной {side!r}, которой нет в закрытом "
            f"перечне {sides}: третьего плеча раздельная запись не порождает, и значение "
            f"вне перечня открыло бы дверь диаризации по смешанному файлу"
        )


# ---------------------------------------------------------------------------
# Звено 13
# ---------------------------------------------------------------------------


async def test_a_call_span_without_a_timecode_is_impossible() -> None:
    """Обе половины разом: адрес КЛАДЁТСЯ и он не ``None``.

    Проба срывом: подставить ``None`` на место ``ts_from`` в кортеже значений
    писателя — узел краснеет, а ``test_span_source_kind.py`` остаётся ЗЕЛЁНЫМ.
    Это и есть мера того, что звенья разные: вид источника и координата во
    времени ломаются по отдельности.
    """
    uow = await written()
    assert_every_call_span_carries_an_address(uow.inserts(SPAN_TABLE))


async def test_the_address_of_the_second_piece_is_its_own_and_not_the_first() -> None:
    """Адреса РАЗНЫЕ и растут — иначе гейт зелен у писателя-константы.

    Узел на «не ``None``» прошёл бы цепочка, присваивающая всем фрагментам один
    и тот же момент (например, начало записи): адрес был бы, ссылка вела бы в
    начало разговора, и на экране это исправная подпись.

    Ноль первой реплики утверждается ОТДЕЛЬНО: он законное значение, и гейт,
    написанный через истинность (``assert address``), покраснел бы ровно на нём —
    то есть на самом частом фрагменте, потому что приветствие распознаётся
    первым.
    """
    uow = await written()
    inserts = uow.inserts(SPAN_TABLE)
    addresses = [params[placeholder_index(sql, "ts_from")] for sql, params in inserts]
    assert addresses[0] == FIRST_AT, (
        f"адрес первого фрагмента {addresses[0]!r}, а реплика началась на {FIRST_AT}: "
        "ноль — законное значение, и подменять его нечем"
    )
    assert len(set(addresses)) == len(addresses), (
        f"адреса фрагментов повторяются: {addresses} — писатель раздаёт константу, "
        "и ссылка на любой фрагмент ведёт в одно и то же место"
    )
    assert addresses == sorted(addresses), (
        f"адреса фрагментов не растут: {addresses} — лента реплик собрана не по времени"
    )
    assert SECOND_AT in addresses, (
        f"адреса {addresses} не содержат момента второй реплики {SECOND_AT}: фрагмент, "
        "стоящий не в начале записи, потерял свой адрес"
    )


def test_an_email_span_without_a_timecode_is_legal() -> None:
    """ОБРАТНАЯ сторона звена 13: у письма адреса нет, и это НЕ красный.

    Почтовая цепочка не называет колонку вовсе — то есть ``ts_from`` остаётся
    ``NULL`` по построению, а не по забывчивости. Гейт, краснеющий на письме,
    остановил бы весь продукт и был бы «починен» снятием: вместе с ним исчезло бы
    звено 13, ради которого всё это написано.

    Утверждается ОТСУТСТВИЕ колонки, а не «значение пусто»: колонка, названная в
    почтовой вставке, означала бы, что кто-то собирается её заполнять, — и вопрос
    «чем именно» обязан возникнуть в тот же день.
    """
    from corecrm.app.mail import ingest

    sql = " ".join(ingest._INSERT_SPAN_SQL.split())
    assert span_insert_source_kind(sql) == "email", sql
    with pytest.raises(ValueError, match="ts_from"):
        value_index(sql, "ts_from")
    with pytest.raises(ValueError, match="ts_to"):
        value_index(sql, "ts_to")


# ---------------------------------------------------------------------------
# Звено 14
# ---------------------------------------------------------------------------


async def test_a_call_reply_without_a_side_is_impossible() -> None:
    """Обе половины разом: сторона КЛАДЁТСЯ и она из закрытого перечня.

    Перечень читается у ревизии ``0031`` (:func:`declared_sides`), а не
    набирается здесь: набранный заново, он совпадал бы с самим собой всегда — в
    том числе в день, когда в миграцию допишут третье значение.
    """
    uow = await written()
    assert_every_reply_carries_a_side(uow.inserts(REPLY_TABLE), declared_sides())


async def test_both_sides_of_the_conversation_reach_the_replies() -> None:
    """Стороны РАЗНЫЕ: у записи два плеча, и оба обязаны быть видны.

    Узел на «сторона есть» прошла бы цепочка, приписывающая все реплики одному
    плечу. На экране это выглядит разговором одного человека с самим собой, и
    критерий 2 («видит, КТО из двух сторон говорит») закрыт не был бы.
    """
    uow = await written()
    inserts = uow.inserts(REPLY_TABLE)
    sides = [params[value_index(sql, "side")] for sql, params in inserts]
    assert set(sides) == set(declared_sides()), (
        f"в записанных репликах стороны {sorted(set(sides))}, а плеч у разговора "
        f"{sorted(declared_sides())}: одно плечо потерялось между дорожкой и строкой"
    )


def test_the_closed_set_of_sides_has_exactly_two_values() -> None:
    """Перечень сторон — ДВА значения, и это утверждается числом.

    Сторона есть свойство ДОРОЖКИ раздельной записи, а не догадка о голосе.
    Третье значение (``unknown``) открыло бы дверь диаризации по смешанному
    файлу, запрещённой фазой прямым текстом, — и открыло бы её не решением, а
    строкой в миграции.
    """
    assert declared_sides() == ("client", "internal"), declared_sides()


# ---------------------------------------------------------------------------
# Канарейки: гейт, зелёный без своей проверки, гейтом не является
# ---------------------------------------------------------------------------


def test_the_gate_reddens_on_a_planted_call_span_without_an_address() -> None:
    """Подсаженный фрагмент звонка БЕЗ адреса красит звено 13.

    Проверяется ТА ЖЕ функция, которой пользуется живой узел, а не её копия:
    канарейка, проверяющая копию проверки, доказывает работу копии. Этот довод
    применялся в дереве уже трижды.
    """
    planted = (
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, ts_from, ts_to, quote, text, created_at)"
        " values (%s, %s, 'call', %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s, %s, now())"
    )
    params = (CALL, TENANT, INTERACTION, 0, "2", CLIENT, 0, 12, None, None, "…", "…")
    with pytest.raises(AssertionError, match="не имеет временного адреса"):
        assert_every_call_span_carries_an_address([(planted, params)])

    # И на подписи вместо числа — тоже: строка «12:04» прошла бы проверку на
    # «не None» и сделала бы сервер вторым мнением о том, как выглядит момент.
    as_text = (*params[:8], "12:04", None, "…", "…")
    with pytest.raises(AssertionError, match="ЧИСЛО секунд"):
        assert_every_call_span_carries_an_address([(planted, as_text)])

    # Пустой список — тоже красный: гейт, зелёный на нуле вставок, молчит ровно
    # у цепочки, которая перестала писать фрагменты вовсе.
    with pytest.raises(AssertionError, match="ни одного фрагмента"):
        assert_every_call_span_carries_an_address([])


def test_the_gate_reddens_on_a_planted_reply_without_a_side() -> None:
    """Подсаженная реплика БЕЗ стороны и реплика с ТРЕТЬЕЙ стороной красят звено 14."""
    planted = (
        "insert into app.call_reply"
        " (id, tenant_id, transcript_id, side, author, ts_from, ts_to, char_from, char_to, text)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    )
    empty = (CALL, TENANT, CALL, None, "Марина", 0.0, 3.1, 0, 12, "Добрый день!")
    with pytest.raises(AssertionError, match="без стороны"):
        assert_every_reply_carries_a_side([(planted, empty)], declared_sides())

    third = (*empty[:3], "unknown", *empty[4:])
    with pytest.raises(AssertionError, match="закрытом перечне"):
        assert_every_reply_carries_a_side([(planted, third)], declared_sides())

    with pytest.raises(AssertionError, match="ни одной реплики"):
        assert_every_reply_carries_a_side([], declared_sides())


async def test_the_gate_reddens_on_a_live_run_with_a_third_side() -> None:
    """И на ЖИВОМ прогоне тоже: третья сторона доезжает до вставки невредимой.

    Канарейка на подсаженном кортеже доказывает работу ПРОВЕРКИ. Эта доказывает,
    что проверке есть что ловить: писатель стороны не валидирует (валидирует
    CHECK базы), значит значение вне перечня доедет до строки — и гейт обязан
    остановить его на прогоне, а не на живом кластере заказчика.
    """
    uow = await written(sides=("client", "unknown"))
    with pytest.raises(AssertionError, match="закрытом перечне"):
        assert_every_reply_carries_a_side(uow.inserts(REPLY_TABLE), declared_sides())


def test_the_local_reader_agrees_with_the_shared_one() -> None:
    """Две арифметики позиции сходятся на ОДНОЙ вставке — иначе разъедутся молча.

    ``placeholder_index`` привязан регулярным выражением к
    ``public.content_span``; :func:`value_index` не привязан ни к чему. Разойдись
    они, гейт реплики читал бы соседнюю колонку и краснел бы не по своему
    предмету — или, что хуже, зеленел бы.
    """
    from corecrm.app.telephony import transcript

    sql = " ".join(transcript._INSERT_SPAN_SQL.split())
    for column in ("ts_from", "ts_to", "char_from", "char_to", "quote"):
        assert value_index(sql, column) == placeholder_index(sql, column), column
    # Литерал позиции параметра не имеет — обе формы обязаны отказать, а не
    # вернуть номер соседа.
    with pytest.raises(ValueError, match="литерал"):
        value_index(sql, "source_kind")


def test_the_reader_of_the_revision_finds_a_planted_set_and_not_its_prose() -> None:
    """Разбор ревизии читает ОБЪЯВЛЕНИЕ, а не текст про него.

    Без канарейки :func:`declared_sides` была бы зелена и в день, когда перечень
    переименуют: ``LookupError`` виден, а вот молчаливое чтение докстроки, в
    которой перечислены те же два слова, — нет.
    """
    tree = ast.parse("\"\"\"CALL_SIDES = ('client', 'internal', 'unknown')\"\"\"\n")
    assert not [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "CALL_SIDES" for target in node.targets
        )
    ], "разбор принял докстроку за объявление"
    assert _REVISION.exists(), f"ревизии {_REVISION.name} нет — дом перечня сторон исчез"


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Пять утверждений раздела границы стоят под узлом, а не в прозе."""
    doc = __doc__ or ""
    _, _, halves = doc.partition("ДВЕ ПОЛОВИНЫ")
    assert "ЖИВЫМ прогоном" in halves, "довод про живой прогон исчез"
    assert "nullable" in halves, "довод про None в кортеже исчез"
    assert "ПО ИМЕНИ КОЛОНКИ" in halves, "правило чтения позиции исчезло"

    _, _, boundary = doc.partition("ГРАНИЦА ГЕЙТА")
    assert "не смотрит на сид" in boundary, "слепая зона названа не была"
    assert "ЗАКОНЕН" in boundary, "обратная сторона звена 13 названа не была"
    assert "ЕДИНИЦУ" in boundary, "чужой предмет (единица) назван не был"
