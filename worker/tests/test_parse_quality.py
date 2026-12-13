"""S-doc: четыре метрики движкового разбора на золотом наборе, ЧИСЛАМИ по классам.

**Зачем файл существует.** Роадмап предписывает порядок дословно: «сначала измерить
движковый ``ingest_document`` на наших PDF, потом решать про OCR; не начинать с
написания своего парсера». Этот модуль и есть то измерение. Решение про ветку
разбора (`08-05`) принимается ИЗ записанного здесь числа, а не до него.

**ГРАНИЦА ЗАМЕРА, и она объявляется до всех чисел.** Мы меряем движковый путь на
СИНТЕТИЧЕСКОМ наборе, собранном нами же (`08-RESEARCH.md § Assumptions Log, A2`).
У заказчика формы договоров другие: другие шрифты, другой генератор PDF, другая
вёрстка таблицы, сканы с настоящего МФУ, а не растр из браузера. Число, выданное
за общую истину, хуже отсутствия числа — поэтому всякий вывод отсюда верен ровно
про наш набор, и набор строится на НАШИХ файлах именно ради этой оговорки.

**Почему прогон живёт в воркере, а не в `backend/tests/eval/`, как обещала карта
проверок.** `backend/.venv` не содержит ни движка, ни `pypdf`: воркер есть
единственный процесс продукта, который импортирует движок (заголовок
`worker/pyproject.toml`). Завести движок рядом с бэкендом ради удобства узла
значило бы завести ВТОРОЙ путь к движку — то самое, против чего стоит
`test_engine_vendoring.py`. Карта проверок (`08-VALIDATION.md`) правится этим
планом: расхождение объявляется, а не наследуется.

**Порогов в этом модуле нет ни одного.** Все пять приходят из
`backend/tests/eval/parse_thresholds.toml`, объявленного планом `08-01` ДО
первого прогона и охраняемого счётом коммитов. Отсутствие литерала-порога здесь
— не дисциплина исполнителя, а утверждение узла
:func:`test_no_threshold_of_this_run_has_a_second_home_in_the_worker_tree`,
который зовёт СКАНЕР плана `08-01`, а не свою копию правила.

**Две половины списка, и обе обязаны краснеть.** ``CHECKS_IN_SCOPE`` — проверки,
которые замер ПРОШЁЛ и которые обязаны оставаться пройденными;
``CHECKS_DEFERRED_BY_NUMBER`` — проверки, которые замер ПРОВАЛИЛ, и это вход в
решение `D-06`/`D-13`, а не повод двигать порог. Вторая половина охраняется
своим узлом: отложенная проверка обязана БЫТЬ ниже порога. Иначе список
отложенного становится местом, куда прячут здоровую пару, и гейт зеленеет от
собственного списка.
"""

from __future__ import annotations

import tomllib
from typing import Final

import pytest

pytestmark = pytest.mark.sdoc


def _support():
    """Прибор импортируется ЛЕНИВО, внутри узлов, и это practice плана `08-01`.

    Падение сбора уронило бы весь модуль разом и скрыло бы, СКОЛЬКО узлов молчит
    и какие именно. Замер RED обязан называть число, а не «модуль не
    импортировался».
    """
    from tests import sdoc_support

    return sdoc_support


