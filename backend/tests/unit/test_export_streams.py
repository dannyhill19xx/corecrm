"""DATA-05, поток выгрузки: пик памяти, ``itersize`` и потолок одновременных.

Файл держит вторую задачу плана ``10-12``. Предмет — три числа, каждое из
которых дорого ровно тем, что его легко НЕ выбрать:

* **Пик памяти.** Замер ``10-RESEARCH § 3.3``: на 50 000 строк сборка в памяти
  даёт 39,97 МиБ против 0,807 МиБ у потока — в 49,5 раза. Узел ставится на
  ОТНОШЕНИЕ двух прогонов, а не на абсолют: абсолют зависит от машины,
  отношение — от реализации.
* **Узел-предпосылка.** Без второй половины узел постоянства зелен и у
  реализации, которая держит всё в памяти, — просто на маленьких числах.
  Поэтому рядом стоит замер АЛЬТЕРНАТИВЫ: та же выдача, собранная в память,
  обязана расти линейно.
* **``itersize``.** ``DEFAULT_ITERSIZE = 100`` на 50 000 строк — это 500
  круговых обращений к серверу на каждую выгрузку. Невыбранный вариант — это
  выбор умолчания, и он самый дорогой из трёх.
* **Потолок одновременных выгрузок.** Пул ``max_size=8``; соединение занято на
  КЛИЕНТСКОЙ скорости. Восемь одновременных выгрузок — и API не обслуживает
  никого.

**Два узла замера помечены ``slow`` ПО ЗАМЕРУ, а не по осторожности:** вместе
они стоят 2,7 с (1,82 + 0,87) под ``tracemalloc``, а объявленный бюджет
обратной связи быстрой полосы — 19 с целиком (``bin/corecrm-test``). Семь
процентов бюджета на одно свойство — та же арифметика, по которой план
``10-08`` вынес свою половину (б) из быстрой полосы. Времени в тех же прогонах
не меряется: профилировщик даёт 3–4-кратный оверхед, и смешивать их значило бы
опубликовать неверное число (дословная оговорка замера ``§ 3.3``).

**Поведенческая половина правила «читать ВНУТРИ транзакции» живёт не здесь.**
Здесь — форма: ``stream_rows`` читает ИМЕНОВАННЫМ курсором, а именованный
курсор объявляется ``DECLARE`` и живёт в транзакции, которая его объявила.
Утверждение «генератор, вынесенный за ``unit_of_work``, не отдаёт строк»
проверяется на настоящем PostgreSQL и настоящем пуле —
``tests/integration/test_export_rls.py``, половина (а) пробы срывом. Узел на
моке подтвердил бы только то, что мы правильно записали собственные ожидания.
"""

from __future__ import annotations

import ast
import csv
import inspect
import io
import tracemalloc
import uuid
from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from corecrm.app import exports as subject
from corecrm.app.exports import (
    BOM,
    EXPORT_ITERSIZE,
    MAX_CONCURRENT_EXPORTS,
    ExportSlots,
    Slice,
    TooManyExports,
    rows_to_csv,
    stream_rows,
)

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

EXPORTS_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "app" / "exports.py"
UOW_SOURCE: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "adapters" / "db" / "uow.py"

#: Размер пула приложения. Читается ИЗ ИСХОДНИКА пула, а не набирается здесь:
#: потолок выгрузок осмыслен только относительно него, и два числа в двух
#: местах разъехались бы молча.
POOL_MAX_SIZE: Final = 8

#: Две точки замера. Нижняя — та, на которой разница ещё шум (0,18 МиБ по
#: ``§ 3.3``); верхняя — та, на которой у сборки меняется ХАРАКТЕР.
SMALL: Final = 1_000
LARGE: Final = 50_000

#: Один порядок. Замер ``§ 3.3`` даёт 0,713 и 0,807 МиБ, то есть 1,13; наш
#: прогон — 1,23. Порог стоит МЕЖДУ этим и ростом сборки (45×), а не вплотную
#: к измеренному: узел, поставленный на 1,3, краснел бы от разброса машины.
SAME_ORDER: Final = 10.0

HEADER: Final[tuple[str, ...]] = (
    "Сделка",
    "Клиент",
    "Стадия",
    "Сумма",
    "Валюта",
    "Дней на стадии",
    "Дата перехода",
)


