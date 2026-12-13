"""D-13: принимаемый формат обязан быть ИЗМЕРЕН ЦЕЛИКОМ, а непройденное — названо.

**Предмет гейта — согласие ТРЁХ домов**, и поэтому он живёт в ``tests/boundary/``,
а не рядом с одним из них: реестр форматов (``app/documents/formats.py``),
манифест золотого набора (``tests/eval/golden_pages/manifest.toml``) и замер
(``tests/eval/parse_measurement.toml``). Узел, стоящий у реестра, проверял бы
реестр самим собой.

ДВЕ ПОЛОВИНЫ, И ОБЕ ОБЯЗАТЕЛЬНЫ
-------------------------------

**(а) Полнота измерения.** Для каждого формата из ``ACCEPTED`` замер несёт
запись на КАЖДЫЙ класс трудности, который манифест знает для этого формата.
Формат, измеренный частично, принимать нельзя — именно так «поддерживается»
превращается в тихое обещание: пять классов зелены, шестой не мерили, и узнаёт
об этом заказчик на своём договоре.

**(б) Пороги на объявленных проверках.** Каждая проверка из
``REQUIRED_PAIRS[формат]`` не ниже порога ``parse_thresholds.toml``. Пороги
объявлены планом ``08-01`` ДО первого замера, и копии их здесь нет: гейт читает
файл.

РАЗБИЕНИЕ, А НЕ ДВА СПИСКА РЯДОМ
--------------------------------

Списки не просто НЕ ПЕРЕСЕКАЮТСЯ — они ПОКРЫВАЮТ, и без обоих утверждений
разбиение половинчато:

* без **покрытия** проверка может быть измерена (полнота довольна) и не лежать
  ни в одном списке — её никто не сверяет с порогом и никто не объявляет
  отложенной, то есть она исчезает из виду, оставаясь зелёной;
* без **непустоты** формат встаёт в ``ACCEPTED`` со всем отложенным, и половина
  (б) проходит ВХОЛОСТУЮ: на пустом множестве верно всё.

Покрытие утверждается на ДВУХ уровнях, и верхний не выводится из нижнего:
множество КЛАССОВ равно классам манифеста, множество ПРОВЕРОК равно применимым
проверкам замера (у класса с сеткой их пять, у остальных три).

ПЯТЬ ПРОБ СРЫВОМ, ПОТОМУ ЧТО ПРЕДМЕТОВ ПЯТЬ
-------------------------------------------

Гейт, у которого канарейка одна, доказывает одну пятую себя. Здесь их пять, и
каждая срывает СВОЙ предмет: формат без записей замера, обязательная проверка
ниже порога, отложенная запись без владельца, класс, выпавший из обоих списков,
и формат, у которого отложено всё.

Пробы работают НАД ФУНКЦИЕЙ, а не над правкой файла: каждое правило вынесено в
``_violations_*``, узел зовёт его на настоящих данных, канарейка — на
подменённых. Проба, требующая правки исходника, не воспроизводится в CI и
поэтому не является частью гейта.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.documents.formats import (
    ACCEPTED,
    DEFERRED_PAIRS,
    REQUIRED_PAIRS,
    Check,
    Deferred,
)

#: ``parents[2]`` — ``backend/``: файл лежит в ``backend/tests/boundary``.
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
EVAL_DIR: Final[Path] = BACKEND_ROOT / "tests" / "eval"
MANIFEST: Final[Path] = EVAL_DIR / "golden_pages" / "manifest.toml"
MEASUREMENT: Final[Path] = EVAL_DIR / "parse_measurement.toml"
THRESHOLDS: Final[Path] = EVAL_DIR / "parse_thresholds.toml"

#: Метрики, которые считаются у ЛЮБОЙ пары. Совпадают с
#: ``sdoc_support.METRICS_ALWAYS_DEFINED`` прибора замера — и совпадение не
#: случайно: гейт сверяет ТО ЖЕ, что прибор измерял.
METRICS_ALWAYS: Final[tuple[str, ...]] = ("text_coverage", "reading_order", "section_hierarchy")

#: Метрики, которые считаются ТОЛЬКО там, где манифест разметил сетку. Записать
#: ноль там, где таблицы нет, значило бы положить в машиночитаемый файл число,
#: которое читается как «таблица уничтожена».
METRICS_TABLE: Final[tuple[str, ...]] = ("table_integrity_top", "table_integrity_con")

#: Как чинить. Гейт, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final = (
    "списки собираются ПО ЗАМЕРУ (backend/tests/eval/parse_measurement.toml), а не по "
    "ожиданиям: открыть замер, сверить каждую проверку с порогом parse_thresholds.toml "
    "и разложить. Проверка ниже порога уходит в DEFERRED_PAIRS с ЧИСЛОМ, ПРИЧИНОЙ и "
    "ПЛАНОМ-ВЛАДЕЛЬЦЕМ; поднять порог под результат нельзя — это отменяет D-06 и D-13"
)


def _load(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def manifest_classes() -> dict[str, frozenset[str]]:
    """Формат → классы трудности, которые знает про него золотой набор.

    Читается МАНИФЕСТ, а не каталог файлов: каталог показывает, что файлы есть,
    и молчит о том, что в них.
    """
    known: dict[str, set[str]] = {}
    for page in _load(MANIFEST)["page"]:
        known.setdefault(str(page["format"]), set()).add(str(page["difficulty"]))
    return {fmt: frozenset(classes) for fmt, classes in known.items()}


def measured_pairs() -> dict[str, dict[str, Mapping[str, Any]]]:
    """Формат → класс → запись замера со всеми её числами."""
    return {
        str(fmt): {str(cls): record for cls, record in classes.items()}
        for fmt, classes in _load(MEASUREMENT)["pair"].items()
    }


def thresholds() -> Mapping[str, float]:
    """Пять порогов, объявленных ДО первого прогона. Копии здесь нет."""
    declared = _load(THRESHOLDS)
    return {
        name: float(value)
        for name, value in declared.items()
        if name in set(METRICS_ALWAYS) | set(METRICS_TABLE)
    }


def applicable_checks(record: Mapping[str, Any]) -> frozenset[str]:
    """Метрики, применимые к ЭТОЙ паре: три всегда, пять при размеченной сетке.

    Спрашивается запись замера, а не список «мы думаем, где есть таблицы»:
    ``has_table`` пишет прибор по РАЗМЕТКЕ, и второй ответ на тот же вопрос
    разошёлся бы с первым на первом же новом классе.
    """
    metrics = set(METRICS_ALWAYS)
    if record.get("has_table"):
        metrics |= set(METRICS_TABLE)
    return frozenset(metrics)


# ---------------------------------------------------------------------------
# Правила гейта — функциями, чтобы канарейка могла их сорвать данными
# ---------------------------------------------------------------------------


def _violations_of_completeness(
    accepted: tuple[str, ...],
    known: Mapping[str, frozenset[str]],
    measured: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> list[str]:
    """(а) Формат из ``ACCEPTED`` измерен на КАЖДОМ классе своего манифеста."""
    found: list[str] = []
    for fmt in accepted:
        classes = known.get(fmt, frozenset())
        if not classes:
            found.append(f"{fmt}: золотой набор не знает про формат ни одной страницы")
            continue
        recorded = set(measured.get(fmt, {}))
        missing = sorted(classes - recorded)
        if missing:
            found.append(f"{fmt}: измерение неполно, нет записей на классы {missing}")
    return found


def _violations_of_thresholds(
    accepted: tuple[str, ...],
    required: Mapping[str, frozenset[Check]],
    measured: Mapping[str, Mapping[str, Mapping[str, Any]]],
    limits: Mapping[str, float],
) -> list[str]:
    """(б) Каждая объявленная обязательной проверка не ниже своего порога."""
    found: list[str] = []
    for fmt in accepted:
        for check in sorted(required.get(fmt, frozenset()), key=lambda c: (c.difficulty, c.metric)):
            record = measured.get(fmt, {}).get(check.difficulty)
            if record is None:
                found.append(f"{fmt}/{check.difficulty}: проверка объявлена, а пара не измерена")
                continue
            if check.metric not in record:
                found.append(f"{fmt}/{check.difficulty}: метрики {check.metric} в замере нет")
                continue
            value, limit = float(record[check.metric]), limits[check.metric]
            if value < limit:
                found.append(
                    f"{fmt}/{check.difficulty}: {check.metric} {value:.4f} при пороге {limit}"
                )
    return found


def _violations_of_the_deferred_form(
    deferred: Mapping[str, Mapping[Check, Deferred]],
) -> list[str]:
    """Каждая отложенная запись несёт число, причину и план-владельца."""
    found: list[str] = []
    for fmt, records in deferred.items():
        for check, record in records.items():
            where = f"{fmt}/{check.difficulty}/{check.metric}"
            if not isinstance(record.measured, float):
                found.append(f"{where}: измеренного числа нет — это «потом посмотрим»")
            if not str(record.reason).strip():
                found.append(f"{where}: причина пуста — механизм потери не назван")
            if not str(record.owner_plan).strip():
                found.append(f"{where}: владельца нет — отложенное без адреса отложено навсегда")
    return found


def _violations_of_the_partition(
    accepted: tuple[str, ...],
    required: Mapping[str, frozenset[Check]],
    deferred: Mapping[str, Mapping[Check, Deferred]],
    known: Mapping[str, frozenset[str]],
    measured: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> list[str]:
    """Разбиение: пересечение пусто, объединение покрывает, обязательное непусто."""
    found: list[str] = []
    for fmt in accepted:
        mine = required.get(fmt, frozenset())
        theirs = frozenset(deferred.get(fmt, {}))

        both = sorted(f"{c.difficulty}/{c.metric}" for c in (mine & theirs))
        if both:
            found.append(f"{fmt}: проверки лежат В ОБОИХ списках сразу: {both}")

        if not mine:
            found.append(
                f"{fmt}: REQUIRED_PAIRS пуст — формат принят с полностью отложенным "
                f"качеством, и половина гейта про пороги проходит вхолостую"
            )

        covered_classes = {check.difficulty for check in (mine | theirs)}
        if covered_classes != set(known.get(fmt, frozenset())):
            found.append(
                f"{fmt}: классы разбиения {sorted(covered_classes)} не равны классам "
                f"манифеста {sorted(known.get(fmt, frozenset()))}"
            )

        expected = {
            Check(cls, metric)
            for cls, record in measured.get(fmt, {}).items()
            for metric in applicable_checks(record)
        }
        gap = sorted(f"{c.difficulty}/{c.metric}" for c in (expected - (mine | theirs)))
        if gap:
            found.append(
                f"{fmt}: проверки измерены и не лежат НИ В ОДНОМ списке: {gap}. "
                f"Их никто не сверяет с порогом и никто не объявляет отложенными"
            )
        extra = sorted(f"{c.difficulty}/{c.metric}" for c in ((mine | theirs) - expected))
        if extra:
            found.append(f"{fmt}: объявлены проверки, которых замер не делал: {extra}")
    return found


def _accepted_keys() -> tuple[str, ...]:
    return tuple(item.key for item in ACCEPTED)


# ---------------------------------------------------------------------------
# Гейт на настоящих данных
# ---------------------------------------------------------------------------


def test_the_gate_watches_something() -> None:
    """Пустой ``ACCEPTED`` сделал бы весь модуль вакуумно зелёным."""
    assert ACCEPTED, "принимаемых форматов ноль — гейту нечего сверять"
    assert MEASUREMENT.exists(), f"нет {MEASUREMENT}: сверять не с чем"
    assert MANIFEST.exists(), f"нет {MANIFEST}: классы трудности взять неоткуда"


def test_every_accepted_format_is_measured_on_every_class_of_the_golden_set() -> None:
    """Половина (а): формат, измеренный частично, принимать нельзя."""
    found = _violations_of_completeness(_accepted_keys(), manifest_classes(), measured_pairs())
    assert found == [], f"{found}. {FIX}"


def test_every_required_check_meets_the_threshold_declared_before_the_run() -> None:
    """Половина (б): объявленное обязательным обязано быть зелёным."""
    found = _violations_of_thresholds(
        _accepted_keys(), REQUIRED_PAIRS, measured_pairs(), thresholds()
    )
    assert found == [], f"{found}. {FIX}"


def test_every_deferred_check_carries_a_number_a_reason_and_an_owning_plan() -> None:
    """Отложенная проверка — запись, а не умолчание: три поля обязательны."""
    found = _violations_of_the_deferred_form(DEFERRED_PAIRS)
    assert found == [], f"{found}. {FIX}"


def test_the_two_lists_are_a_partition_of_what_the_measurement_knows() -> None:
    """Пересечение пусто, объединение покрывает, обязательное непусто."""
    found = _violations_of_the_partition(
        _accepted_keys(), REQUIRED_PAIRS, DEFERRED_PAIRS, manifest_classes(), measured_pairs()
    )
    assert found == [], f"{found}. {FIX}"


def test_the_deferred_numbers_are_a_snapshot_of_the_measurement_and_not_a_wish() -> None:
    """Число отложенной записи совпадает с замером — и НИЖЕ порога.

    Две половины, и вторая важнее первой: список отложенного без неё становится
    местом, куда прячут здоровую пару, и гейт зеленеет от собственного списка.
    Приём и довод — ``worker/tests/test_parse_quality.py`` дословно.
    """
    measured, limits = measured_pairs(), thresholds()
    drift: list[str] = []
    for fmt, records in DEFERRED_PAIRS.items():
        for check, record in records.items():
            actual = measured.get(fmt, {}).get(check.difficulty, {}).get(check.metric)
            where = f"{fmt}/{check.difficulty}/{check.metric}"
            if actual is None:
                drift.append(f"{where}: отложена проверка, которой замер не делал")
                continue
            if abs(float(actual) - record.measured) > 5e-5:
                drift.append(f"{where}: записано {record.measured}, замер даёт {float(actual)}")
            if float(actual) >= limits[check.metric]:
                drift.append(
                    f"{where}: {float(actual)} НЕ НИЖЕ порога {limits[check.metric]} — "
                    f"здоровая проверка объявлена отложенной"
                )
    assert drift == [], f"{drift}. {FIX}"


def test_the_format_rejected_by_the_measurement_is_absent_from_the_accepted_list() -> None:
    """DOCX не принимается, и решение принято ЧИСЛОМ, а не вкусом.

    Ключ ``docx_meets_d13`` замера — вердикт формата отдельной строкой, ровно
    затем, чтобы решение о составе форматов читалось машиной, а не выводилось из
    таблицы чисел заново. Узел утверждает СВЯЗЬ: пока вердикт ложен, формата в
    ``ACCEPTED`` нет; станет истинным — узел покраснеет и потребует пересмотра.
    """
    verdict = bool(_load(MEASUREMENT)["docx_meets_d13"])
    accepted = set(_accepted_keys())
    assert ("docx" in accepted) == verdict, (
        f"docx_meets_d13 = {verdict}, а в ACCEPTED формат "
        f"{'есть' if 'docx' in accepted else 'отсутствует'}. {FIX}"
    )
    assert "docx" in manifest_classes(), (
        "класса DOCX нет в золотом наборе — формат оказался бы отвергнут "
        "НЕизмеренным, то есть по вкусу"
    )


# ---------------------------------------------------------------------------
# Пять проб срывом — по одной на каждый предмет гейта
# ---------------------------------------------------------------------------


def test_a_format_accepted_without_any_measurement_reddens_the_gate() -> None:
    """Проба 1: формат в ``ACCEPTED``, которого замер не знает."""
    found = _violations_of_completeness(
        ("xlsx",), {**manifest_classes(), "xlsx": frozenset({"table"})}, measured_pairs()
    )
    assert found, "формат без единой записи замера прошёл половину полноты"


def test_a_required_check_below_the_threshold_reddens_the_gate() -> None:
    """Проба 2: обязательная проверка ниже порога.

    Подменяется НЕ число замера, а состав ``REQUIRED_PAIRS``: в обязательные
    переносится проверка, про которую замер уже сказал «ниже порога». Так проба
    остаётся правдой о ДАННЫХ, а не выдумкой о них.

    **Предмет пробы сменён планом ``08-05``, и сменён по числу.** Прежде им было
    ``scan_no_text_layer/text_coverage`` — «0.0000», и это перестало быть
    правдой: ветка OCR подняла ту же проверку до 1.0000, и проба стала ХОЛОСТОЙ
    (``assert []``). Она покраснела первым же прогоном и этим сама предъявила
    то, ради чего написана. Новый предмет — ``table_across_pages/
    section_hierarchy``, 0.2143 при пороге 0.85: самое глубокое из оставшихся
    отложенных чисел, и оно не поднимается ни одной из трёх веток разбора.
    """
    found = _violations_of_thresholds(
        ("pdf",),
        {"pdf": frozenset({Check("table_across_pages", "section_hierarchy")})},
        measured_pairs(),
        thresholds(),
    )
    assert found, "проверка с иерархией 0.2143 прошла порог 0.85"
    assert "table_across_pages" in found[0], found


def test_a_deferred_record_without_an_owner_reddens_the_gate() -> None:
    """Проба 3: запись без плана-владельца — отложенное навсегда."""
    orphan = {
        "pdf": {Check("table", "table_integrity_top"): Deferred(0.0, "ячеек нет", "   ")},
    }
    found = _violations_of_the_deferred_form(orphan)
    assert found and "владельца нет" in found[0], found


def test_a_class_that_fell_out_of_both_lists_reddens_the_gate() -> None:
    """Проба 4: класс измерен, зелен и не сверяется НИ С ЧЕМ.

    Это тише всех остальных отказов: полнота довольна (запись есть), пороги
    довольны (проверки нет в обязательных), отложенное довольно (записи нет). Без
    узла покрытия такой класс исчезает из виду, оставаясь зелёным.
    """
    thinned = {
        "pdf": frozenset(
            check for check in REQUIRED_PAIRS["pdf"] if check.difficulty != "two_columns"
        )
    }
    deferred_without_the_class = {
        "pdf": {
            check: record
            for check, record in DEFERRED_PAIRS["pdf"].items()
            if check.difficulty != "two_columns"
        }
    }
    found = _violations_of_the_partition(
        ("pdf",),
        thinned,
        deferred_without_the_class,
        manifest_classes(),
        measured_pairs(),
    )
    assert found, "класс, выпавший из обоих списков, прошёл разбиение"
    assert any("two_columns" in message for message in found), found


def test_a_format_with_everything_deferred_reddens_the_gate() -> None:
    """Проба 5: обязательных проверок ноль — пороги проходят вхолостую."""
    everything_deferred = {
        "pdf": {
            **DEFERRED_PAIRS["pdf"],
            **{
                check: Deferred(1.0, "перенесено пробой", "08-05")
                for check in REQUIRED_PAIRS["pdf"]
            },
        }
    }
    found = _violations_of_the_partition(
        ("pdf",), {"pdf": frozenset()}, everything_deferred, manifest_classes(), measured_pairs()
    )
    assert found, "формат со всем отложенным прошёл разбиение"
    assert any("REQUIRED_PAIRS пуст" in message for message in found), found


def test_the_gate_stays_green_on_the_registry_as_it_stands() -> None:
    """Обратная сторона всех пяти проб: законный реестр проходит.

    Гейт, красный на всём подряд, выключают первым же планом, которому он
    помешал. Утверждается, что на нетронутых данных ни одно из четырёх правил
    не срабатывает — то есть краснота проб получена подменой, а не сама по себе.
    """
    accepted, known, measured, limits = (
        _accepted_keys(),
        manifest_classes(),
        measured_pairs(),
        thresholds(),
    )
    assert _violations_of_completeness(accepted, known, measured) == []
    assert _violations_of_thresholds(accepted, REQUIRED_PAIRS, measured, limits) == []
    assert _violations_of_the_deferred_form(DEFERRED_PAIRS) == []
    assert (
        _violations_of_the_partition(accepted, REQUIRED_PAIRS, DEFERRED_PAIRS, known, measured)
        == []
    )


@pytest.mark.parametrize("metric", [*METRICS_ALWAYS, *METRICS_TABLE])
def test_every_metric_of_the_gate_has_a_threshold_declared_before_the_run(metric: str) -> None:
    """Метрика без порога сверяется НИ С ЧЕМ, и падает это на ``KeyError``.

    Узел существует затем, чтобы день расхождения был красным ЗДЕСЬ, а не в
    середине правила, где он читается как дефект гейта, а не как дефект набора
    порогов.
    """
    assert metric in thresholds(), (
        f"порога {metric} нет в parse_thresholds.toml — гейт сверял бы метрику ни с чем"
    )