@pytest.fixture(scope="module", autouse=True)
def _record_the_run() -> None:
    """Замер исполняется ОДИН раз на модуль и пишется в машиночитаемый файл.

    Запись делает прогон, а не человек: файл, который можно поправить в
    редакторе, перестаёт быть замером. Разделы пишутся слиянием — прогон
    этого модуля не имеет права стереть разделы ``test_engine_losses.py``.

    Ветка пишется ЗДЕСЬ, потому что выводится из ЭТИХ чисел (`08-05` читает
    ключ, а не прозу). Классы, которым нужен OCR, названы отдельным ключом и в
    ветку не растворены: «страницы нет в выдаче вовсе» — это решение `D-06`, а
    не выбор парсера.
    """
    sdoc = _support()
    baseline = sdoc.measure_pairs()
    produced = sdoc.measure_pipeline_pairs()
    limits = sdoc.thresholds()

    def by_format(measured: dict[tuple[str, str], dict[str, object]]) -> dict[str, object]:
        shaped: dict[str, dict[str, dict[str, object]]] = {}
        for (fmt, cls), record in measured.items():
            shaped.setdefault(fmt, {})[cls] = dict(record)
        return dict(shaped)

    sdoc.write_measurement(
        {
            "measured_at": sdoc.measured_at(),
            "engine": sdoc.engine_requirement(),
            "golden_set": "backend/tests/eval/golden_pages/manifest.toml",
            "pages": len(sdoc.manifest_entries()),
            "top_k": sdoc.TOP_K,
            # Ветка выводится из «ДО», и это решение. Числа «после» вернули бы
            # `engine` («правки не требуется») ровно потому, что правка уже
            # сделана, — и стёрли бы запись о том, зачем она делалась.
            "branch": sdoc.derive_branch(baseline, limits),
            "ocr_classes": sorted(
                cls for (_, cls), record in baseline.items() if record["chars_per_page_max"] == 0
            ),
            # Вердикт `D-13` по DOCX отдельным ключом: формат необязательный,
            # и его провал решает судьбу ФОРМАТА, а не судьбу парсера PDF.
            # Читает `08-03` (гейт принимаемых форматов). Считается по «ПОСЛЕ»:
            # формат принимается по тому, что контур умеет СЕЙЧАС.
            "docx_meets_d13": all(
                sdoc.meets_every_threshold(record, limits)
                for (fmt, _), record in produced.items()
                if fmt == "docx"
            ),
            # `pair` — то, что контур достигает СЕЙЧАС: его читают гейт форматов
            # (`08-03`) и списки этого модуля. `baseline` — движковый путь, то
            # есть «до» таблицы сравнения и единственный вход правила ветки.
            "pair": by_format(produced),
            "baseline": by_format(baseline),
            "chunking": sdoc.measure_chunkings(),
        }
    )


#: Ветка, при которой правка конвейера НЕ требуется. Имя вынесено константой,
#: а не написано в узле литералом, потому что у плана `08-05` это ЗАКОННЫЙ исход:
#: «движковый путь достаточен» — решение, а не провал, и отличить его от забытой
#: работы обязан узел, а не проза SUMMARY. Узел
#: :func:`test_the_branch_this_plan_executes_is_not_the_one_that_owes_nothing`
#: сверяет имя со списком `sdoc.BRANCHES`, чтобы переименование ветки в приборе
#: не оставило здесь молчаливое сравнение с мёртвым именем.
BRANCH_WITHOUT_A_PIPELINE_CHANGE: Final = "engine"

#: Метрики, ПО КОТОРЫМ выводится ветка (`sdoc.derive_branch`): покрытие текста и
#: две целостности таблицы. ``section_hierarchy`` сюда не входит, и это не
#: упущение: она провалена на ВСЕХ парах и не чинится ни одной из трёх веток —
#: предмет нарезки и провенанса. Узел, считавший бы её доводом за ветку, назвал
#: бы причиной то, что причиной не является.
METRICS_THE_BRANCH_IS_DERIVED_FROM: Final = ("text_coverage",)

#: Проверки, которые ПРОДУКТОВЫЙ конвейер проходит на нашем наборе. Тройка —
#: (формат, класс трудности, метрика). Список составлен ПО ЗАМЕРУ и обязан
#: оставаться зелёным: деградация конвейера красит узел с названным числом.
#:
#: **План ``08-05`` поднял сюда ВОСЕМЬ проверок из отложенных**, и каждая
#: поднята числом, а не решением: покрытие текста и порядок чтения на обоих
#: классах без текстового слоя (ветка OCR) и обе целостности таблицы на обоих
#: классах с сеткой (ветка `pdfplumber`). Было восемь, стало шестнадцать.
CHECKS_IN_SCOPE: Final[frozenset[tuple[str, str, str]]] = frozenset(
    {
        ("pdf", "nested_sections", "text_coverage"),
        ("pdf", "nested_sections", "reading_order"),
        ("pdf", "two_columns", "text_coverage"),
        ("pdf", "two_columns", "reading_order"),
        ("pdf", "table", "text_coverage"),
        ("pdf", "table", "reading_order"),
        ("pdf", "table_across_pages", "text_coverage"),
        ("pdf", "table_across_pages", "reading_order"),
        # Ветка OCR (`08-05`): страница без текстового слоя получила текст.
        ("pdf", "scan_no_text_layer", "text_coverage"),
        ("pdf", "scan_no_text_layer", "reading_order"),
        ("pdf", "stamp_over_text", "text_coverage"),
        ("pdf", "stamp_over_text", "reading_order"),
        # Ветка `pdfplumber` (`08-05`): у таблицы появились ячейки.
        ("pdf", "table", "table_integrity_top"),
        ("pdf", "table", "table_integrity_con"),
        ("pdf", "table_across_pages", "table_integrity_top"),
        ("pdf", "table_across_pages", "table_integrity_con"),
    }
)

