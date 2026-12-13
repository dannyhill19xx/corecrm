"""Выгрузка открывается настоящим Excel русской локали — РУЧНОЙ пункт приёмки.

Закрывает ``[ASSUMED]`` **A3** (``10-RESEARCH § 3.5``, § Assumptions Log): выбор
разделителя ``;`` НЕ ИЗМЕРЕН, потому что Excel на машине сборки нет
(``10-RESEARCH § Environment Availability``).

## Почему узел нужен, если он ничего не открывает

Решение 8 владельца названо ЦЕЛЬЮ: «CSV с BOM (UTF-8) — Excel откроет кириллицу
без мастера импорта». **BOM отвечает за КОДИРОВКУ.** На колонки Excel делит
строку по СИСТЕМНОМУ РАЗДЕЛИТЕЛЮ СПИСКА ЛОКАЛИ, а не по тому, что лежит в файле.
Значит возможный провал невидим машине: файл откроется, кириллица будет
правильной, и всё содержимое окажется в колонке A. Ни один узел этого не поймает
— поймает человек, у которого Excel есть.

## Что здесь машинное и что человеческое, и почему граница проведена ИМЕННО ТАК

**Машинное — байты.** BOM, разделитель, круговой оборот через собственный
разборщик продукта (``decode_csv`` + ``csv_records``), экранирование ячейки,
начинающейся с ``=``. Всё это проверяется здесь и НЕ просится у человека:
просить человека делать работу машины — верный способ получить «проверено» без
проверки.

**Человеческое — ровно одно: «открыть и посмотреть».** Оно записывается в
:data:`OUTCOME` и **краснит этот узел, пока не записано**. Пропуск был бы хуже
красного: пропущенный пункт приёмки — это незакрытое допущение, выглядящее
закрытым (дословный механизм ``D-17``).

## Полоса `manual` исключена из прогонов, и исключение обязано быть ДВОЙНЫМ

Маркер ``manual`` объявлен в ``pyproject.toml`` словами «не запускается в CI,
попадает в чек-лист приёмки», но до этого плана НИЧЕГО его не исключало: и
``pytest -q``, и быстрая полоса гейта собрали бы узел и получили бы красное на
неисполненном ручном пункте — то есть сьют стал бы постоянно красным, и его
выключили бы целиком. Исключение сделано там же и так же, как у полосы ``eval``
(``addopts`` плюс явный ``-m`` гейта), и охраняется узлом
``tests/unit/test_harness.py::test_the_manual_lane_is_out_of_the_default_run_but_reachable``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.exports import BOM, DELIMITER
from corecrm.app.imports.parse import csv_records, decode_csv

pytestmark = pytest.mark.manual

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Каталог подготовленных выгрузок. Путь назван в ``10-27-SUMMARY.md``.
EVIDENCE: Final[Path] = REPO_ROOT / ".planning" / "phases" / "10-deals-pipeline" / "uat-evidence"

#: Запись исхода человеческой проверки. Узел красен, пока в ней ``[pending]``.
OUTCOME: Final[Path] = EVIDENCE / "10-27-excel-outcome.md"

#: Три поверхности, подготовленные к проверке. Имена — те, под которыми они
#: лежат в каталоге; сервер отдаёт свои имена заголовком ``Content-Disposition``.
PREPARED: Final[tuple[str, ...]] = (
    "10-27-export-clients.csv",
    "10-27-export-funnel.csv",
    "10-27-export-deals.csv",
)

#: Строка исхода. ``result: [pending]`` — не проверено; иное — записанный ответ.
_RESULT: Final = re.compile(r"^result:\s*(?P<value>.+)$", re.M)

FIX_PREPARE: Final = (
    "подготовить выгрузки заново: поднять контур (bin/corecrm up), засеять "
    "large (bin/corecrm seed --profile large) и скачать три файла ручками "
    "/api/clients/export, /api/reports/funnel/export, /api/deals/export"
)


def _prepared(name: str) -> bytes:
    path = EVIDENCE / name
    assert path.is_file(), f"выгрузки {name} нет в {EVIDENCE}: {FIX_PREPARE}"
    return path.read_bytes()


@pytest.mark.parametrize("name", PREPARED)
def test_the_prepared_export_carries_the_bom_and_the_server_delimiter(name: str) -> None:
    """Машинная половина: BOM первым куском, разделитель — серверный, кириллица на месте.

    Разделитель и BOM берутся У ПРОДУКТА (``app.exports``), а не набираются
    здесь: второй их экземпляр разошёлся бы с первым ровно в тот день, когда
    ответ человека на этот самый пункт приёмки заставит выбор поменять.
    """
    raw = _prepared(name)
    text = raw.decode("utf-8-sig")
    header = text.partition("\n")[0]

    assert raw[:3] == BOM.encode("utf-8"), (
        f"{name}: BOM пропал. Решение 8 владельца — «Excel откроет кириллицу без мастера "
        f"импорта», и за кодировку отвечает именно он"
    )
    assert DELIMITER in header, (
        f"{name}: в шапке нет серверного разделителя {DELIMITER!r}: {header[:120]!r}"
    )
    assert len(header.split(DELIMITER)) > 1, f"{name}: шапка не режется на колонки"
    assert re.search(r"[А-Яа-яЁё]", text), (
        f"{name}: в файле нет кириллицы — проверять открытие в Excel не на чем"
    )


@pytest.mark.parametrize("name", PREPARED)
def test_the_product_reads_back_its_own_export(name: str) -> None:
    """Круговой оборот: выгрузку читает СОБСТВЕННЫЙ разборщик импорта продукта.

    Это не проверка Excel и не её замена — Excel делит строку по локали, а
    ``csv_records`` определяет разделитель по самой строке. Но она закрывает
    другое: что байты, которые продукт ПИШЕТ, он же и ПРОЧТЁТ. Расхождение здесь
    означало бы, что выгрузка и загрузка живут по разным правилам квотирования,
    и человек, выгрузивший список и попытавшийся загрузить его обратно, получил
    бы отчёт об ошибках на собственном файле.
    """
    text = decode_csv(_prepared(name))
    assert not text.startswith(BOM), f"{name}: decode_csv оставил BOM в тексте"

    records = list(csv_records(text))
    assert len(records) > 1, f"{name}: разборщик продукта не нашёл в файле ни одной записи"

    _, header = records[0]
    assert len(header) > 1, (
        f"{name}: разборщик продукта прочёл шапку как ОДНО поле — значит он и Excel "
        f"расходятся уже на разделителе, и тогда ручной пункт заведомо провален"
    )
    widths = {len(fields) for _, fields in records}
    assert widths == {len(header)}, (
        f"{name}: ширина строк в файле не постоянна ({sorted(widths)}) при шапке из "
        f"{len(header)} колонок — часть строк уедет не в те колонки при любом разделителе"
    )


def test_the_clients_export_escapes_a_cell_that_starts_with_an_equals_sign() -> None:
    """Ячейка, начинающаяся с ``=``, экранирована — иначе Excel её ВЫПОЛНИТ.

    Предмет подсажен намеренно (``10-27``, задача 3): в контуре заведён клиент с
    именем ``=СУММ(A1:A9)+1 …``. Без подсадки узел был бы зелен на файле, в
    котором такой ячейки нет вовсе, — то есть зелен по построению.

    **Цена приёма названа здесь, а не оставлена человеку на догадку:**
    экранирование сделано ведущим апострофом, и при импорте CSV Excel показывает
    апостроф КАК СОДЕРЖИМОЕ (конвенция «дальше текст» действует на ввод, а не на
    импорт). Формула не выполнится — это главное; но в ячейке будет виден лишний
    знак, и подтвердить или отвергнуть приемлемость этого может только человек с
    Excel. Пункт 3 ручной проверки спрашивает именно об этом.
    """
    text = decode_csv(_prepared("10-27-export-clients.csv"))
    records = list(csv_records(text))
    formulas = [
        (number, field)
        for number, fields in records
        for field in fields
        if field.lstrip('"').startswith("=")
    ]
    escaped = [
        (number, field) for number, fields in records for field in fields if field.startswith("'=")
    ]

    assert escaped, (
        "в выгрузке клиентов нет ни одной ЭКРАНИРОВАННОЙ ячейки с формулой: предмет "
        "проверки не подсажен, и узел зелен по построению. Завести клиента с именем, "
        "начинающимся с «=», и подготовить выгрузку заново"
    )
    assert not formulas, (
        f"в выгрузке есть НЕэкранированная ячейка-формула: {formulas[:3]}. Excel выполнит "
        f"её при открытии — это исполнение чужого выражения из данных (CSV injection)"
    )


def test_the_human_verdict_on_excel_is_recorded() -> None:
    """ЕДИНСТВЕННАЯ клауза, которую нечем автоматизировать: «открыть и посмотреть».

    Узел красен, пока исход не записан, и это не строгость ради строгости:
    ``[ASSUMED]`` A3 либо закрывается замером человека, либо остаётся открытым с
    владельцем. Третьего — «считаем, что всё хорошо» — в этом проекте нет.
    """
    assert OUTCOME.is_file(), (
        f"нет записи исхода {OUTCOME}: ручной пункт приёмки не исполнен. Открыть три файла "
        f"из {EVIDENCE} в настоящем Excel русской локали ДВОЙНЫМ ЩЕЛЧКОМ (не через "
        f"«Данные → Из текста»: предмет проверки — открытие БЕЗ мастера импорта) и "
        f"записать ответ"
    )

    found = _RESULT.search(OUTCOME.read_text("utf-8"))
    assert found is not None, (
        f"в {OUTCOME.name} нет строки «result:» — исход не записан в машиночитаемом виде"
    )
    verdict = found.group("value").strip()
    assert verdict != "[pending]", (
        f"[ASSUMED] A3 НЕ ЗАКРЫТ: исход человеческой проверки — «{verdict}». Разделитель "
        f"{DELIMITER!r} остаётся догадкой, и она названа догадкой в exports.py. Пока строка "
        f"«result:» держит [pending], этот узел красен намеренно"
    )