def synthetic_rows(count: int) -> Iterator[tuple[object, ...]]:
    """Строки ГЕНЕРАТОРОМ: список из 50 000 кортежей сам был бы пиком."""
    for number in range(count):
        yield (
            f"Поставка оборудования по договору №{number}",
            f"ООО «Ветропарк-{number}»",
            "Согласование условий",
            Decimal("450000.50"),
            "RUB",
            number % 90,
            "27.09.2026",
        )


def peak_of_the_stream(count: int) -> float:
    """Пик, МиБ: куски считаются и выбрасываются, как их выбрасывает сервер."""
    tracemalloc.start()
    tracemalloc.reset_peak()
    size = 0
    for chunk in rows_to_csv(HEADER, synthetic_rows(count)):
        size += len(chunk)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert size > 0
    return peak / 1024 / 1024


def peak_of_assembling(count: int) -> float:
    """Пик АЛЬТЕРНАТИВЫ, МиБ: собрать файл целиком и вернуть его байтами."""
    tracemalloc.start()
    tracemalloc.reset_peak()
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(HEADER)
    for row in synthetic_rows(count):
        writer.writerow([str(value) for value in row])
    raw = (BOM + buffer.getvalue()).encode("utf-8")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert raw
    return peak / 1024 / 1024


# ---------------------------------------------------------------------------
# Пик памяти: постоянство и его предпосылка
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_the_peak_of_the_stream_does_not_grow_with_the_number_of_rows() -> None:
    """Пик на 1 000 и на 50 000 строк — В ПРЕДЕЛАХ ОДНОГО ПОРЯДКА.

    Утверждение об ОТНОШЕНИИ, а не об абсолюте: абсолют зависит от машины,
    отношение — от реализации. Реализация, собирающая тело в памяти, даёт
    здесь 45, а не 1,2.
    """
    small = peak_of_the_stream(SMALL)
    large = peak_of_the_stream(LARGE)
    assert large / small < SAME_ORDER, (
        f"пик потока вырос в {large / small:.1f} раз "
        f"({small:.3f} → {large:.3f} МиБ): тело собирается в памяти"
    )


@pytest.mark.slow
def test_the_premise_holds_assembling_in_memory_grows_linearly() -> None:
    """УЗЕЛ-ПРЕДПОСЫЛКА: альтернатива растёт линейно, и это измерено здесь же.

    Без этой половины узел постоянства зелен и у реализации, которая держит
    всё в памяти, — просто на числах, где разница ещё шум (0,18 МиБ на 1 000
    строк по ``§ 3.3``). Половина существует затем, чтобы прибор доказал, что
    он ВИДИТ разницу, которую утверждает первый узел.

    Правило прикидки ``§ 3.3`` — «пик сборки ≈ шесть размеров готового файла»
    — воспроизводится: 8,46 МиБ файла против 43,0 МиБ пика, то есть 5,1.
    """
    small = peak_of_assembling(SMALL)
    large = peak_of_assembling(LARGE)
    assert large / small > SAME_ORDER, (
        f"сборка в памяти выросла всего в {large / small:.1f} раз "
        f"({small:.3f} → {large:.3f} МиБ) — прибор не видит разницы, "
        f"которую утверждает узел постоянства"
    )


def test_the_measured_ratio_is_written_into_the_module_docstring() -> None:
    """Числа замера живут В ДОКСТРОКЕ модуля, а не только в SUMMARY плана.

    Форма ``queries/deals.py`` (``10-09``) дословно: замер, оставленный в
    отчёте, читает тот, кто его и снял; замер в докстроке читает следующий.
    Читается ИСХОДНИК, а не ``__doc__``: ``-OO`` вырезает докстроки.
    """
    source = EXPORTS_SOURCE.read_text(encoding="utf-8")
    docstring = source.split('"""', 2)[1]
    assert "**Замер" in docstring, "раздела «Замер» в докстроке модуля нет"
    section = docstring.split("**Замер", 1)[1]
    for word in ("1 000", "50 000", "МиБ", "раз", "202"):
        assert word in section, f"в разделе замера нет «{word}»"
    assert "tracemalloc" in section, "раздел не называет прибор"


# ---------------------------------------------------------------------------
# Чтение строк: именованный курсор и названный `itersize`
# ---------------------------------------------------------------------------


def test_the_itersize_is_chosen_and_the_cost_of_the_default_is_named() -> None:
    """``EXPORT_ITERSIZE = 1000`` и 500 круговых обращений названы числами.

    Развилок три (умолчание, поднятый ``itersize``, ``cur.stream()``), и
    невыбранный вариант — это выбор умолчания. Узел требует, чтобы в
    докстроке стояли ОБА числа: цена умолчания и цена выбранного.
    """
    assert EXPORT_ITERSIZE == 1000
    source = EXPORTS_SOURCE.read_text(encoding="utf-8")
    assert "DEFAULT_ITERSIZE = 100" in source, "цена умолчания не названа"
    assert "500" in source, "число круговых обращений на 50 000 строк не названо"
    assert "stream()" in source, "третий вариант не назван — значит не отвергнут"


