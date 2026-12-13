"""Заражающая лицензия и запрещённый бинарь ловятся УЗЛОМ, а не ревью.

`CLAUDE.md § Constraints` говорит дословно: «продукт тиражируется ⇒ заражающие
лицензии недопустимы». Заказчик получает дерево скелета версионным артефактом,
и AGPL/GPL в нём едет к нему вместе с кодом. Ревью такое ловит ровно до первого
занятого дня; узел ловит всегда.

**Предметов ТРИ, а не два, и третий — тот самый, который уезжает заказчику.**

а. **Пакеты.** `pymupdf`, `fitz`, `marker-pdf`, `surya-ocr`, `ocrmypdf`,
   `pyannote-audio`, `pyannote`, `gigaam` не объявлены ни в одном из манифестов
   продукта и не импортируются ни в одном исходнике.

б. **Бинари.** `pdftotext`, `pdftoppm`, `gs`, `ghostscript` не запускаются из
   исходников. Проверяется разбором ``ast``: аргументы ``subprocess.*``,
   ``os.system``, ``os.popen`` и ``shutil.which``.
в. **Транзитивные зависимости — ПО ЛОКАМ.** `backend/uv.lock`, `worker/uv.lock`,
   `frontend/package-lock.json`. Манифест объявляет ПРЯМЫЕ зависимости, а
   поставку составляет ЗАМЫКАНИЕ: пакет, приехавший транзитивно, в манифесте не
   виден и в поставке присутствует. Три лока названы ПОИМЁННО, а не собраны
   маской: маска молча перестала бы видеть лок, переименованный или добавленный
   без правки узла, и гейт остался бы зелёным на непросмотренном файле.

**ТРИ ИМЕНИ ВНЕСЕНЫ ПЛАНОМ `09-01`, И ДОВОД У НИХ НЕ ЛИЦЕНЗИОННЫЙ.**
`STACK.md` запрещает `pyannote-audio` поимённо (torch + гейтнутые модели +
медленно на CPU), а `gigaam` — это официальный путь к той же модели
распознавания, карточка которого называет `pyannote-audio==4.0.0` в
рекомендованных версиях. То есть `gigaam` ведёт к `pyannote-audio`, а тот — к
уже запрещённому. **Запрет, написанный только в `STACK.md`, не краснеет**, и
именно поэтому список этого файла шире, чем «заражающие лицензии»: он про то,
что не имеет права уехать заказчику, по какой бы причине это ни было решено.

**Замер, из-за которого существует половина (б).** `command -v pdftotext` на
машине разработчика даёт `/mingw64/bin/pdftotext` — poppler из MSYS2,
**GPL-2.0**, уже лежащий на диске и вызываемый одной строкой ``subprocess``.
Это не гипотетическая угроза, а стоящий на диске соблазн: в отличие от пакета,
его не видно ни в одном манифесте и ни в одном локе.

**Канарейка обязательна на ОБЕ стороны.** Гейт, зелёный на дереве, где
нарушений нет вовсе, неотличим от гейта, который ничего не смотрит, — и
останется зелёным в день, когда нарушение появится в форме, которую он не
разбирает. Поэтому каждая половина доказывается срывом на подсаженном дереве
(``tmp_path``), а не правкой рабочего: гейт, доказанный порчей рабочего дерева,
доказывается ровно один раз.

**Вторая половина канарейки — ЗАКОННОЕ ПРОХОДИТ.** Слово `pymupdf` в
комментарии или в докстроке, объясняющей запрет, гейт красить НЕ должен: иначе
прибор покраснеет о собственное пояснение. Это `Pitfall 5` фазы 7, наступавший
четырежды за один план, и здесь он закрыт узлом, а не осторожностью.
"""

from __future__ import annotations

import ast
import json
import os
import tomllib
from pathlib import Path
from typing import Final

REPO: Final = Path(__file__).resolve().parents[3]

#: Манифесты продукта. Те же два, что у `test_engine_vendoring.py`, и по той же
#: причине: колесо движка не ставится рядом с бэкендом, поэтому часть
#: объявлений живёт в манифесте воркера.
MANIFESTS: Final = (REPO / "backend" / "pyproject.toml", REPO / "worker" / "pyproject.toml")

#: Локи ПОИМЁННО. Замыкание зависимостей — это то, что физически уезжает
#: заказчику; манифест говорит лишь о намерениях.
LOCKS: Final = (
    REPO / "backend" / "uv.lock",
    REPO / "worker" / "uv.lock",
    REPO / "frontend" / "package-lock.json",
)