#: Проверки, поднятые ИМЕННО ЭТИМ планом, и числа, которыми они поднялись.
#: Значение — пара «до, после». Список существует не для красоты: узел
#: :func:`test_the_branch_moved_exactly_the_checks_it_claimed_to_move` сверяет
#: обе половины с ЖИВЫМ замером, поэтому таблица «до/после» в прозе плана
#: перестаёт быть вторым домом числа и становится её пересказом.
LIFTED_BY_THE_BRANCH: Final[dict[tuple[str, str, str], tuple[float, float]]] = {
    ("pdf", "scan_no_text_layer", "text_coverage"): (0.0000, 1.0000),
    ("pdf", "scan_no_text_layer", "reading_order"): (0.0000, 1.0000),
    ("pdf", "stamp_over_text", "text_coverage"): (0.0000, 0.9803),
    ("pdf", "stamp_over_text", "reading_order"): (0.0000, 1.0000),
    ("pdf", "table", "table_integrity_top"): (0.0000, 1.0000),
    ("pdf", "table", "table_integrity_con"): (0.0000, 1.0000),
    ("pdf", "table_across_pages", "table_integrity_top"): (0.0000, 1.0000),
    ("pdf", "table_across_pages", "table_integrity_con"): (0.0000, 1.0000),
}

#: Проверки, которые движковый путь ПРОВАЛИВАЕТ, с доводом на каждую. Довод —
#: не оправдание, а адрес решения: `08-05` читает ключ `branch`, а `08-03`
#: переносит эту же развилку в гейт принимаемых форматов (`D-13`).
CHECKS_DEFERRED_BY_NUMBER: Final[dict[tuple[str, str, str], str]] = {
    # Иерархия разделов: плоский текст страницы несёт номер раздела только на
    # той строке, где он написан. Провалена на ВСЕХ шести классах PDF без
    # исключения — это третья находка замера `08-02`, не названная ни одной из
    # трёх веток разбора. Ни `pdfplumber`, ни `docling` её не чинят: предмет
    # здесь нарезка и провенанс, а не парсер файла.
    ("pdf", "nested_sections", "section_hierarchy"): "номер раздела есть только у строки-заголовка",
    ("pdf", "two_columns", "section_hierarchy"): "номер раздела есть только у строки-заголовка",
    ("pdf", "table", "section_hierarchy"): "номер раздела есть только у строки-заголовка",
    ("pdf", "table_across_pages", "section_hierarchy"): "страница-продолжение номеров не несёт",
    # Распознанная страница номер раздела несёт ТАК ЖЕ плохо, как прочитанная:
    # 0.7500 против 0.8500. Это и есть доказательство, что провал иерархии —
    # не про источник текста: OCR поднял покрытие с нуля до единицы и НЕ поднял
    # иерархию выше того же потолка, на котором стоят классы со слоем.
    ("pdf", "scan_no_text_layer", "section_hierarchy"): "тот же потолок, что у страниц со слоем",
    ("pdf", "stamp_over_text", "section_hierarchy"): "тот же потолок, что у страниц со слоем",
    # DOCX: `extract_docx` читает только `doc.paragraphs`, поэтому теряется
    # весь текст таблицы. Ветка `pdfplumber` этого НЕ чинит и чинить не может —
    # пакет читает PDF. D-13 решает судьбу формата по этому числу, и решение
    # прежнее: `docx_meets_d13 = false`.
    ("docx", "table", "table_integrity_top"): "содержимого таблицы DOCX в выдаче нет вовсе",
    ("docx", "table", "table_integrity_con"): "содержимого таблицы DOCX в выдаче нет вовсе",
    ("docx", "table", "section_hierarchy"): "номер раздела есть только у строки-заголовка",
    ("docx", "table", "text_coverage"): "потерян весь текст таблицы (Ловушка 2)",
    ("docx", "table", "reading_order"): "потерян весь текст таблицы (Ловушка 2)",
}