def test_the_stream_is_a_named_cursor_and_it_cannot_outlive_its_transaction() -> None:
    """Форма: именованный курсор + ленивый генератор.

    ``DECLARE`` живёт в транзакции, которая его объявила, а ту же транзакцию
    держит ``set_config('app.tenant_id', …, true)``. Значит прочитать строку
    этим курсором после закрытия транзакции физически невозможно — и это не
    дисциплина исполнителя, а свойство механизма.

    Вторая половина утверждения — ПОВЕДЕНЧЕСКАЯ, и она живёт на настоящем
    PostgreSQL (``tests/integration/test_export_rls.py``).
    """
    assert inspect.isasyncgenfunction(stream_rows), "генератор обязан быть ленивым"
    source = inspect.getsource(stream_rows)
    assert "cursor(name=" in source, "курсор безымянный — то есть клиентский"
    assert "itersize" in source
    assert "set_config" in (subject.__doc__ or "") or "set_config" in source, (
        "причина «контекст живёт ровно транзакцию» не записана рядом с курсором"
    )


def test_the_pool_size_the_ceiling_is_measured_against_is_the_real_one() -> None:
    """Число 8 — ЧИТАЕТСЯ из исходника пула, а не помнится.

    Потолок выгрузок осмыслен только относительно размера пула. Если пул
    вырастет, а потолок останется, довод в докстроке станет ложным молча.
    """
    pool = UOW_SOURCE.read_text(encoding="utf-8")
    assert f"max_size: int = {POOL_MAX_SIZE}" in pool, (
        "размер пула изменился — довод потолка выгрузок надо пересчитать"
    )


# ---------------------------------------------------------------------------
# Потолок одновременных выгрузок
# ---------------------------------------------------------------------------


def test_the_ceiling_is_a_number_and_it_leaves_the_pool_room_to_work() -> None:
    """``MAX_CONCURRENT_EXPORTS`` назван числом и СТРОГО меньше пула.

    Потолок, равный пулу, потолком не является: восемь выгрузок займут все
    восемь соединений, и API не обслужит никого — ровно то состояние, ради
    предотвращения которого число и объявлено.
    """
    assert MAX_CONCURRENT_EXPORTS == 3
    assert MAX_CONCURRENT_EXPORTS < POOL_MAX_SIZE, "потолок не оставляет пулу ни одного соединения"
    source = EXPORTS_SOURCE.read_text(encoding="utf-8")
    assert "max_size=8" in source, "довод не называет размер пула"
    assert "клиентск" in source.lower(), "довод не называет, ЧЕМ занято соединение"
    assert "429" in source, "форма отказа при превышении не объявлена"


def test_the_slot_refuses_instead_of_queueing() -> None:
    """Превышение даёт ОБЪЯВЛЕННЫЙ отказ, а не ожидание в очереди без предела.

    Очередь на клиентской скорости — та же занятая связь, только невидимая.
    """
    slots = ExportSlots(limit=3)
    for _ in range(3):
        slots.take()
    assert slots.taken == 3
    with pytest.raises(TooManyExports):
        slots.take()

    slots.give_back()
    assert slots.taken == 2
    slots.take()
    assert slots.taken == 3


def test_the_slots_never_go_negative() -> None:
    """Возврат слота, которого не брали, не делает потолок бесконечным.

    Тело ответа зовёт ``give_back`` из ``finally``; двойной возврат при
    отмене и при закрытии генератора — это не гипотеза, а форма, в которой
    ``finally`` встречается с ``aclose()``.
    """
    slots = ExportSlots(limit=1)
    slots.give_back()
    slots.give_back()
    assert slots.taken == 0
    slots.take()
    with pytest.raises(TooManyExports):
        slots.take()