#: Запрещённые ПАКЕТЫ, и у каждого записан довод: какая лицензия и почему она
#: несовместима с тиражированием. Список без доводов через полгода начнут
#: сокращать «за ненадобностью».
FORBIDDEN_PACKAGES: Final[dict[str, str]] = {
    # AGPL-3.0 либо коммерческая. В продукте, который уезжает заказчику,
    # AGPL заражает весь продукт. Замена — `pypdfium2` (BSD/Apache).
    "pymupdf": "AGPL-3.0",
    # Имя ПАКЕТА, под которым pymupdf встаёт в окружение и импортируется.
    # Без него запрет обходится одной строкой `import fitz`.
    "fitz": "AGPL-3.0, импортное имя pymupdf",
    # GPL-семейство с коммерческими ограничениями. Замена — docling (MIT).
    "marker-pdf": "GPL-семейство",
    "surya-ocr": "GPL-семейство",
    # Тянет Ghostscript (AGPL). Запрещён целиком, а не «аккуратно».
    "ocrmypdf": "тянет Ghostscript, AGPL",
    # --- Запреты фазы 9, и довод у них не лицензионный ------------------------
    #
    # `STACK.md § What NOT to Use` называет пакет поимённо: torch + гейтнутые
    # модели + медленно на CPU, а задача (разделение плеч звонка) решается
    # РАЗДЕЛЬНОЙ ЗАПИСЬЮ (`MixMonitor` r()/t()), то есть не решается вовсе.
    # Запрет, живущий только в STACK.md, не краснеет.
    "pyannote-audio": "STACK.md запрещает поимённо: torch + гейтнутые модели на CPU-only боксе",
    # Имя ПАКЕТА, под которым pyannote-audio импортируется (`import
    # pyannote.audio`). Без него запрет обходится одной строкой — тот же довод,
    # что у пары `pymupdf`/`fitz`.
    "pyannote": "импортное имя pyannote-audio",
    # Официальный путь к GigaAM. Карточка модели называет требуемые версии
    # дословно — включая `pyannote-audio==4.0.0` и `torch==2.8.0`, — то есть
    # тянет уже запрещённое ВМЕСТЕ с 2–3 ГБ torch на машину, где RAM впритык.
    # Та же модель приезжает через `onnx-asr` за `numpy` + уже стоящий
    # `onnxruntime` (план 09-01).
    "gigaam": "официальный путь тянет pyannote-audio==4.0.0 и torch; замена — onnx-asr",
    # --- Запреты фазы 11: библиотеки диаграмм, довод не лицензионный ----------
    #
    # Внесены планом `11-02`. «Ноль диаграмм» до этой правки держала только
    # проза: `02-UI-SPEC.md § 0.5` (UI-библиотека со своими токенами —
    # запрещённая зависимость), `P6-23` (новая зависимость в тиражируемом
    # скелете ради одного виджета — нет), `10-UI-SPEC.md § 0.1` и `P10-24`
    # («диаграмм нет ни одной»; строка § Design System там же называет
    # `recharts`, `chart.js`, `visx`, `nivo` поимённо) и `11-CONTEXT.md
    # <domain>`. Случай тот же слово в слово, что у `pyannote-audio` выше:
    # запрет, живущий только в спецификации, не краснеет. А фаза 11 первой
    # строит поверхность, где диаграмма выглядит уместной: у панели
    # эксплуатации график аптайма есть жанровая норма.
    #
    # Работает для этих имён половина (в): все восемь — имена дистрибутивов
    # npm, и в поставку их везёт `frontend/package-lock.json`. Поэтому в
    # `IMPORT_ONLY_NAMES` НЕ заносится НИ ОДНО из восьми — это настоящие имена
    # дистрибутивов, а не импортные. Половины (а) и (б) разбирают питон и для
    # этих имён молчат законно: фронтендовый импорт без строки в локе не
    # собирается.
    #
    # Форма КАЖДОЙ записи проверена ПРАВИЛОМ ЭТОГО ГЕЙТА (подстрока по сырому
    # тексту после `.lower()`, `forbidden_in_locks`), а не вопросом «стоит ли
    # пакет»: это разные вопросы. Замер `11-02` по трём локам — ноль
    # совпадений у всех восьми записей в той форме, в какой они стоят ниже.
    #
    # React-обёртка над d3 со своими цветами серий, легендой и подсказками —
    # самый частый выбор для «графика аптайма» в React-панели. ИЗМЕРЕНО
    # подсадкой `11-02`: `recharts` 3.10.1 тянет транзитивно `victory-vendor`,
    # поэтому его подсадка красит ещё и запись `victory` — и это верно, а не
    # шум: `victory-vendor` есть d3, упакованный библиотекой Victory.
    "recharts": "библиотека диаграмм на React: «ноль диаграмм» (10-UI-SPEC § 0.1, 11-CONTEXT)",
    # Рисует диаграммы на canvas со своей палитрой. React-обёртка
    # `react-chartjs-2` без него не работает (`chart.js` — её peer-зависимость
    # и встаёт в лок вместе с ней), поэтому ствола хватает на обе.
    "chart.js": "библиотека диаграмм на canvas, ствол react-chartjs-2: «ноль диаграмм» (§ 0.1)",
    # ОБЛАСТЬЮ, а не стволом, и это ЗАМЕР, а не осторожность. Голый `visx`
    # даёт попадание `frontend/package-lock.json:1536` — фрагмент
    # `…wkviSxaKnG0BYg==` внутри хеша целостности `@radix-ui/react-slider`
    # 1.4.7, примитива, стоящего в дереве с фазы 1. Гейт покраснел бы на Radix
    # и назвал бы `visx`, отправив читателя искать диаграмму, которой нет, — а
    # следующим шагом ослабили бы матчер. `@` в алфавите base64 отсутствует,
    # поэтому хеш области `@visx/` дать не может. Сужения покрытия обмен не
    # стоит: visx публикуется ТОЛЬКО областью (`@visx/shape`, `@visx/xychart`…).
    # Прецедент формы — `@blueprintjs/*` в `02-UI-SPEC.md § 0.5`.
    "@visx/": "набор примитивов диаграмм поверх d3, только областью @visx/*: «ноль диаграмм»",
    # ОБЛАСТЬЮ по тому же доводу, что `@visx/`: ствол `nivo` — четыре буквы
    # алфавита base64, то есть того же класса, что `visx`, и следующий же хеш
    # целостности может его дать. nivo публикуется ТОЛЬКО областью
    # (`@nivo/core`, `@nivo/line`…), поэтому область покрывает всё.
    "@nivo/": "библиотека диаграмм на React и d3, только областью @nivo/*: «ноль диаграмм»",
    # Компоненты диаграмм Formidable. Публикуется стволом и семейством
    # `victory-*` (`victory-core`, `victory-chart`, `victory-vendor`), и все
    # они содержат ствол подстрокой — одна запись ловит всё семейство.
    "victory": "компоненты диаграмм на React, семейство victory-*: «ноль диаграмм» (§ 0.1)",
    # SVG-диаграммы со своей темой и своими цветами состояний. React-обёртка
    # `react-apexcharts` требует его peer-зависимостью — ствола хватает.
    "apexcharts": "библиотека SVG-диаграмм со своей темой: «ноль диаграмм» (10-UI-SPEC § 0.1)",
    # Научные графики Plotly. Все пути к нему — `plotly.js-dist`,
    # `plotly.js-basic-dist`, обёртка `react-plotly.js` — содержат
    # `plotly.js` подстрокой. Ствол `plotly` без `.js` не взят: состав закрыт
    # контрактом (`11-UI-SPEC.md` § Задачи, БЛОКИРУЮЩИЕ, Г), а голый ствол
    # распространил бы запрет на питоновский `plotly` в `uv.lock` — решение
    # про бэкенд, которого контракт экрана не принимал.
    "plotly.js": "библиотека научных графиков, все дистрибутивы plotly.js*: «ноль диаграмм»",
    # Apache ECharts; обёртка `echarts-for-react` содержит ствол подстрокой.
    #
    # **`echarts` есть подстрока `recharts`: подсадка `recharts` даст ДВЕ
    # строки отказа на ОДНО нарушение.** Удвоение допустимо — гейт не
    # ошибается, он повторяется — и НЕ чинится сужением этой записи или
    # матчера: прецедент довода тот же, что у `IMPORT_ONLY_NAMES` ниже и в
    # `forbidden_in_locks` («дублировал бы находку, превращая одно нарушение в
    # два»), но там удвоение снято потому, что имя импортное, а здесь оба
    # имени — настоящие дистрибутивы, и снимать нечего.
    "echarts": "библиотека диаграмм Apache ECharts: «ноль диаграмм» (10-UI-SPEC § 0.1, 11-CONTEXT)",
}