# ---------------------------------------------------------------------------
# Замер состоялся и полон
# ---------------------------------------------------------------------------
def test_every_pair_of_the_golden_set_was_measured() -> None:
    """Каждая пара (формат, класс) манифеста имеет запись с числами.

    Сводное число по набору спрятало бы ровно то, ради чего набор разбит на
    шесть классов трудности: разбор ломается по-разному на скане и на таблице.
    """
    sdoc = _support()
    declared = sdoc.pairs_of_the_manifest()
    for name, measured in (
        ("baseline", sdoc.measure_pairs()),
        ("pair", sdoc.measure_pipeline_pairs()),
    ):
        assert set(measured) == declared, (
            f"{name}: пары манифеста и пары замера разошлись: "
            f"не измерено {sorted(declared - set(measured))}, "
            f"измерено лишнее {sorted(set(measured) - declared)}"
        )
        for pair, record in sorted(measured.items()):
            assert record["pages"] > 0, f"{name} {pair}: в замере ноль страниц"
            for metric in sdoc.METRICS_ALWAYS_DEFINED:
                assert metric in record, f"{name} {pair}: метрика {metric} не посчитана"


def test_a_pair_carries_table_metrics_when_and_only_when_its_markup_declares_a_grid() -> None:
    """Целостность таблицы считается там, где сетка размечена, и НИГДЕ больше.

    Записать ноль там, где таблицы нет, значило бы положить в машиночитаемый
    файл число, которое `08-05` прочитает как «таблица уничтожена». Записать
    единицу — как «таблица цела». Оба — ложь одного размера, поэтому пара без
    сетки несёт ``has_table = false`` и не несёт двух чисел вовсе.
    """
    sdoc = _support()
    for name, measured in (
        ("baseline", sdoc.measure_pairs()),
        ("pair", sdoc.measure_pipeline_pairs()),
    ):
        for pair, record in sorted(measured.items()):
            has_table = record["has_table"]
            present = [m for m in sdoc.METRICS_TABLE if m in record]
            assert bool(present) == has_table, (
                f"{name} {pair}: has_table={has_table}, а метрик таблицы {len(present)}"
            )


# ---------------------------------------------------------------------------
# Пороги: обе половины списка
# ---------------------------------------------------------------------------
def test_the_checks_in_scope_meet_the_thresholds_declared_before_the_run() -> None:
    """Проверки, которые замер прошёл, обязаны оставаться пройденными.

    Сообщение красного называет ОБСТАНОВКУ: формат, класс, метрику, полученное
    число и порог. Красный, не назвавший обстановку, заставляет мерить заново
    руками — то есть отменяет смысл прибора.
    """
    sdoc = _support()
    measured = sdoc.measure_pipeline_pairs()
    limits = sdoc.thresholds()
    broken: list[str] = []
    for fmt, cls, metric in sorted(CHECKS_IN_SCOPE):
        value = measured[(fmt, cls)][metric]
        limit = limits[metric]
        if value < limit:
            broken.append(f"{cls} ({fmt}): {metric} {value:.4f} при пороге {limit}")
    assert not broken, "замер ниже порога:\n  " + "\n  ".join(broken)


def test_every_deferred_check_is_deferred_because_a_number_says_so() -> None:
    """Канарейка списка отложенного: в нём нет ни одной здоровой проверки.

    Без этого узла список отложенного становится местом, куда прячут пару,
    переставшую укладываться в порог, и гейт зеленеет от собственного списка.
    Обратная сторона так же важна: в день, когда движок начнёт отдавать ячейки,
    этот узел покраснеет — и мы узнаем об улучшении красным, а не случайно.
    """
    sdoc = _support()
    measured = sdoc.measure_pipeline_pairs()
    limits = sdoc.thresholds()
    healthy: list[str] = []
    for (fmt, cls, metric), reason in sorted(CHECKS_DEFERRED_BY_NUMBER.items()):
        value = measured[(fmt, cls)][metric]
        limit = limits[metric]
        if value >= limit:
            healthy.append(
                f"{cls} ({fmt}): {metric} {value:.4f} УКЛАДЫВАЕТСЯ в порог {limit}, "
                f"а числится отложенной с доводом «{reason}»"
            )
    assert not healthy, "отложено то, что проходит:\n  " + "\n  ".join(healthy)


