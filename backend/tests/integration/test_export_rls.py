"""DATA-05, главный узел плана ``10-12``: рубеж изоляции ВНУТРИ ПОТОКА.

**Это единственное место фазы, где рубеж можно потерять МОЛЧА, и замер
объясняет почему** (``10-RESEARCH § 3.2``). Оба существующих
``StreamingResponse`` в дереве (``api/telephony.py``, ``api/documents.py``)
отдают БАЙТЫ ИЗ ХРАНИЛИЩА и делают это ПОСЛЕ закрытия транзакции:
``unit_of_work`` открывается, отдаёт метаданные, закрывается — и только потом
открывается файловый дескриптор. Выгрузка среза — первая поверхность продукта,
которой понадобилось держать транзакцию открытой во время отдачи ТЕЛА, и
причина механическая: тенант-контекст ставится ``set_config(…, is_local=true)``
и действует РОВНО ОДНУ транзакцию.

Значит форма прецедента («взять данные, закрыть транзакцию, стримить») здесь
неприменима буквально, а написанная по образцу выгрузка отдала бы **пустой
файл либо чужие строки** — и ни один узел на «файл скачался» этого не заметил
бы.

**ПРОБА СРЫВОМ ДВОЙНАЯ, И ОБЕ ПОЛОВИНЫ ОБЯЗАТЕЛЬНЫ.** Половина (а) — вынести
генератор ЗА ``async with``: узел обязан покраснеть. Половина (б) — прогнать ту
же выгрузку под актором, видящим ВСЕ сорок: узел на «три строки» обязан
покраснеть ДРУГИМ текстом. Половина (б) показывает, что узел меряет РУБЕЖ, а
не длину файла; без неё он зелен у выгрузки, которая просто отдала мало строк.
Обе половины живут здесь ПОСТОЯННЫМИ узлами, а не разовыми прогонами.

**ОБЕ ПОЛОВИНЫ НАКРЫВАЮТ ВСЕ ПЯТЬ ПОВЕРХНОСТЕЙ, а не две (закрытие
``D-10-35``).** Половина (а) параметризована ЗАКРЫТЫМ СПИСКОМ
:data:`~corecrm.app.exports.EXPORTABLE_SURFACES` — то есть шестая поверхность,
заведённая завтра, попадёт под пробу молча, а не будет забыта. Перед самой
пробой каждый параметр доказывает ПРЕДПОСЫЛКУ: тот же срез ВНУТРИ транзакции
отдаёт хотя бы одну строку. Без предпосылки утверждение «вне транзакции строк
нет» зелено у выгрузки, которой нечего было отдавать, — и вся половина (а)
превратилась бы в тавтологию ровно в тот день, когда фикстура перестанет
класть данные. Половина (б) у трёх срезовых поверхностей своя: у них число
СТРОК от актора не зависит (строка на стадию, строка на вид записи, строка на
человека), поэтому разными обязаны быть ЧИСЛА В СТРОКАХ — и узлы ниже сверяют
именно их.

Узлы считают строки ОТВЕТА, а не результат запроса: предмет — байты, дошедшие
до браузера. Проверка на уровне запроса зелена и у ручки, которая читает вне
транзакции.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final
from urllib.parse import quote

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL, TOO_MANY_EXPORTS_DETAIL
from corecrm.app.commands.base import FEED_SOURCE_KINDS
from corecrm.app.exports import (
    EXPORT_SLOTS,
    EXPORTABLE_SURFACES,
    MAX_CONCURRENT_EXPORTS,
    Slice,
    csv_chunks,
    format_cell,
    stream_rows,
)
from corecrm.app.imports.parse import csv_records, decode_csv, table
from corecrm.app.queries.clients import CLIENT_EXPORT_HEADER, clients_export
from corecrm.app.queries.deals import DEAL_EXPORT_HEADER, board_export
from corecrm.app.queries.reports import (
    ACTIVITY_EXPORT_HEADER,
    ACTIVITY_LEVEL_CHANNELS,
    ACTIVITY_LEVEL_KINDS,
    FUNNEL_EXPORT_HEADER,
    LOAD_EXPORT_HEADER,
    STALE_AFTER_DAYS,
    Window,
    activity_export,
    funnel_export,
    load_export,
)
from tests.integration import (
    test_agent_metrics,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_deal_board,
    test_report_activity,
    test_report_load,
    test_rls,
    test_stage_commands,
)

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner

database = test_rls.database
pipelines = test_stage_commands.pipelines
a_board = test_deal_board.a_board
a_deal = test_deal_board.a_deal
a_client_of = test_agent_metrics.a_client_of
human_actor_with_caps = test_agent_shadow.human_actor_with_caps
a_record = test_report_activity.a_record
a_correspondence = test_report_activity.a_correspondence
a_task_for = test_report_load.a_task_for

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Контур пробы: сорок карточек в контуре, спрашивающему видно три.
#: Числа РАЗНЫЕ и СТРОГО: на контуре, где видно всё, узел рубежа зелен и без
#: рубежа — это и есть довод за половину (б).
MINE: Final = 3
ALL: Final = 40

#: Четыре стадии. Сорок сделок раскладываются по десять, чтобы ни одна колонка
#: доски не упёрлась в окно (``DEFAULT_WINDOW = 40``) — иначе узел равенства
#: последовательностей сравнивал бы выгрузку с УСЕЧЁННОЙ доской.
STAGES: Final[tuple[str, ...]] = ("Переговоры", "Договор", "Согласование", "Первый контакт")


def rows_of(raw: bytes) -> list[tuple[object, ...]]:
    """Строки ФАЙЛА — через наш собственный разбор, а не через ``split``.

    Разбор ``split(";")`` не знает про кавычки и перевод строки внутри
    значения, то есть посчитал бы строки неверно ровно на тех данных, ради
    которых кавычки и нужны.
    """
    return [row.values for row in table(csv_records(decode_csv(raw))).rows]


def header_of(raw: bytes) -> tuple[str, ...]:
    return table(csv_records(decode_csv(raw))).header


def kinds_sum(raw: bytes) -> int:
    """Сумма ВЕРХНЕГО уровня файла «Активности» — числа записей по видам.

    Суммируется ровно один уровень: сложив оба, узел посчитал бы письмо дважды
    (оно одновременно является перепиской и приехало почтой) — ровно то, ради
    чего уровни и разведены.
    """
    return sum(int(str(row[4])) for row in rows_of(raw) if str(row[2]) == ACTIVITY_LEVEL_KINDS)


def channels_of(raw: bytes) -> set[str]:
    """Подписи каналов НИЖНЕГО уровня файла «Активности»."""
    return {str(row[3]) for row in rows_of(raw) if str(row[2]) == ACTIVITY_LEVEL_CHANNELS}


def forty_deals(
    owner: psycopg.Connection[TupleRow], pipelines: Contour
) -> tuple[uuid.UUID, list[str]]:
    """Сорок сделок: три на карточке менеджера, тридцать семь на карточке админа.

    Даты перехода разложены НЕ по порядку заведения: иначе порядок доски
    совпал бы с порядком вставки, и узел равенства последовательностей был бы
    зелен у выгрузки без ``order by`` вовсе.
    """
    pipeline_id, stages = a_board(owner, pipelines, STAGES)
    mine_card = a_client_of(owner, pipelines, pipelines.manager.user_id, short_name="Моя")
    theirs_card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Чужая")
    now = datetime.now(UTC)

    titles: list[str] = []
    for index in range(ALL):
        title = f"Сделка {index:02d}"
        titles.append(title)
        a_deal(
            owner,
            pipelines,
            client_id=mine_card if index < MINE else theirs_card,
            pipeline_id=pipeline_id,
            stage_id=stages[STAGES[index % len(STAGES)]],
            amount=Decimal("450000.50") if index % 3 else None,
            currency="RUB" if index % 3 else None,
            # Перемешано намеренно: 17, 3, 29, … вместо убывающей вставки.
            entered_at=now - timedelta(minutes=(index * 17) % ALL),
            title=title,
        )
    return pipeline_id, titles


#: Записей ленты на карточке менеджера и на карточке администратора.
#: СТРОГО разные: на контуре, где видно всё, узел рубежа зелен и без рубежа.
MY_RECORDS: Final = 2
THEIR_RECORDS: Final = 5


def a_contour_of_records(
    owner: psycopg.Connection[TupleRow], pipelines: Contour
) -> tuple[uuid.UUID, uuid.UUID]:
    """Лента на двух карточках: две записи у менеджера, пять у админа.

    Каналы переписки РАЗНЫЕ (``email`` против ``telegram``/``call``), иначе
    нижний уровень среза совпал бы у обоих акторов и половина (б) ослепла бы на
    нём: сумма верхнего уровня разошлась бы, а состав нижнего — нет.
    """
    mine = a_client_of(owner, pipelines, pipelines.manager.user_id, short_name="Моя лента")
    theirs = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Чужая лента")
    a_record(owner, pipelines, client_id=mine, kind="note")
    a_correspondence(owner, pipelines, client_id=mine, channel="email")
    for index in range(THEIR_RECORDS):
        a_correspondence(
            owner, pipelines, client_id=theirs, channel=("telegram", "call")[index % 2]
        )
    return mine, theirs


#: Сколько строк выходит из генератора, вынесенного ЗА транзакцию, у среза
#: «Активность», — и это ЗАМЕР 2026-09-27, а не послабление.
#:
#: У четырёх поверхностей из пяти наружу не выходит НИ ОДНОЙ строки: их скелет
#: строится из таблиц тенанта (``app.stage``, ``app.user_subtree``,
#: ``public.client``), и без ``SET LOCAL app.tenant_id`` политика отсекает всё.
#: У «Активности» скелет верхнего уровня строится из ПАРАМЕТРА —
#: ``unnest(%(kinds)s::text[]) left join visible``, — и это ровно то, чем вид
#: записи остаётся СТРОКОЙ при нуле. Параметр от тенант-контекста не зависит,
#: поэтому наружу выходят четыре строки НУЛЕЙ: ``visible`` пуст, нижнего уровня
#: нет вовсе, ни одного числа тенанта в файле нет.
#:
#: Утверждение «ноль строк», написанное на все пять, покрасило бы узел на
#: ИСПРАВНОМ продукте — и было бы «починено» снятием проверки. Поэтому у
#: «Активности» проверяется то, что здесь несущее: строки есть, ДАННЫХ в них
#: нет.
ACTIVITY_SKELETON: Final = len(FEED_SOURCE_KINDS)


def a_wide_window() -> Window:
    """Период, накрывающий всё, что кладут узлы: три года назад — завтра."""
    today = date.today()
    return Window(since=today - timedelta(days=3 * 365), until=today + timedelta(days=1))


def export_cuts(window: Window) -> dict[str, Slice]:
    """Срез каждой ОБЪЯВЛЕННОЙ поверхности — по имени из закрытого списка.

    Карта существует затем, чтобы проба срывом параметризовалась
    :data:`~corecrm.app.exports.EXPORTABLE_SURFACES`, а не своим перечнем:
    перечень, набранный здесь, совпал бы с самим собой всегда — в том числе в
    день, когда поверхностей станет шесть. Узел
    :func:`test_the_slice_of_each_surface_is_in_the_closed_list` сверяет ключи
    карты с закрытым списком на РАВЕНСТВО, и пропущенная поверхность краснеет
    там, а не молчит здесь.
    """
    return {
        "clients": clients_export(responsible=None, query=None),
        "deals": board_export(responsible=None, stage=None),
        # У «Воронки» аргумента окна нет (она снимок), и окно сюда не едет —
        # ровно как у «Нагрузки». Карта остаётся параметризованной окном ради
        # «Активности»: срез с периодом в списке один.
        "reports.funnel": funnel_export(),
        "reports.activity": activity_export(window),
        "reports.load": load_export(),
    }


# ---------------------------------------------------------------------------
# ГЛАВНЫЙ УЗЕЛ: три строки из сорока, посчитанные В ОТВЕТЕ
# ---------------------------------------------------------------------------


async def test_the_export_of_a_narrowed_actor_carries_three_rows_of_forty(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-10-12-01: выгрузка отдаёт РОВНО ТО, ЧТО ВИДНО (P10-26).

    Сорок карточек в контуре, менеджеру видно три. В файле обязаны оказаться
    заголовок и ТРИ строки данных — и посчитаны они в БАЙТАХ ОТВЕТА, а не в
    результате запроса.

    **Отказ РАЗЛИЧАЕТ две поломки, и это не украшение.** Обе половины пробы
    срывом приводят сюда же, и текст обязан называть РАЗНОЕ: ноль строк —
    транзакция закрылась до первого куска; больше трёх — узел меряет длину
    файла, а не рубеж. Одинаковый текст на две разные поломки стоил бы часа
    в тот день, когда одна из них вернётся.
    """
    forty_deals(owner, pipelines)
    await login(client, pipelines.manager)

    answer = await client.get("/api/deals/export")
    assert answer.status_code == 200, answer.text

    rows = rows_of(answer.content)
    assert header_of(answer.content) == DEAL_EXPORT_HEADER
    if len(rows) == 0:
        raise AssertionError(
            "файл дошёл ПУСТЫМ при 200 и правильных заголовках: генератор читает "
            "вне транзакции, где set_config('app.tenant_id', …, true) уже снят. "
            "Это и есть МОЛЧАЛИВАЯ потеря рубежа — ни одного признака отказа"
        )
    assert len(rows) == MINE, (
        f"выгрузка отдала {len(rows)} строк вместо {MINE}: в файле оказались "
        f"карточки, которых спрашивающему не видно (P10-26, D-18). Рубеж "
        f"видимости обязан уважать СЕРВЕР, а не фронтенд"
    )
    assert {str(row[1]) for row in rows} == {"Моя"}, "в файле чужие карточки"