#: Имена, которые есть ТОЛЬКО импортные, и в замыкании зависимостей как имена
#: дистрибутивов не встречаются. Половина (в) их пропускает: подстрока `fitz` или
#: `pyannote` в локе поймала бы чужой пакет либо удвоила бы находку по настоящему
#: имени дистрибутива. Половины (а) и (б) их проверяют — там они и работают.
IMPORT_ONLY_NAMES: Final = frozenset({"fitz", "pyannote"})

#: Запрещённые БИНАРИ. Каждый лежит либо может лежать в `PATH` и зовётся одной
#: строкой, не появляясь ни в манифесте, ни в локе.
FORBIDDEN_BINARIES: Final[dict[str, str]] = {
    # poppler. ИЗМЕРЕНО на этой машине: /mingw64/bin/pdftotext существует.
    "pdftotext": "poppler, GPL-2.0",
    "pdftoppm": "poppler, GPL-2.0",
    # Ghostscript. Короткое имя — поэтому сверяется ТОЧНЫМ равенством токена
    # argv, а не вхождением подстроки: подстрока «gs» есть в половине слов.
    "gs": "Ghostscript, AGPL-3.0",
    "ghostscript": "Ghostscript, AGPL-3.0",
}

#: Вызовы, чей первый аргумент есть имя внешней программы.
PROCESS_CALLS: Final = frozenset(
    {"run", "call", "check_call", "check_output", "Popen", "system", "popen", "which"}
)