def test_the_two_lists_together_cover_every_measured_check_exactly_once() -> None:
    """Разбиение полное и без пересечений: проверка не может выпасть молча.

    Метрика, не попавшая ни в одну половину, не проверяется ничем и при этом
    выглядит проверенной — ровно тот способ, которым гейт слепнет.
    """
    sdoc = _support()
    every = {
        (fmt, cls, metric)
        for (fmt, cls), record in sdoc.measure_pipeline_pairs().items()
        for metric in sdoc.METRICS_ALWAYS_DEFINED + sdoc.METRICS_TABLE
        if metric in record
    }
    deferred = set(CHECKS_DEFERRED_BY_NUMBER)
    assert not (CHECKS_IN_SCOPE & deferred), (
        f"проверка числится и пройденной, и отложенной: {sorted(CHECKS_IN_SCOPE & deferred)}"
    )
    assert CHECKS_IN_SCOPE | deferred == every, (
        f"не покрыто списками: {sorted(every - CHECKS_IN_SCOPE - deferred)}; "
        f"в списках, но не измерено: {sorted((CHECKS_IN_SCOPE | deferred) - every)}"
    )


def test_no_threshold_of_this_run_has_a_second_home_in_the_worker_tree() -> None:
    """Порог живёт в одном файле — и это проверяется СКАНЕРОМ плана `08-01`.

    Сканер зовётся чужой, а не переписывается здесь: копия правила «что есть
    порог» в двух деревьях разошлась бы с оригиналом при первой же правке, и
    оба гейта остались бы зелёными. Узел плана `08-01` обходит только
    ``backend/tests/eval``; этот обходит модули S-doc в воркере.
    """
    sdoc = _support()
    scan = sdoc.threshold_scanner()
    offenders: list[str] = []
    for path in sdoc.SDOC_MODULES:
        offenders += scan(path.read_text("utf-8"), path.name)
    assert not offenders, f"порог-литерал в модуле прогона: {offenders}"


# ---------------------------------------------------------------------------
# Машиночитаемый результат
# ---------------------------------------------------------------------------
def test_the_measurement_file_is_machine_readable_and_agrees_with_this_run() -> None:
    """`parse_measurement.toml` разбирается ``tomllib`` и НЕ расходится с прогоном.

    Файл — вход плана `08-03` (гейт принимаемых форматов) и плана `08-05`
    (исполнение ветки). Запись, разошедшаяся с прогоном, — это третий дом
    числа: два плана читали бы разное, оба считая, что читают замер.
    """
    sdoc = _support()
    written = tomllib.loads(sdoc.MEASUREMENT_PATH.read_text("utf-8"))
    sources = {
        "pair": sdoc.measure_pipeline_pairs(),
        "baseline": sdoc.measure_pairs(),
    }
    for section, measured in sources.items():
        assert section in written, (
            f"в записи нет раздела {section!r}: сравнение «до/после» сравнивать нечем"
        )
        for (fmt, cls), record in sorted(measured.items()):
            stored = written[section][fmt][cls]
            for metric, value in record.items():
                if isinstance(value, float):
                    assert stored[metric] == pytest.approx(value, abs=5e-5), (
                        f"{section}/{cls} ({fmt}): в файле {metric}={stored[metric]}, "
                        f"в прогоне {value}"
                    )
                else:
                    assert stored[metric] == value, (
                        f"{section}/{cls} ({fmt}): в файле {metric}={stored[metric]}, "
                        f"в прогоне {value}"
                    )
    assert written["pages"] == len(sdoc.manifest_entries())
    assert written["measured_at"], "в записи нет даты прогона"
    assert written["engine"] == sdoc.engine_requirement(), (
        "версия движка в записи не совпадает с объявленной в worker/pyproject.toml"
    )


def test_the_branch_written_for_plan_08_05_follows_from_the_numbers() -> None:
    """Ветка разбора выведена ИЗ замера, а не приписана к нему.

    `08-05` читает ключ ``branch``, а не прозу. Правка ключа без правки чисел
    красит этот узел — то есть «ветка выбрана по числу» становится свойством
    прибора, а не обещанием SUMMARY.
    """
    sdoc = _support()
    written = tomllib.loads(sdoc.MEASUREMENT_PATH.read_text("utf-8"))
    assert written["branch"] in sdoc.BRANCHES, f"неизвестная ветка: {written['branch']}"
    assert written["branch"] == sdoc.derive_branch(sdoc.measure_pairs(), sdoc.thresholds()), (
        "записанная ветка не выводится из записанных чисел"
    )
    # Правило смотрит на «ДО», и это утверждается ЗДЕСЬ, а не только
    # комментарием у записи: вывод ветки из чисел «после» вернул бы `engine`
    # ровно потому, что ветка уже исполнена, и запись о поводе исчезла бы.
    assert sdoc.derive_branch(sdoc.measure_pipeline_pairs(), sdoc.thresholds()) == "engine", (
        "конвейер ПОСЛЕ правки всё ещё требует ветки — значит правка не сработала "
        "на тех числах, ради которых делалась"
    )