async def test_the_same_export_under_the_wide_actor_carries_all_forty(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ПОЛОВИНА (б) ПРОБЫ СРЫВОМ, сделанная постоянным узлом.

    Тот же файл, тот же адрес, ДРУГОЙ актор — администратор видит всё
    поддерево. Сорок строк вместо трёх.

    Без этой половины узел выше зелен у выгрузки, которая просто отдала мало
    строк: «три» неотличимо от «сломалось и отдало три». Здесь предъявлено,
    что число меняется ВМЕСТЕ С РУБЕЖОМ, а не вместе с длиной файла.
    """
    forty_deals(owner, pipelines)
    await login(client, pipelines.admin)

    answer = await client.get("/api/deals/export")
    assert answer.status_code == 200, answer.text

    rows = rows_of(answer.content)
    assert len(rows) == ALL, (
        f"администратор получил {len(rows)} строк вместо {ALL} — сломана "
        f"фикстура контура, а не рубеж"
    )
    assert {str(row[1]) for row in rows} == {"Моя", "Чужая"}


@pytest.mark.parametrize("surface", sorted(EXPORTABLE_SURFACES))
async def test_a_generator_written_outside_the_transaction_gives_nothing(
    database: Database,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    surface: str,
) -> None:
    """ПОЛОВИНА (а) ПРОБЫ СРЫВОМ, сделанная постоянным узлом, — на ВСЕ ПЯТЬ.

    Форма прецедента телефонии, написанная здесь буквально: открыть
    транзакцию, ЗАХВАТИТЬ соединение замыканием, выйти из ``async with`` и
    только потом начать отдавать байты. Генератор обязан УПАСТЬ либо вернуть
    НОЛЬ строк — и узел утверждает именно это, называя причину.

    ``set_config('app.tenant_id', …, true)`` живёт ровно транзакцию (утверждение
    2 докстроки ``adapters/db/uow.py``), а именованный курсор объявлен
    ``DECLARE`` в ней же. Ни одной строки после её закрытия из него не выйдет —
    и это единственный способ показать, что правило соблюдено НЕ случайно.

    **Параметр — ЗАКРЫТЫЙ СПИСОК поверхностей, а не перечень узла** (закрытие
    ``D-10-35``): три срезовые ручки приехали позже двух первых, и проба,
    набранная именем одной из них, накрыла бы ровно то, о чём помнил
    исполнитель. Здесь она накроет и шестую, если та когда-нибудь заведётся.

    **Предпосылка проверяется ПЕРЕД пробой, и это не украшение.** «Вне
    транзакции строк нет» зелено и у среза, которому нечего было отдать;
    утверждение получает смысл только после того, как тот же срез ВНУТРИ
    транзакции отдал хотя бы одну строку.

    **У «Активности» исход пробы ДРУГОЙ, и он измерен** (:data:`ACTIVITY_SKELETON`):
    наружу выходят четыре строки нулей, потому что скелет верхнего уровня
    строится из параметра, а не из таблицы тенанта. Предмет узла от этого не
    меняется — данных тенанта наружу не вышло, — но формулировка «ноль строк»
    была бы там ЛОЖНОЙ и покрасила бы исправный продукт.

    Пул здесь СВОЙ (фикстура ``database``, ``max_size=1``): соединение,
    которым воспользовались после возврата в пул, продуктовому пулу не
    достаётся.
    """
    forty_deals(owner, pipelines)
    a_contour_of_records(owner, pipelines)
    actor = human_actor_with_caps(pipelines.admin.user_id, pipelines.tenant_id)
    cut = export_cuts(a_wide_window())[surface]

    async with database.unit_of_work(actor) as connection:
        premise = [
            chunk
            async for chunk in csv_chunks(
                cut.header, stream_rows(connection, cut.sql, cut.params, name="предпосылка")
            )
        ]
    inside = "".join(premise).encode("utf-8")
    assert rows_of(inside), (
        f"срез «{surface}» ВНУТРИ транзакции не отдал ни одной строки: проба ниже "
        f"стала бы тавтологией — «вне транзакции пусто» верно и для пустого среза"
    )
    if surface == "reports.activity":
        # У «Активности» непустой файл предпосылкой НЕ является: четыре строки
        # скелета выходят и без единой видимой записи (см. ACTIVITY_SKELETON).
        # Предпосылка здесь — ЧИСЛА, а не строки.
        assert kinds_sum(inside) > 0, (
            "внутри транзакции срез «Активность» не насчитал ни одной записи: "
            "проба ниже сравнивала бы нули с нулями"
        )

    # Та самая форма, которую запрещает план: генератор объявлен ВНУТРИ блока,
    # но ОТДАЁТСЯ наружу — то есть исполняется уже после ``__aexit__``.
    async with database.unit_of_work(actor) as connection:
        leaked = csv_chunks(
            cut.header, stream_rows(connection, cut.sql, cut.params, name="проба_срывом")
        )

    try:
        chunks = [chunk async for chunk in leaked]
    except Exception as broken:
        # Предмет узла — ЛЮБОЙ отказ: «упало» и «отдало ноль строк» оба
        # означают, что рубеж на месте. ЗАМЕРЕНО 2026-09-27: на этом дереве
        # исход ВТОРОЙ — ноль строк, 200 и правильные заголовки. Именно
        # поэтому ветка отказа здесь есть, но не является ожиданием.
        assert broken, "генератор вне транзакции упал — это законный исход пробы"
        return

    outside = "".join(chunks).encode("utf-8")
    rows = rows_of(outside)
    if surface == "reports.activity":
        assert [str(row[2]) for row in rows] == [ACTIVITY_LEVEL_KINDS] * ACTIVITY_SKELETON, (
            f"вне транзакции «Активность» отдала {len(rows)} строк и среди них есть "
            f"нижний уровень: переписка тенанта вышла наружу без его контекста"
        )
        assert kinds_sum(outside) == 0, (
            f"вне транзакции «Активность» насчитала {kinds_sum(outside)} записей. "
            f"Это и есть МОЛЧАЛИВАЯ потеря рубежа: контекст тенанта снят, а числа идут"
        )
        return
    assert rows == [], (
        f"генератор среза «{surface}», вынесенный за unit_of_work, отдал "
        f"{len(rows)} строк. Это и есть МОЛЧАЛИВАЯ потеря рубежа: контекст "
        f"тенанта снят, а байты идут"
    )


# ---------------------------------------------------------------------------
# Охват и порядок
# ---------------------------------------------------------------------------


async def test_the_export_covers_exactly_what_the_reading_says(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пункт 8 § Density Acceptance: число строк файла равно строке охвата.

    Фасет «Ответственный» СУЖАЕТСЯ — иначе проба проверяет выгрузку, а не
    рубеж: на несужённом фасете число строк равно числу сделок контура, и
    совпадение ничего не говорит.

    Строка охвата на экране («Выгрузится то, что видно сейчас: {N}») печатается
    из тех же чисел, что отдаёт чтение доски: сумма ``deal_count`` по колонкам.
    """
    forty_deals(owner, pipelines)
    await login(client, pipelines.admin)

    narrowed = {"responsible": str(pipelines.manager.user_id)}
    board = await client.get("/api/deals", params=narrowed)
    assert board.status_code == 200, board.text
    coverage = sum(column["deal_count"] for column in board.json()["stages"])

    answer = await client.get("/api/deals/export", params=narrowed)
    assert answer.status_code == 200, answer.text
    assert len(rows_of(answer.content)) == coverage == MINE, (
        f"файл несёт {len(rows_of(answer.content))} строк, а чтение обещало {coverage}"
    )

    wide = await client.get("/api/deals/export")
    assert len(rows_of(wide.content)) == ALL, "сужение фасета не изменило выгрузку"


async def test_the_order_of_the_export_equals_the_order_of_the_board(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ВМЕСТО СНЯТОЙ КАНАРЕЙКИ ``10-09``: равенство ПОСЛЕДОВАТЕЛЬНОСТЕЙ.

    Канарейка требовала, чтобы у ``BOARD_ORDER`` был ровно один
    файл-потребитель, и текст её называл план-владельца — ``10-12``. Второй
    законный потребитель приехал, и канарейка снимается ВМЕСТЕ с появлением
    замены: две разные сортировки одного списка — это два ответа на один
    вопрос (``10-UI-SPEC``, открытый вопрос 9).

    Канарейка, снятая БЕЗ замены, снимает и правило.
    """
    forty_deals(owner, pipelines)
    await login(client, pipelines.admin)

    board = await client.get("/api/deals")
    assert board.status_code == 200, board.text
    expected = [item["title"] for column in board.json()["stages"] for item in column["items"]]
    assert len(expected) == ALL, "колонка упёрлась в окно — сравнивать не с чем"

    answer = await client.get("/api/deals/export")
    assert [str(row[0]) for row in rows_of(answer.content)] == expected, (
        "порядок выгрузки разошёлся с порядком доски"
    )
    # Порядок НЕ совпадает с порядком заведения: иначе равенство выше было бы
    # зелено у выгрузки вовсе без ``order by``.
    assert expected != sorted(expected), "фикстура не перемешала даты — узел бессилен"


# ---------------------------------------------------------------------------
# Заголовки, право, потолок
# ---------------------------------------------------------------------------


async def test_the_headers_encode_the_russian_filename_and_forbid_sniffing(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``Content-Disposition`` кодирует русское имя; ``nosniff`` присутствует.

    Форма ``api/telephony.py::_attachment`` дословно и по той же причине: имя
    файла едет в заголовок, а заголовок разбирает клиент.
    """
    a_board(owner, pipelines, STAGES)
    await login(client, pipelines.admin)

    answer = await client.get("/api/deals/export")
    disposition = answer.headers["content-disposition"]
    assert disposition.startswith("attachment; filename*=UTF-8''"), disposition
    assert "Воронка" not in disposition, "русское имя уехало в заголовок незакодированным"
    assert quote("Воронка", safe="") in disposition, disposition
    assert re.search(r"\d{4}-\d{2}", disposition), "в имени файла нет месяца среза"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["content-type"].startswith("text/csv")


async def test_the_export_refuses_without_the_right(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без права — существующая форма отказа. Своего текста выгрузка не заводит."""
    a_board(owner, pipelines, STAGES)
    owner.execute(
        "delete from app.role_capability as rc using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        "   and r.tenant_id = %s and r.code = 'manager' and rc.capability = 'client:read'",
        (pipelines.tenant_id,),
    )
    await login(client, pipelines.manager)

    # ПЯТЬ адресов, а не два: у трёх срезовых ручек право ТО ЖЕ, что у чтения
    # среза, и отдельного «права выгружать» продукт не заводит — оно было бы
    # декоративным (дословный довод `api/reports.py`).
    for path in (
        "/api/deals/export",
        "/api/clients/export",
        "/api/reports/funnel/export",
        "/api/reports/activity/export",
        "/api/reports/load/export",
    ):
        answer = await client.get(path)
        assert answer.status_code == 403, f"{path}: {answer.text}"
        assert answer.json()["detail"] == FORBIDDEN_DETAIL


async def test_the_ceiling_answers_429_and_says_so_in_russian(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Потолок одновременных выгрузок даёт ОБЪЯВЛЕННЫЙ отказ, а не ожидание.

    Слоты занимаются напрямую: потолок — счётчик ПРОЦЕССА, и три настоящих
    параллельных скачивания проверяли бы планировщик asyncio, а не правило.
    """
    a_board(owner, pipelines, STAGES)
    await login(client, pipelines.admin)

    for _ in range(MAX_CONCURRENT_EXPORTS):
        EXPORT_SLOTS.take()
    try:
        answer = await client.get("/api/deals/export")
    finally:
        for _ in range(MAX_CONCURRENT_EXPORTS):
            EXPORT_SLOTS.give_back()

    assert answer.status_code == 429, answer.text
    assert answer.json()["detail"] == TOO_MANY_EXPORTS_DETAIL
    assert not re.search(r"[A-Za-z]", TOO_MANY_EXPORTS_DETAIL), "латиница в слове интерфейса"

    # Слот ВОЗВРАЩАЕТСЯ: после отпускания та же ручка отвечает файлом.
    assert EXPORT_SLOTS.taken == 0
    again = await client.get("/api/deals/export")
    assert again.status_code == 200, again.text
    assert EXPORT_SLOTS.taken == 0, "слот не вернулся после отданного файла"


# ---------------------------------------------------------------------------
# Вторая поверхность закрытого списка: список клиентов
# ---------------------------------------------------------------------------


async def test_the_client_export_respects_the_same_boundary_and_facets(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Экран 2: те же фасеты, что у чтения, и ни одного сверх (P10-26)."""
    a_client_of(owner, pipelines, pipelines.manager.user_id, short_name="Моя")
    for index in range(4):
        a_client_of(owner, pipelines, pipelines.admin.user_id, short_name=f"Чужая {index}")
    await login(client, pipelines.manager)

    answer = await client.get("/api/clients/export")
    assert answer.status_code == 200, answer.text
    assert header_of(answer.content) == CLIENT_EXPORT_HEADER
    names = {str(row[0]) for row in rows_of(answer.content)}
    assert names == {"Моя"}, f"в файле карточки, которых менеджеру не видно: {sorted(names)}"

    await login(client, pipelines.admin)
    whole = await client.get("/api/clients/export")
    assert len(rows_of(whole.content)) == 5, "администратор не видит поддерево"

    narrowed = await client.get(
        "/api/clients/export", params={"responsible": str(pipelines.manager.user_id)}
    )
    assert {str(row[0]) for row in rows_of(narrowed.content)} == {"Моя"}

    found = await client.get("/api/clients/export", params={"q": "Чужая 2"})
    assert len(rows_of(found.content)) == 1, "фасет поиска выгрузку не сужает"


async def test_the_client_export_drops_the_absorbed_card_just_as_the_screen_does(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``P10-26``: файл совпадает с ЭКРАНОМ, а не является его расширенной версией.

    Поглощённая карточка уходит из списка (``10-24``), и выгрузка обязана уйти
    вместе с ним. Забытый здесь второй предикат дал бы файл, в котором один
    клиент считается дважды, — и заметить это можно было бы только сверкой
    файла с экраном руками.

    **Узел сверяет ДВЕ поверхности, а не одну.** Утверждение «в файле нет» без
    «на экране нет» зелено у выгрузки, которая просто отдала меньше строк, чем
    чтение; пара говорит именно то, что говорит ``P10-26``.

    Признак ставится МИМО шины — предмет узла ЧТЕНИЕ, и объединение здесь есть
    подготовка контура, а не проверяемое поведение (форма ``seed_absorbable``).
    """
    keep = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Сохранённая")
    absorbed = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Поглощённая")
    owner.execute(
        "update public.client set merged_into_id = %s, merged_at = now() where id = %s",
        (keep, absorbed),
    )
    await login(client, pipelines.admin)

    answer = await client.get("/api/clients/export")
    assert answer.status_code == 200, answer.text
    in_file = {str(row[0]) for row in rows_of(answer.content)}
    assert "Поглощённая" not in in_file, (
        f"поглощённая карточка попала в выгрузку: {sorted(in_file)}. Файл обязан "
        f"совпадать с экраном, а не быть его расширенной версией"
    )
    assert "Сохранённая" in in_file, "выгрузка потеряла ОБЕ карточки пары"

    page = await client.get("/api/clients", params={"limit": 100})
    assert page.status_code == 200, page.text
    on_screen = {item["short_name"] for item in page.json()["items"]}
    assert in_file == on_screen, (
        f"файл и экран разошлись: только в файле {sorted(in_file - on_screen)}, "
        f"только на экране {sorted(on_screen - in_file)}"
    )


# ---------------------------------------------------------------------------
# Форма обеих ручек: транзакция ВНУТРИ тела, а не вокруг возврата
# ---------------------------------------------------------------------------


def test_both_handles_open_the_transaction_INSIDE_the_body_of_the_response() -> None:
    """Форма, утверждённая РАЗБОРОМ ИСХОДНИКА, а не памятью исполнителя.

    ``async with`` обязан стоять ВНУТРИ генератора тела, а не вокруг
    ``return StreamingResponse(...)``: второй вариант закрывает транзакцию до
    первого куска и является ровно той поломкой, которую ловит половина (а).
    Узел поведения её уже ловит; этот стоит рядом потому, что поломка
    возвращается одной строкой отступа, а красный от половины (а) требует
    поднятого PostgreSQL.

    Читается ДЕРЕВО РАЗБОРА, а не текст файла: сам довод «почему так» живёт в
    докстроке и слово ``unit_of_work`` там стоит законно. Прибор, читающий
    исходник строкой, покраснел бы от собственного объяснения — и «чинился»
    бы вычёркиванием объяснения (та же поломка прибора, что у узла семафора в
    ``tests/unit/test_export_streams.py``).
    """
    from corecrm.api import clients as surface

    source = inspect.getsource(surface.csv_download)
    (outer,) = ast.parse(textwrap.dedent(source)).body
    assert isinstance(outer, ast.FunctionDef)

    inner = [node for node in outer.body if isinstance(node, ast.AsyncFunctionDef)]
    assert [node.name for node in inner] == ["body"], "тело ответа не объявлено генератором"

    def opens_transaction(node: ast.AST) -> bool:
        return any(
            isinstance(call.func, ast.Attribute) and call.func.attr == "unit_of_work"
            for call in ast.walk(node)
            if isinstance(call, ast.Call)
        )

    assert opens_transaction(inner[0]), "тело ответа не открывает транзакцию вовсе"
    around = [node for node in outer.body if node is not inner[0]]
    assert not any(opens_transaction(node) for node in around), (
        "транзакция открыта ВОКРУГ возврата StreamingResponse: она закроется "
        "до первого куска, и выгрузка отдаст пустой файл либо чужие строки"
    )
    assert any(isinstance(node, ast.Try) and node.finalbody for node in ast.walk(inner[0])), (
        "слот потолка не возвращается при обрыве"
    )
    assert "set_config" in (surface.csv_download.__doc__ or ""), (
        "причина, по которой форма прецедента неприменима, не названа"
    )


def test_no_handle_takes_a_parameter_the_reading_does_not_have() -> None:
    """Правило охвата: у выгрузки те же фасеты, что у чтения, и ни одного сверх.

    Лишний параметр — это второй способ спросить тот же список, и рубеж
    видимости у него свой.

    **Пар теперь ПЯТЬ, а не две** (закрытие ``D-10-35``). У среза «Нагрузка»
    пара несущая отдельно: ручка чтения периода не принимает вовсе
    (``D-10-16``), и параметр ``since`` у её выгрузки был бы подписью, которой
    числа не подчиняются, — узел краснеет на нём так же, как на ``cursor``.
    """
    from corecrm.api import clients as clients_surface
    from corecrm.api import deals as deals_surface
    from corecrm.api import reports as reports_surface

    pairs = (
        ("клиентов", clients_surface.clients, clients_surface.clients_export_file),
        ("доски", deals_surface.deals_board, deals_surface.deals_export_file),
        ("«Воронки»", reports_surface.report_funnel, reports_surface.report_funnel_export),
        ("«Активности»", reports_surface.report_activity, reports_surface.report_activity_export),
        ("«Нагрузки»", reports_surface.report_load, reports_surface.report_load_export),
    )
    for what, reader, writer in pairs:
        reading = set(inspect.signature(reader).parameters)
        export = set(inspect.signature(writer).parameters)
        assert export <= reading, (
            f"у выгрузки {what} свои параметры: {sorted(export - reading)}. "
            "Второй способ спросить тот же список — это второй рубеж видимости"
        )
        assert "cursor" not in export, "выгрузка страницами — это не выгрузка"
        assert "limit" not in export, "выгрузка страницами — это не выгрузка"


def test_every_surface_of_the_closed_list_has_a_slice_and_no_other_does() -> None:
    """ПЯТЬ производителей среза против ПЯТИ объявленных имён, на РАВЕНСТВО.

    Шестая поверхность не заведётся молча: :class:`~corecrm.app.exports.Slice`
    отказывается строиться на незаявленном имени. Обратная половина — имя,
    объявленное БЕЗ производителя, — до закрытия ``D-10-35`` жила три плана
    (``EXPORTABLE_SURFACES`` называла пять, производителей было два), и узел
    «обе ручки в списке» этого не видел: он утверждал о тех, кто есть.
    Равенство МНОЖЕСТВ красно в обе стороны.

    Карта :func:`export_cuts` — та же, которой параметризована половина (а)
    пробы срывом: поверхность, не доехавшая до карты, выпадает и оттуда, и
    краснеет здесь.
    """
    cuts = export_cuts(a_wide_window())
    assert set(cuts) == set(EXPORTABLE_SURFACES), (
        f"нет производителя среза у поверхности {sorted(set(EXPORTABLE_SURFACES) - set(cuts))}; "
        f"производитель без объявленного имени: {sorted(set(cuts) - set(EXPORTABLE_SURFACES))}"
    )
    mislabelled = sorted(name for name, cut in cuts.items() if cut.surface != name)
    assert mislabelled == [], (
        f"производитель объявил ЧУЖОЕ имя поверхности: {mislabelled}. Карта и срез "
        "разошлись — параметризованная проба срывом гоняла бы не тот запрос"
    )


# ---------------------------------------------------------------------------
# ТРИ СРЕЗОВЫЕ ПОВЕРХНОСТИ (закрытие `D-10-35`)
#
# Половина (б) двойной пробы у них устроена иначе, и различие несущее: число
# СТРОК файла у среза от актора не зависит — строка на живую стадию, строка на
# вид записи, строка на видимого человека. Узел «строк стало больше» здесь был
# бы зелен у среза, вовсе лишённого скоупа. Значит меряются ЧИСЛА В СТРОКАХ, и
# у каждого среза берётся то из них, которое способно утечь.
# ---------------------------------------------------------------------------


async def test_the_funnel_export_counts_only_the_deals_the_asker_sees(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ПОЛОВИНА (б) для «Воронки»: 3 из 40 у менеджера, 40 у администратора.

    Скоуп у среза — ``join public.client`` внутри ``_VISIBLE_SCOPE``, и это
    ЕДИНСТВЕННЫЙ рубеж: собственной политики видимости у ``app.deal`` нет
    (``VISIBILITY_TABLES`` ревизии ``0005`` её не называет). Поэтому проба
    срывом ``join`` → ``left join`` на объявленном фрагменте красит ЭТОТ узел
    числами — и красит его тем же движением, каким красит чтение среза:
    фрагмент у выгрузки и у экрана буквально один.

    Считается сумма колонки «Сделок», а не число строк: строк здесь четыре при
    любом акторе — по одной на живую стадию, включая пустую.
    """
    forty_deals(owner, pipelines)

    await login(client, pipelines.manager)
    narrow = await client.get("/api/reports/funnel/export")
    assert narrow.status_code == 200, narrow.text
    assert header_of(narrow.content) == FUNNEL_EXPORT_HEADER
    narrow_rows = rows_of(narrow.content)
    assert len(narrow_rows) == len(STAGES), "строка на живую стадию — включая пустую"
    assert sum(int(str(row[2])) for row in narrow_rows) == MINE, (
        f"в файле «Воронки» {sum(int(str(row[2])) for row in narrow_rows)} сделок "
        f"вместо {MINE}: в срез попали карточки, которых спрашивающему не видно"
    )

    await login(client, pipelines.admin)
    wide = await client.get("/api/reports/funnel/export")
    assert wide.status_code == 200, wide.text
    wide_rows = rows_of(wide.content)
    assert len(wide_rows) == len(STAGES), "число СТРОК от актора не зависит"
    assert sum(int(str(row[2])) for row in wide_rows) == ALL, (
        "администратор получил не сорок сделок — сломана фикстура контура, а не рубеж"
    )


async def test_the_activity_export_counts_only_the_records_the_asker_sees(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ПОЛОВИНА (б) для «Активности»: две записи против семи, и состав каналов.

    **Здесь ``join public.client`` — ВТОРОЙ рубеж, и это замер ``10-14``, а не
    оговорка:** ``public.history_event`` несёт собственную RESTRICTIVE-политику
    ``visibility``, поэтому невидимая запись отсекается этажом ниже. Значит
    этот узел краснеет от ПОЛИТИКИ, а форму соединения держит рубеж
    ``tests/boundary/test_report_slices_are_scoped.py``. Оба нужны: политику
    снимают с таблицы, не вспомнив про срез.

    Уровни проверяются ОБА. Сумма верхнего меняется с актором; состав нижнего —
    тоже, и порознь они разъедутся: нижний уровень соединяется с перепиской по
    АДРЕСУ записи ленты, и утечка там выглядит иначе.
    """
    a_contour_of_records(owner, pipelines)

    await login(client, pipelines.manager)
    narrow = await client.get("/api/reports/activity/export")
    assert narrow.status_code == 200, narrow.text
    assert header_of(narrow.content) == ACTIVITY_EXPORT_HEADER
    assert kinds_sum(narrow.content) == MY_RECORDS, (
        f"в файле «Активности» {kinds_sum(narrow.content)} записей вместо "
        f"{MY_RECORDS}: в срез попала лента карточек, которых менеджеру не видно"
    )
    assert channels_of(narrow.content) == {"Почта"}, channels_of(narrow.content)

    await login(client, pipelines.admin)
    wide = await client.get("/api/reports/activity/export")
    assert kinds_sum(wide.content) == MY_RECORDS + THEIR_RECORDS, (
        "администратор не увидел всю ленту — сломана фикстура контура, а не рубеж"
    )
    assert channels_of(wide.content) == {"Почта", "Telegram", "Звонок"}, (
        "состав каналов нижнего уровня не изменился вместе с актором"
    )


#: Задачи менеджера на СВОИХ карточках и третья — на чужой. Числа разные и
#: строго: на контуре, где видно всё, узел скоупа зелен и без скоупа.
MY_TASKS: Final = 2
ALL_TASKS: Final = 3


async def test_the_load_export_shows_only_the_people_and_the_work_the_asker_sees(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """ПОЛОВИНА (б) для «Нагрузки»: скоуп ДВОЙНОЙ, и проверяются обе половины.

    Люди берутся из поддерева (``app.user_subtree``), числа — из видимых
    карточек, и половины независимы: плоский список людей раскрыл бы
    оргструктуру, числа без соединения с карточкой показали бы правильные имена
    с ЧУЖИМИ числами напротив — и выглядело бы это исправно. Поэтому узел
    утверждает И число строк, И число В строке.

    **Число, на котором стоит проба, — ЗАДАЧИ, и это ЗАМЕР, а не выбор
    поудобнее** (``10-14``, дословный довод
    ``test_the_numbers_count_only_cards_the_asker_sees``). Из четырёх чисел
    строки утечь способно ровно одно. ``clients`` читает ``public.client``
    напрямую, и невидимую карточку отсекает политика. ``deals`` группируется по
    ответственному ИЗ СТРОКИ КАРТОЧКИ: при внешнем соединении ключ группы
    становится ``NULL``, и сделка не доезжает до чьей-либо строки вовсе. А
    ``tasks`` группируется по ИСПОЛНИТЕЛЮ из самой задачи — ключ есть и без
    карточки, поэтому задача на невидимой карточке ляжет в строку человека и
    назовёт работу, которой он не видит.

    **Первая редакция этого узла стояла на ``deals`` и была ЗЕЛЕНА под пробой
    срывом** (замер 2026-09-27, ``_on_a_visible_card``: ``join`` → ``left
    join``) — ровно тот дефект прибора, о котором предупреждал ``10-05``.
    """
    for index in range(MY_TASKS):
        card = a_client_of(
            owner, pipelines, pipelines.manager.user_id, short_name=f"Менеджер {index}"
        )
        a_task_for(owner, pipelines, client_id=card, assignee=pipelines.manager.user_id)
    foreign = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Админская")
    a_task_for(owner, pipelines, client_id=foreign, assignee=pipelines.manager.user_id)

    await login(client, pipelines.manager)
    narrow = await client.get("/api/reports/load/export")
    assert narrow.status_code == 200, narrow.text
    assert header_of(narrow.content) == LOAD_EXPORT_HEADER
    narrow_rows = rows_of(narrow.content)
    assert len(narrow_rows) == 1, (
        f"менеджер получил {len(narrow_rows)} строк вместо одной: поддерево "
        f"спрашивающего раскрыло чужих людей (D-18, состояние 4 Экрана 40)"
    )
    (mine,) = narrow_rows
    assert int(str(mine[4])) == MY_TASKS, (
        f"в строке менеджера {mine[4]} задач вместо {MY_TASKS}: файл называет "
        f"работу по карточке, которой он не видит"
    )

    await login(client, pipelines.admin)
    wide_rows = rows_of((await client.get("/api/reports/load/export")).content)
    assert len(wide_rows) == 2, (
        f"администратор получил {len(wide_rows)} строк вместо двух — сломана "
        f"фикстура контура, а не рубеж"
    )
    assert sum(int(str(row[4])) for row in wide_rows) == ALL_TASKS, (
        "администратор не увидел все три задачи — сломана фикстура контура, а не рубеж"
    )


async def test_each_report_export_covers_exactly_what_the_reading_says(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка охвата («Выгрузится то, что видно сейчас: {N}») ПРАВДИВА у всех трёх.

    Число, которое печатает экран, берётся из ДЛИН списков ответа чтения; число
    строк файла считается в БАЙТАХ. Узел сверяет их, а не два своих подсчёта.

    У «Активности» число — СУММА ДЛИН двух уровней, и это не то же самое, что
    сумма их чисел: сложить строку «Переписка» со строкой «Почта» значило бы
    посчитать письмо дважды. Складываются длины СПИСКОВ.
    """
    forty_deals(owner, pipelines)
    a_contour_of_records(owner, pipelines)
    await login(client, pipelines.admin)

    funnel = (await client.get("/api/reports/funnel")).json()
    assert len(rows_of((await client.get("/api/reports/funnel/export")).content)) == len(
        funnel["rows"]
    ), "файл «Воронки» и чтение разошлись числом строк"

    slice_ = (await client.get("/api/reports/activity")).json()
    promised = len(slice_["kinds"]) + len(slice_["channels"])
    assert len(rows_of((await client.get("/api/reports/activity/export")).content)) == promised, (
        "файл «Активности» и чтение разошлись числом строк"
    )

    load = (await client.get("/api/reports/load")).json()
    assert len(rows_of((await client.get("/api/reports/load/export")).content)) == len(
        load["rows"]
    ), "файл «Нагрузки» и чтение разошлись числом строк"


async def test_the_money_cell_of_the_funnel_carries_the_comma_of_the_russian_locale(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Десятичная запятая У СОСТАВНОЙ ячейки — та же, что у ``format_cell``.

    Суммы стадии — список по валютам, и числом такая ячейка не является по
    построению: курса продукт не наблюдал (``P10-08``). Значит запятую ставит
    SQL, а не форматер, — то есть у правила появился ВТОРОЙ дом. Узел сверяет
    оба на одном значении: разойдясь, они дадут в одном файле «450000,50» в
    колонке доски и «450000.50» в колонке среза, и заметить это можно было бы
    только глазами.

    Второй валютой проверяется РАЗДЕЛИТЕЛЬ списка: одна валюта зелена и у
    ячейки, собранной без ``string_agg`` вовсе.
    """
    pipeline_id, stages = a_board(owner, pipelines, ("Переговоры",))
    card = a_client_of(owner, pipelines, pipelines.admin.user_id, short_name="Одна")
    for amount, currency in ((Decimal("450000.50"), "RUB"), (Decimal("12000.00"), "EUR")):
        a_deal(
            owner,
            pipelines,
            client_id=card,
            pipeline_id=pipeline_id,
            stage_id=stages["Переговоры"],
            amount=amount,
            currency=currency,
        )
    await login(client, pipelines.admin)

    (row,) = rows_of((await client.get("/api/reports/funnel/export")).content)
    assert str(row[3]) == "12000,00 EUR; 450000,50 RUB", row[3]
    assert format_cell(Decimal("450000.50")) == "450000,50", (
        "правило форматера изменилось, а SQL среза — нет: два дома одного правила "
        "разошлись, и в одном файле встретятся точка и запятая"
    )


async def test_the_activity_export_names_its_levels_and_never_mixes_them(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Уровни не смешиваются и в ФАЙЛЕ: уровень назван КОЛОНКОЙ.

    Один список сложил бы целое со своей частью — письмо одновременно является
    перепиской и приехало почтой. В файле различие обязано быть В ДАННЫХ, а не
    в пустой строке между блоками: разборщик пустую строку не читает.

    Проверяется и то, что подпись вида записи приехала СЛОВОМ, а не ключом:
    ``agent_run`` в ячейке отчёта — техническая подпись, которой человек не
    управляет.
    """
    a_contour_of_records(owner, pipelines)
    await login(client, pipelines.admin)

    rows = rows_of((await client.get("/api/reports/activity/export")).content)
    levels = [str(row[2]) for row in rows]
    assert set(levels) == {ACTIVITY_LEVEL_KINDS, ACTIVITY_LEVEL_CHANNELS}, sorted(set(levels))
    # Уровни идут ПОДРЯД: перемешанные, они читались бы как один список.
    assert levels == sorted(levels, key=lambda name: name != ACTIVITY_LEVEL_KINDS), levels

    printed = {str(row[3]) for row in rows}
    assert "Ходы агента" in printed, sorted(printed)
    assert not printed & {"agent_run", "interaction", "note", "action"}, (
        f"в ячейке отчёта машинный ключ вида записи: {sorted(printed)}"
    )


async def test_every_report_export_names_the_window_it_answered_about(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Срез без названных границ и снимок без названного дня НЕСРАВНИМЫ.

    Файл уходит с экрана на чужую машину, и имя файла несёт только месяц
    выгрузки. Значит границы обязаны быть В СТРОКЕ: два файла одного среза за
    разные периоды иначе неотличимы друг от друга.

    Границы берутся ЗАДАННЫЕ, а не умолчательные: на умолчании узел был бы
    зелен и у файла, печатающего «сегодня» в обеих колонках.

    **Срезов с периодом ОДИН, снимков ДВА** (правка 2026-09-28): «Воронка»
    перестала принимать окно и печатает день снимка первой колонкой, как
    «Нагрузка». Половина узла про границы осталась у «Активности», половина
    про день выросла с одного файла до двух.
    """
    forty_deals(owner, pipelines)
    a_contour_of_records(owner, pipelines)
    await login(client, pipelines.admin)

    asked = {"since": "2026-03-01", "until": "2026-03-31"}
    answer = await client.get("/api/reports/activity/export", params=asked)
    assert answer.status_code == 200, answer.text
    bounds = {(str(row[0]), str(row[1])) for row in rows_of(answer.content)}
    assert bounds == {("01.03.2026", "31.03.2026")}, bounds

    for path in ("/api/reports/funnel/export", "/api/reports/load/export"):
        snapshot = {str(row[0]) for row in rows_of((await client.get(path)).content)}
        assert len(snapshot) == 1, f"{path}: день снимка не один на весь файл: {snapshot}"
        assert re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", snapshot.pop()), (
            f"{path}: файл не назвал дня, на который сняты числа"
        )


def test_the_threshold_of_silence_lives_in_one_home_and_reaches_the_file() -> None:
    """Порог тишины в ПОДПИСИ колонки — из константы сервера, а не литералом.

    Литерал в заголовке файла был бы вторым домом числа (правило ``05-14``) и
    разошёлся бы с запросом в день, когда порог поменяют, — молча, потому что
    строки от этого не изменятся.
    """
    (column,) = [name for name in FUNNEL_EXPORT_HEADER if name.startswith("Без активности")]
    assert str(STALE_AFTER_DAYS) in column, (
        f"подпись «{column}» не называет порога {STALE_AFTER_DAYS}: файл обещает "
        f"«без активности», не сказав, дольше чего"
    )


def test_no_column_of_a_report_export_repeats_the_denominator_of_the_ratio() -> None:
    """«3 из 14» — ПАРА, и её знаменатель равен колонке «Сделок» той же строки.

    Вторая колонка с тем же числом была бы вторым ответом на один вопрос, и
    первое же расхождение между ними человек прочитал бы как наблюдение.
    """
    assert FUNNEL_EXPORT_HEADER.count("Сделок") == 1, FUNNEL_EXPORT_HEADER
    assert "Из скольких" not in FUNNEL_EXPORT_HEADER, FUNNEL_EXPORT_HEADER