#: Чужие деревья. Запрещённый пакет, приехавший транзитивно в венв, — это
#: предмет ЛОКА, а не исходников: сканировать венв значит красить гейт о чужие
#: зависимости, которые мы не объявляли и не ставили руками.
PRUNED_DIRS: Final = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".idea",
        ".vscode",
    }
)

#: Расширения исходников продукта, которые разбираются.
PYTHON_SOURCES: Final = ".py"


def _python_files(root: Path) -> list[Path]:
    """Исходники ``.py`` внутри ``root``, минуя чужие деревья."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in PRUNED_DIRS]
        for filename in filenames:
            if filename.endswith(PYTHON_SOURCES):
                found.append(Path(dirpath) / filename)
    return sorted(found)


def _imports_in(tree: ast.AST, where: str) -> list[str]:
    """Импорты запрещённых пакетов в одном разобранном модуле.

    Разбор ``ast``, а не регулярка, и это несущее: слово `pymupdf` в
    комментарии или в докстроке — ЗАКОННО (им объясняют запрет), а
    ``import fitz`` — нет. Регулярка эти два случая не различает, и прибор
    покраснел бы о собственное пояснение.
    """
    offenders: list[str] = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            root_package = name.split(".")[0].replace("_", "-").lower()
            if root_package in FORBIDDEN_PACKAGES:
                offenders.append(f"{where}: import {name} ({FORBIDDEN_PACKAGES[root_package]})")
    return offenders


def _argv_literals(node: ast.Call) -> list[str]:
    """Строковые литералы, которые уедут во внешнюю программу как argv.

    Берутся первый позиционный аргумент и, если он список или кортеж, его
    элементы: и ``run("gs")``, и ``run(["gs", "-q"])`` — один и тот же запуск.
    """
    if not node.args:
        return []
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return [first.value]
    if isinstance(first, ast.List | ast.Tuple):
        return [
            element.value
            for element in first.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
    return []


def _binary_calls_in(tree: ast.AST, where: str) -> list[str]:
    """Запуски запрещённых внешних программ в одном разобранном модуле.

    Сверка ТОЧНЫМ равенством токена argv с именем программы. Вхождение
    подстроки здесь негодно: «gs» встречается внутри доброй половины слов, и
    гейт на подстроке был бы красным о ``settings`` и ``logs``.
    """
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = node.func.attr if isinstance(node.func, ast.Attribute) else None
        if isinstance(node.func, ast.Name):
            called = node.func.id
        if called not in PROCESS_CALLS:
            continue
        for token in _argv_literals(node):
            program = Path(token).name.lower().removesuffix(".exe")
            if program in FORBIDDEN_BINARIES:
                offenders.append(f"{where}: запуск {token} ({FORBIDDEN_BINARIES[program]})")
    return offenders


def scan_tree(root: Path) -> tuple[list[str], list[str]]:
    """ОДИН обход и ОДИН разбор на оба предмета: импорты и запуски.

    Два отдельных обхода читали и парсили бы каждый файл дерева дважды —
    замерено 10 с в быстрой полосе при объявленном бюджете обратной связи 19 с
    на ВЕСЬ прогон. Предмета два, дерево одно; разделять надо утверждения, а не
    чтение диска.
    """
    imports: list[str] = []
    calls: list[str] = []
    for path in _python_files(root):
        try:
            tree = ast.parse(path.read_text("utf-8"))
        except (SyntaxError, UnicodeDecodeError):  # pragma: no cover — чужой мусор
            continue
        where = path.relative_to(root).as_posix()
        imports += _imports_in(tree, where)
        calls += _binary_calls_in(tree, where)
    return sorted(imports), sorted(calls)


def forbidden_imports(root: Path) -> list[str]:
    """Импорты запрещённых пакетов в исходниках под ``root``."""
    return scan_tree(root)[0]


def forbidden_binary_calls(root: Path) -> list[str]:
    """Запуски запрещённых внешних программ в исходниках под ``root``."""
    return scan_tree(root)[1]


_repo_scan: tuple[list[str], list[str]] | None = None


def repo_scan() -> tuple[list[str], list[str]]:
    """Обход РАБОЧЕГО дерева — один раз на сессию.

    Кэшируется только этот корень и только он: канарейки подсаживают файлы во
    временное дерево и зовут обход повторно, и кэш по произвольному корню
    вернул бы им вчерашний ответ — то есть сделал бы канарейку зелёной от
    памяти, а не от разбора.
    """
    global _repo_scan
    if _repo_scan is None:
        _repo_scan = scan_tree(REPO)
    return _repo_scan


def forbidden_in_locks(locks: tuple[Path, ...]) -> list[str]:
    """Запрещённые имена в ЗАМЫКАНИИ зависимостей.

    Локи читаются как СЫРОЙ ТЕКСТ построчно, а не разбираются форматом, и это
    решение: у `uv.lock` и у `package-lock.json` разные схемы и разные версии
    схем, а предмет один — встречается ли имя пакета в замыкании. Разбор
    формата добавил бы способ ослепнуть на смене схемы.
    """
    offenders: list[str] = []
    for lock in locks:
        if not lock.exists():
            offenders.append(f"{lock.name}: ЛОКА НЕТ — замыкание зависимостей не просмотрено")
            continue
        for number, line in enumerate(lock.read_text("utf-8").splitlines(), start=1):
            lowered = line.lower().replace("_", "-")
            for package, licence in FORBIDDEN_PACKAGES.items():
                if package in IMPORT_ONLY_NAMES:
                    # Импортные имена (`fitz` у pymupdf, `pyannote` у
                    # pyannote-audio): в локах они не встречаются как имена
                    # дистрибутивов, а как подстроки ловили бы чужие пакеты —
                    # и `pyannote` вдобавок дублировал бы находку по
                    # `pyannote-audio`, превращая одно нарушение в два.
                    continue
                if package in lowered:
                    offenders.append(f"{lock.name}:{number}: {package} ({licence})")
    return sorted(offenders)


def _declared_requirements() -> list[str]:
    """Строки требований из ОБОИХ манифестов, включая экстры и dev-группы."""
    declared: list[str] = []
    for manifest in MANIFESTS:
        if not manifest.exists():  # pragma: no cover — оба есть в дереве
            continue
        config = tomllib.loads(manifest.read_text("utf-8"))
        declared += list(config.get("project", {}).get("dependencies", []))
        for extra in config.get("project", {}).get("optional-dependencies", {}).values():
            declared += [item for item in extra if isinstance(item, str)]
        for group in config.get("dependency-groups", {}).values():
            declared += [item for item in group if isinstance(item, str)]
    return declared


# ---------------------------------------------------------------------------
# (а) Пакеты
# ---------------------------------------------------------------------------
def test_no_forbidden_package_is_declared_in_either_manifest() -> None:
    """Ни один заражающий пакет не объявлен прямой зависимостью."""
    offenders = [
        f"{item} ({FORBIDDEN_PACKAGES[package]})"
        for item in _declared_requirements()
        for package in FORBIDDEN_PACKAGES
        if item.replace("_", "-").lower().startswith(package)
    ]
    assert not offenders, f"заражающая лицензия объявлена в манифесте продукта: {offenders}"


def test_no_forbidden_package_is_imported_anywhere_in_the_tree() -> None:
    """Ни один заражающий пакет не импортируется из исходников продукта."""
    offenders, _ = repo_scan()
    assert not offenders, f"импорт заражающего пакета: {offenders}"


# ---------------------------------------------------------------------------
# (б) Бинари
# ---------------------------------------------------------------------------
def test_no_forbidden_binary_is_launched_from_the_sources() -> None:
    """Ни один GPL-бинарь не запускается из исходников продукта."""
    _, offenders = repo_scan()
    assert not offenders, f"запуск GPL-бинаря из кода продукта: {offenders}"


# ---------------------------------------------------------------------------
# (в) Локи
# ---------------------------------------------------------------------------
def test_no_forbidden_package_rides_transitively_in_any_of_the_three_locks() -> None:
    """Замыкание зависимостей чисто во всех трёх локах, названных поимённо."""
    offenders = forbidden_in_locks(LOCKS)
    assert not offenders, f"заражающая лицензия в замыкании зависимостей: {offenders}"


# ---------------------------------------------------------------------------
# Канарейки: гейт ЛОВИТ, и законное ПРОХОДИТ
# ---------------------------------------------------------------------------
def test_the_package_half_actually_catches_a_planted_import(tmp_path: Path) -> None:
    """Подсаженный ``import fitz`` обязан находиться."""
    assert forbidden_imports(tmp_path) == [], "пустое дерево не может быть грязным"

    planted = tmp_path / "backend" / "src" / "corecrm" / "app"
    planted.mkdir(parents=True)
    (planted / "render.py").write_text("import fitz\n", encoding="utf-8")
    assert len(forbidden_imports(tmp_path)) == 1, forbidden_imports(tmp_path)

    # Форма `from pymupdf import ...` — то же нарушение другой записью.
    (planted / "second.py").write_text("from pymupdf import Document\n", encoding="utf-8")
    assert len(forbidden_imports(tmp_path)) == 2, forbidden_imports(tmp_path)

    # А внутри чужого дерева — законно: колесо в венве лежит физически внутри
    # репозитория, и это установленная зависимость, а не наш исходник.
    legitimate = tmp_path / "backend" / ".venv" / "Lib" / "site-packages" / "fitz"
    legitimate.mkdir(parents=True)
    (legitimate / "__init__.py").write_text("import fitz\n", encoding="utf-8")
    assert len(forbidden_imports(tmp_path)) == 2, forbidden_imports(tmp_path)


def test_the_phase_nine_names_are_actually_caught_and_the_prose_is_not(tmp_path: Path) -> None:
    """Канарейка ТРЁХ имён, внесённых планом `09-01`.

    Список без канарейки — это список: он зелен на дереве, где нарушений нет
    вовсе, и останется зелёным в день, когда нарушение появится в форме, которую
    разбор не различает. Здесь разных форм две, и обе проверяются: `import
    gigaam` берётся корнем имени, а `from pyannote.audio import …` — корнем
    ПУНКТИРНОГО имени, то есть ловится строкой `pyannote`, а не
    `pyannote-audio`.

    Вторая половина обязательна по тому же правилу, что у остальных: прозаичное
    упоминание запрета гейт красить НЕ должен, иначе прибор покраснеет о
    собственное пояснение — а этот файл теперь называет `gigaam` и
    `pyannote-audio` в трёх местах.
    """
    planted = tmp_path / "worker" / "src"
    planted.mkdir(parents=True)

    (planted / "recogniser.py").write_text("import gigaam\n", encoding="utf-8")
    assert len(forbidden_imports(tmp_path)) == 1, forbidden_imports(tmp_path)

    (planted / "diarise.py").write_text("from pyannote.audio import Pipeline\n", encoding="utf-8")
    assert len(forbidden_imports(tmp_path)) == 2, forbidden_imports(tmp_path)

    # Разрешённый путь к той же модели красить нельзя: иначе гейт запретил бы
    # решение фазы вместо того, которое она отвергла.
    (planted / "allowed.py").write_text("import onnx_asr\n", encoding="utf-8")
    assert len(forbidden_imports(tmp_path)) == 2, forbidden_imports(tmp_path)

    (planted / "explains.py").write_text(
        '"""gigaam тянет pyannote-audio==4.0.0 — поэтому взят onnx-asr."""\n',
        encoding="utf-8",
    )
    assert len(forbidden_imports(tmp_path)) == 2, forbidden_imports(tmp_path)


def test_the_binary_half_actually_catches_a_planted_subprocess(tmp_path: Path) -> None:
    """Подсаженный ``subprocess.run(["pdftotext", ...])`` обязан находиться."""
    assert forbidden_binary_calls(tmp_path) == [], "пустое дерево не может быть грязным"

    planted = tmp_path / "worker" / "src"
    planted.mkdir(parents=True)
    (planted / "parse.py").write_text(
        'import subprocess\n\nsubprocess.run(["pdftotext", "x.pdf", "-"])\n', encoding="utf-8"
    )
    assert len(forbidden_binary_calls(tmp_path)) == 1, forbidden_binary_calls(tmp_path)

    # Путь вместо голого имени — тот же запуск. Это и есть форма, в которой
    # соблазн реален: бинарь ЛЕЖИТ на машине по абсолютному пути.
    (planted / "second.py").write_text(
        'import subprocess\n\nsubprocess.check_output("/mingw64/bin/pdftotext")\n', encoding="utf-8"
    )
    assert len(forbidden_binary_calls(tmp_path)) == 2, forbidden_binary_calls(tmp_path)

    # `shutil.which` — разведка перед запуском, и она тоже предмет гейта.
    (planted / "third.py").write_text('import shutil\n\nshutil.which("gs")\n', encoding="utf-8")
    assert len(forbidden_binary_calls(tmp_path)) == 3, forbidden_binary_calls(tmp_path)


def test_the_lock_half_actually_catches_a_planted_line(tmp_path: Path) -> None:
    """Подсаженная строка `pymupdf` во ВРЕМЕННОЙ копии лока обязана находиться.

    Копия, а не рабочий лок: гейт, доказанный порчей рабочего дерева,
    доказывается ровно один раз, а `uv.lock` ещё и чинится не правкой руками.
    """
    copied = tmp_path / "worker-uv.lock"
    copied.write_text(
        (REPO / "worker" / "uv.lock").read_text("utf-8")
        + '\n[[package]]\nname = "pymupdf"\nversion = "1.28.0"\n',
        encoding="utf-8",
    )
    offenders = forbidden_in_locks((copied,))
    assert len(offenders) == 1, offenders
    assert "pymupdf" in offenders[0]

    # Отсутствие лока — тоже находка, а не тишина: гейт, молча пропускающий
    # непросмотренный файл, охраняет ровно ничего.
    missing = forbidden_in_locks((tmp_path / "нет-такого.lock",))
    assert len(missing) == 1 and "ЛОКА НЕТ" in missing[0], missing


#: Восемь записей фазы 11 в той ФОРМЕ, в какой npm кладёт пакет в лок: ключ
#: `node_modules/<имя>`. Для областей и семейств взят настоящий дистрибутив, а
#: не сама запись: запись, проверенная на самой себе, проверяет подстроку, а не
#: то, что ставит `npm install`.
PHASE_ELEVEN_CHART_FORMS: Final[dict[str, str]] = {
    "recharts": "node_modules/recharts",
    "chart.js": "node_modules/chart.js",
    "@visx/": "node_modules/@visx/xychart",
    "@nivo/": "node_modules/@nivo/line",
    "victory": "node_modules/victory-chart",
    "apexcharts": "node_modules/apexcharts",
    "plotly.js": "node_modules/plotly.js-dist-min",
    "echarts": "node_modules/echarts",
}


def test_the_phase_eleven_chart_names_are_each_caught_by_their_own_name(tmp_path: Path) -> None:
    """Канарейка ВОСЬМИ имён, внесённых планом `11-02`, — каждое своим именем.

    Список без канарейки — это список (довод узла фазы 9 выше). Подсадка
    `recharts` настоящей установкой прогнана планом `11-02` один раз и
    откатана; этот узел держит то же утверждение для ВСЕХ ВОСЬМИ и навсегда, на
    временной копии лока — гейт, доказанный порчей рабочего дерева,
    доказывается ровно один раз.

    Требуется РАВЕНСТВО множества найденных имён, а не «что-то нашлось»: отказ
    без имени на девятом пакете отправит читателя искать вручную, а отказ
    ЧУЖИМ именем — искать не то. Единственное объявленное исключение —
    удвоение `recharts` → `{recharts, echarts}` (комментарий у записи
    `echarts`): оно здесь ЗАКРЕПЛЕНО, чтобы его не «починили» сужением.
    """
    clean = (REPO / "frontend" / "package-lock.json").read_text("utf-8")
    assert forbidden_in_locks((REPO / "frontend" / "package-lock.json",)) == []

    for name, form in PHASE_ELEVEN_CHART_FORMS.items():
        copied = tmp_path / f"{form.replace('/', '-')}.package-lock.json"
        copied.write_text(clean + f'\n    "{form}": {{\n', encoding="utf-8")
        found = {
            offender.split(": ", 1)[1].split(" (", 1)[0]
            for offender in forbidden_in_locks((copied,))
        }
        expected = {"recharts", "echarts"} if name == "recharts" else {name}
        assert found == expected, f"{form}: гейт назвал {sorted(found)}, ждали {sorted(expected)}"

    # Все восемь — в словаре гейта и ни одно не импортное: импортное имя
    # половина (в) ПРОПУСКАЕТ, то есть занесение туда выключило бы запрет.
    assert set(PHASE_ELEVEN_CHART_FORMS) <= set(FORBIDDEN_PACKAGES)
    assert not set(PHASE_ELEVEN_CHART_FORMS) & IMPORT_ONLY_NAMES

    # Две записи — ОБЛАСТЯМИ, и упрощение до ствола обязано краснеть ЗДЕСЬ, с
    # доводом, а не в главном узле — словом `visx` на хеше Radix.
    for stem in ("visx", "nivo"):
        assert stem not in FORBIDDEN_PACKAGES, (
            f"ствол `{stem}` вместо области `@{stem}/`: правило гейта сверяет ПОДСТРОКОЙ, и "
            "голый `visx` уже совпадает внутри хеша целостности `@radix-ui/react-slider` "
            "(замер `11-02`); `@` в алфавите base64 нет, поэтому область хешем не совпадёт"
        )


def test_the_gate_lets_the_legitimate_mention_through(tmp_path: Path) -> None:
    """Слово запрета В КОММЕНТАРИИ и В ДОКСТРОКЕ гейт НЕ красит.

    Иначе прибор покраснеет о собственное пояснение: этот файл сам называет
    `pymupdf` и `pdftotext` по имени, и он лежит внутри просматриваемого
    дерева. `Pitfall 5` фазы 7, наступавший четырежды за один план.
    """
    planted = tmp_path / "backend" / "src"
    planted.mkdir(parents=True)
    (planted / "explains.py").write_text(
        '"""Почему pymupdf запрещён: AGPL-3.0 в тиражируемом продукте.\n\n'
        'Замена — pypdfium2. Бинарь pdftotext (poppler, GPL-2.0) тоже нельзя.\n"""\n'
        "# marker-pdf и surya-ocr — GPL-семейство, ocrmypdf тянет Ghostscript.\n"
        'FORBIDDEN = ("pymupdf", "pdftotext", "gs")\n',
        encoding="utf-8",
    )
    assert forbidden_imports(tmp_path) == [], forbidden_imports(tmp_path)
    assert forbidden_binary_calls(tmp_path) == [], forbidden_binary_calls(tmp_path)