def test_the_branch_rule_can_name_each_of_the_three_declared_outcomes() -> None:
    """Канарейка правила ветки: оно различает три исхода, а не возвращает один.

    Правило, которое на любых числах отвечает одно и то же, ветку не выбирает —
    оно её объявляет. Проверяется на синтетических записях, а не на наборе.
    """
    sdoc = _support()
    limits = sdoc.thresholds()
    healthy = {("pdf", "table"): sdoc.synthetic_record(1.0, 1.0)}
    tables_lost = {("pdf", "table"): sdoc.synthetic_record(1.0, 0.0)}
    text_lost = {("pdf", "table"): sdoc.synthetic_record(0.5, 0.0)}
    assert sdoc.derive_branch(healthy, limits) == "engine"
    assert sdoc.derive_branch(tables_lost, limits) == "pdfplumber"
    assert sdoc.derive_branch(text_lost, limits) == "docling"


def test_the_branch_this_plan_executes_is_not_the_one_that_owes_nothing() -> None:
    """Зеркало узла «правки не требуется»: замер требует правки, и вот числа.

    План `08-05` объявил три ветки ДО замера, и у первой из них — ``engine`` —
    законный исход «конвейер не правим». Этот исход обязан быть ОТЛИЧИМ от
    забытой работы, и отличает его узел, а не SUMMARY. Замер вернул другую
    ветку, поэтому здесь стоит обратное утверждение, и оно называет три вещи:

    * исход «ничего не делаем» ЛОЖЕН — ключ ``branch`` не ``engine``;
    * ПОЧЕМУ он ложен — целостность таблицы ниже порога, числами и парами;
    * почему план при этом НЕ остановлен — покрытие текста на обязательном
      формате живо, то есть ветка не ``docling`` (она означала бы возврат
      развилки координатору: `torch` при бюджете диска фазы).

    Узел краснеет от подмены порога: опустите ``table_integrity_*`` до нуля, и
    правило вернёт ``engine`` — то есть «правки не требуется» станет истиной, а
    этот узел скажет об этом красным, а не молчанием.
    """
    sdoc = _support()
    written = tomllib.loads(sdoc.MEASUREMENT_PATH.read_text("utf-8"))
    measured = sdoc.measure_pairs()
    limits = sdoc.thresholds()

    assert BRANCH_WITHOUT_A_PIPELINE_CHANGE in sdoc.BRANCHES, (
        f"имя ветки без правки конвейера разошлось с прибором: "
        f"{BRANCH_WITHOUT_A_PIPELINE_CHANGE!r} нет среди {sdoc.BRANCHES}"
    )

    # Смотрятся ровно те пары, по которым правило выводит ветку: обязательный
    # формат и страницы, у которых текстовый слой ЕСТЬ. Скан — предмет ветки
    # OCR (`D-06`), а не выбора парсера, и растворять его здесь значило бы
    # доказывать одну развилку числами другой.
    alive = {
        pair: record
        for pair, record in measured.items()
        if pair[0] == sdoc.MANDATORY_FORMAT and record["chars_per_page_max"] > 0
    }
    tables_below: list[str] = []
    for (fmt, cls), record in sorted(alive.items()):
        if not record["has_table"]:
            continue
        for metric in sdoc.METRICS_TABLE:
            if record[metric] < limits[metric]:
                tables_below.append(
                    f"{cls} ({fmt}): {metric} {record[metric]:.4f} при пороге {limits[metric]}"
                )
    text_below: list[str] = []
    for (fmt, cls), record in sorted(alive.items()):
        for metric in METRICS_THE_BRANCH_IS_DERIVED_FROM:
            if record[metric] < limits[metric]:
                text_below.append(
                    f"{cls} ({fmt}): {metric} {record[metric]:.4f} при пороге {limits[metric]}"
                )

    assert written["branch"] != BRANCH_WITHOUT_A_PIPELINE_CHANGE, (
        "ветка разбора говорит, что правка конвейера НЕ требуется — тогда этот узел "
        "обязан быть переписан в утверждение «условие ветки ложно», а план обязан "
        "записать отказ от правки решением, а не промолчать о нём"
    )
    assert tables_below, (
        "ветка не ``engine``, но ни одна метрика таблицы не ниже порога: "
        "правка конвейера требуется неизвестно чем"
    )
    assert not text_below, (
        "покрытие текста на обязательном формате ниже порога — это ветка ``docling``, "
        "то есть ОСТАНОВКА плана и возврат развилки координатору (цена ветки названа "
        "числом заранее: torch при бюджете диска фазы), а не продолжение:\n  "
        + "\n  ".join(text_below)
    )

    # Вторая половина долга этого плана — OCR, и она выводится НЕ из ветки, а из
    # признака страницы. Ключи названы здесь, чтобы «страниц без текста нет»
    # нельзя было объявить молча удалением класса из набора.
    assert written["ocr_classes"], (
        "классов без текстового слоя в замере нет — тогда ветка OCR не нужна, "
        "и план обязан сказать это решением, а не отсутствием кода"
    )
    assert written["page_without_text_chars_max"] > 0, (
        "порог включения ветки OCR не положителен: признак страницы выродился в "
        "«ноль символов», а страница с колонтитулом и печатью распознанной не является"
    )