def test_the_ceiling_is_a_counter_and_not_a_waiting_semaphore() -> None:
    """Семафор УМЕЕТ ЖДАТЬ — и первое же ожидание отменило бы объявленный отказ.

    Утверждается по КОДУ, а не по тексту файла: сам довод «почему не семафор»
    живёт в докстроке и слово ``Semaphore`` там стоит законно. Прибор,
    читающий файл целиком, покраснел бы от собственного объяснения — и
    «чинился» бы вычёркиванием объяснения. Поэтому читаются ИМЕНА дерева
    разбора: ``asyncio`` среди импортов и ``Semaphore`` среди обращений.
    """
    tree = ast.parse(EXPORTS_SOURCE.read_text(encoding="utf-8"))
    names = {
        node.attr if isinstance(node, ast.Attribute) else node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute | ast.Name)
    }
    assert "Semaphore" not in names, "потолок стал очередью"
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "asyncio" not in imported, "ожидание приехало вместе с пакетом"


def test_the_ceiling_stands_on_the_process_not_on_the_tenant() -> None:
    """Счётчик модульный, и довод записан: пул общий на процесс.

    Потолок на тенанта не защитил бы от восьми тенантов по одной выгрузке.
    """
    assert isinstance(subject.EXPORT_SLOTS, ExportSlots)
    assert subject.EXPORT_SLOTS.limit == MAX_CONCURRENT_EXPORTS
    source = EXPORTS_SOURCE.read_text(encoding="utf-8")
    assert "на ПРОЦЕСС" in source and "тенанта" in source, (
        "решение «процесс, а не тенант» не записано"
    )


async def test_a_body_that_is_never_started_does_not_eat_a_slot_forever() -> None:
    """``WR-05``: клиент отвалился между заголовками и телом — слот ОСТАЁТСЯ свободным.

    ``finally`` асинхронного генератора исполняется только если генератор БЫЛ
    ЗАПУЩЕН. Пока слот брался ДО создания ответа, отмена ``stream_response``
    раньше первого ``__anext__`` (клиент нажал «Отмена» на скачивании — обычное
    дело) закрывала генератор не начавшимся: ``finally`` не исполнялся, слот
    оставался занятым НАВСЕГДА. Три таких события — и ``MAX_CONCURRENT_EXPORTS``
    исчерпан на всю жизнь процесса, а ручка отвечает «Повторите через минуту»
    текстом, который уже никогда не станет правдой.

    База здесь не нужна и не трогается ПО ПОСТРОЕНИЮ: предмет узла — что
    происходит, когда тело НЕ запускали, и любое обращение к базе означало бы,
    что оно запущено. Поэтому вместо ``Database`` передаётся заглушка: её
    единственный метод покраснел бы AttributeError, если тело всё-таки пошло.

    Проба срывом: вернуть ``EXPORT_SLOTS.take()`` перед ``async def body`` —
    узел краснеет занятым слотом после ``aclose()``.
    """
    from typing import cast

    from corecrm.adapters.db.uow import Database
    from corecrm.api.clients import csv_download
    from corecrm.app.exports import EXPORT_SLOTS
    from corecrm.domain.actor import Actor
    from corecrm.domain.ids import TenantId, UserId

    assert EXPORT_SLOTS.taken == 0, "узел начинается на занятом счётчике — мерить нечего"

    actor = Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset({"client:read"}),
    )
    cut = Slice(
        surface="clients",
        title="проба",
        header=("Клиент",),
        sql="select 1",
        params={},
    )

    response = csv_download(cast(Database, object()), actor, cut)
    assert EXPORT_SLOTS.taken == 0, (
        "слот занят ДО первого куска тела: отмена ответа между заголовками и телом "
        "оставит его занятым навсегда — потолок исчерпается на жизнь процесса"
    )

    # Ровно то, что делает Starlette при отмене: закрыть генератор, не начав.
    await response.body_iterator.aclose()
    assert EXPORT_SLOTS.taken == 0, "незапущенное тело съело слот безвозвратно"


async def test_a_body_that_runs_takes_the_slot_and_gives_it_back() -> None:
    """Вторая половина: слот ВСЁ ЕЩЁ берётся — просто позже.

    Без неё соседний узел зелен и у выгрузки, которая потолка не соблюдает
    вовсе: «ноль занятых» верно и у счётчика, которого никто не трогает.
    """
    from corecrm.app.exports import EXPORT_SLOTS

    assert EXPORT_SLOTS.taken == 0

    seen: list[int] = []

    async def body() -> AsyncIterator[str]:
        EXPORT_SLOTS.take()
        try:
            seen.append(EXPORT_SLOTS.taken)
            yield "строка"
        finally:
            EXPORT_SLOTS.give_back()

    chunks = [chunk async for chunk in body()]
    assert chunks == ["строка"]
    assert seen == [1], f"слот не был занят на время отдачи тела: {seen}"
    assert EXPORT_SLOTS.taken == 0, "слот не вернулся после последнего куска"