def test_the_walk_skips_foreign_trees_by_name() -> None:
    """`PRUNED_DIRS` объявляет границу обхода, и граница названа.

    Без `.venv` и `node_modules` гейт красил бы дерево о ЧУЖИЕ зависимости:
    установленный пакет физически лежит внутри репозитория, и это законно —
    предмет замыкания зависимостей, а не наших исходников. Утверждение
    объявляет границу, а не прячет её.
    """
    assert {".venv", "node_modules"} <= PRUNED_DIRS
    for path in _python_files(REPO):
        parts = set(path.relative_to(REPO).parts)
        assert not (parts & PRUNED_DIRS), f"обход зашёл в чужое дерево: {path}"


def test_every_forbidden_name_carries_the_reason_it_is_forbidden() -> None:
    """У каждого имени записан довод. Список без доводов начнут сокращать.

    Довод — это то, что следующий агент обязан оспорить фактом, если захочет
    снять имя. Пустая строка рядом с именем делает запрет вкусом.
    """
    for name, reason in {**FORBIDDEN_PACKAGES, **FORBIDDEN_BINARIES}.items():
        assert reason.strip(), f"{name}: запрет без довода"


def test_the_three_locks_are_named_one_by_one_and_all_three_exist() -> None:
    """Три лока названы поимённо и все три лежат в дереве.

    Поимённо, а не маской: маска молча перестала бы видеть лок, переименованный
    или добавленный без правки узла, и гейт остался бы зелёным на
    непросмотренном замыкании.
    """
    assert len(LOCKS) == 3, LOCKS
    assert {lock.name for lock in LOCKS} == {"uv.lock", "package-lock.json"}
    for lock in LOCKS:
        assert lock.is_file(), f"лок не найден: {lock}"
    # И `package-lock.json` разбирается как JSON — то есть это действительно
    # замыкание npm, а не одноимённый файл.
    json.loads((REPO / "frontend" / "package-lock.json").read_text("utf-8"))