def test_the_branch_moved_exactly_the_checks_it_claimed_to_move() -> None:
    """Сравнение «до/после» — УЗЛОМ, а не таблицей в прозе.

    Улучшение, не показанное числом, улучшением не является; улучшение,
    показанное числом ТОЛЬКО в SUMMARY, есть второй дом числа. Поэтому пары
    «было, стало» лежат списком :data:`LIFTED_BY_THE_BRANCH`, и обе половины
    каждой пары сверяются с ЖИВЫМ замером.

    Узел утверждает четыре вещи, и ни одна не выводится из другой:

    1. каждая объявленная проверка БЫЛА ниже порога до правки — иначе поднимать
       было нечего, и запись хвасталась бы чужим здоровьем;
    2. каждая объявленная проверка СТАЛА не ниже порога;
    3. записанные числа совпадают с измеренными — то есть таблица «до/после» не
       пересказ, а слепок;
    4. проверок, поднявшихся ВНЕ списка, нет — улучшение, о котором план не
       говорил, есть улучшение, которого никто не объяснил.
    """
    sdoc = _support()
    baseline = sdoc.measure_pairs()
    produced = sdoc.measure_pipeline_pairs()
    limits = sdoc.thresholds()

    for (fmt, cls, metric), (was, now) in sorted(LIFTED_BY_THE_BRANCH.items()):
        before = baseline[(fmt, cls)][metric]
        after = produced[(fmt, cls)][metric]
        assert before < limits[metric], (
            f"{cls} ({fmt}): {metric} до правки {before:.4f} уже укладывалось в "
            f"{limits[metric]} — поднимать было нечего"
        )
        assert after >= limits[metric], (
            f"{cls} ({fmt}): {metric} после правки {after:.4f} при пороге {limits[metric]}"
        )
        assert before == pytest.approx(was, abs=5e-5), (
            f"{cls} ({fmt}): {metric} «до» записано {was}, измерено {before:.4f}"
        )
        assert after == pytest.approx(now, abs=5e-5), (
            f"{cls} ({fmt}): {metric} «после» записано {now}, измерено {after:.4f}"
        )

    lifted = {
        (fmt, cls, metric)
        for (fmt, cls), record in produced.items()
        for metric in sdoc.METRICS_ALWAYS_DEFINED + sdoc.METRICS_TABLE
        if metric in record and baseline[(fmt, cls)][metric] < limits[metric] <= record[metric]
    }
    assert lifted == set(LIFTED_BY_THE_BRANCH), (
        f"поднялось не то, что объявлено: лишнее {sorted(lifted - set(LIFTED_BY_THE_BRANCH))}, "
        f"объявлено и не поднялось {sorted(set(LIFTED_BY_THE_BRANCH) - lifted)}"
    )


def test_the_text_of_a_page_with_a_layer_did_not_move_at_all() -> None:
    """Вторая половина сравнения: там, где не трогали, НЕ изменилось ничего.

    Ветка обещала «таблицы — `pdfplumber`, текст — движковый». Обещание
    проверяемо ровно одним способом: покрытие текста и порядок чтения на
    классах СО слоем обязаны совпасть до четвёртого знака. Расхождение здесь
    означало бы, что источники всё-таки смешались, — и координаты цитат поехали
    бы молча, потому что узел подсветки сверяет свои данные, а не эти.
    """
    sdoc = _support()
    baseline = sdoc.measure_pairs()
    produced = sdoc.measure_pipeline_pairs()
    moved: list[str] = []
    for pair, record in sorted(baseline.items()):
        if record["chars_per_page_max"] == 0:
            continue  # класс без слоя: ему ветка текст и добавляла
        for metric in sdoc.METRICS_ALWAYS_DEFINED:
            if produced[pair][metric] != pytest.approx(record[metric], abs=5e-5):
                moved.append(
                    f"{pair[1]} ({pair[0]}): {metric} {record[metric]:.4f} -> "
                    f"{produced[pair][metric]:.4f}"
                )
    assert not moved, "текст страницы со слоем изменился — источники смешались:\n  " + "\n  ".join(
        moved
    )


def test_the_pipeline_returns_at_most_one_grid_per_page() -> None:
    """Правило «берём ПЕРВУЮ сетку» не выбирает — потому что выбирать не из чего.

    Прибор берёт первую сетку страницы, и это объявленное правило. Оно честно
    ровно до тех пор, пока сетка на странице одна: выбор среди нескольких по
    похожести на эталон был бы подгонкой метрики. Узел краснеет в день, когда
    выбирать станет из чего, — и тогда правило придётся объявить заново.
    """
    sdoc = _support()
    crowded: list[str] = []
    for entry in sdoc.manifest_entries():
        if entry["format"] != "pdf":
            continue
        page = sdoc.pipeline_page(entry)
        if page is not None and len(page.tables) > 1:
            crowded.append(f"{entry['id']}: сеток {len(page.tables)}")
    assert not crowded, (
        "на странице больше одной сетки — правило начало выбирать:\n  " + "\n  ".join(crowded)
    )


# ---------------------------------------------------------------------------
# Две нарезки — Open Question 1 исследования
# ---------------------------------------------------------------------------
def test_the_two_chunkings_were_compared_on_the_same_set_by_the_same_formulas() -> None:
    """Движковая клаузальная против нашей абзацной — на ТОМ ЖЕ наборе.

    Это единственное число фазы, способное сдвинуть критерий 3 (движком
    измерено 0.406 → 0.812 на попадание нужного пункта в промпт). Откладывать
    его в план `08-10` значило бы принимать решение без него.
    """
    sdoc = _support()
    written = tomllib.loads(sdoc.MEASUREMENT_PATH.read_text("utf-8"))
    chunking = written["chunking"]
    assert set(chunking) == {"clausal", "paragraph"}, (
        f"сравнение нарезок неполно: {sorted(chunking)}"
    )
    for name, record in sorted(chunking.items()):
        for metric in sdoc.METRICS_ALWAYS_DEFINED:
            assert metric in record, f"нарезка {name}: нет метрики {metric}"
        assert "top_k_hit_corpus_scope" in record, f"нарезка {name}: нет доли попадания в top-k"
        assert "top_k_hit_document_scope" in record, f"нарезка {name}: нет доли попадания в top-k"


def test_the_clausal_chunking_buys_its_parts_with_the_span_invariant() -> None:
    """Цена клаузальной нарезки — числом, а не оговоркой.

    Инвариант ``Span`` требует ``raw[char_from:char_to] == quote`` и охраняется
    property-тестом: без него подсветка врёт. Клаузальная часть собирается
    склейкой через пробел, поэтому её ``quote`` подстрокой страницы не является.
    Выигрыш, если он есть, покупается ДЕСЯТЫМ символом контракта движка,
    отдающим ГРАНИЦЫ, — и это развилка координатору, а не правка исполнителя.
    """
    sdoc = _support()
    chunking = tomllib.loads(sdoc.MEASUREMENT_PATH.read_text("utf-8"))["chunking"]
    ours = chunking["paragraph"]["quote_is_a_byte_substring_of_the_page"]
    theirs = chunking["clausal"]["quote_is_a_byte_substring_of_the_page"]
    assert ours == 1.0, f"наша нарезка нарушила собственный инвариант Span: доля подстрок {ours}"
    assert theirs < 1.0, (
        "клаузальная нарезка внезапно даёт побайтовые подстроки — цена исчезла, "
        "и развилку про десятый символ контракта надо пересматривать"
    )
