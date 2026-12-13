"""PLAT-05: строка с именем одного заказчика внутри общего слоя отгружается ВСЕМ.

Оплаченный урок, а не гипотеза: строка «Контекст из базы клуба:» жила в общем
слое движка и уехала каждому продукту — юрист узнал, что доказательства взяты из
базы социального клуба (`E:/RAM Crusher/docs/PRODUCT-BOUNDARY.md`). Стоимость
сканера сейчас, пока в дереве почти ничего нет, — один файл; стоимость потом —
разбор уже протёкших строк.

**Скан намеренно ограничен НЕДОКСТРИНГОВЫМИ литералами в Python.** Комментарий
или докстрока, называющие заказчика, легитимны и невидимы рантайму: отгружается
не пояснение, а строка, которую увидит пользователь или модель. Более широкое
правило падало на собственных пояснениях в движке — а над-широкие правила
удаляют, вместо того чтобы соблюдать.

**RU-специфика — не вокабуляр заказчика (D-07).** «ИНН», «КПП», «ОГРН»,
«юридический адрес» — признаки российского рынка, на который сделан продукт, и
в списке запрещённых слов им не место. В списке место именам конкретных
компаний, их продуктов, их доменов и их внутреннего жаргона.

Сканируются восемь поверхностей, а не только код: промпты, few-shot-примеры,
дефолты и enum'ы, списки шума, сид, тесты и фикстуры, **шаблоны логов и
сообщений об ошибках** и строки интерфейса (PITFALLS A8). Фикстуры включены с
первого дня намеренно: «в тестах же можно» — самая частая дыра в этой границе.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

VOCABULARY_FILE = Path(__file__).parent / "banned_vocabulary.toml"
BANNED = tomllib.loads(VOCABULARY_FILE.read_text("utf-8"))

#: Канарейка входит в шаблон наравне со словами заказчиков: зондирующее слово в
#: продукте — такая же ошибка, как имя заказчика, а канареечный тест без него
#: пришлось бы строить на втором, отдельно живущем шаблоне.
BANNED_WORDS: tuple[str, ...] = (*BANNED["words"], BANNED["canary"])

# Пустой список слов дал бы пустой шаблон, а пустой шаблон совпадает с любой
# позицией в любой строке. Сканер превратился бы в генератор шума, шум бы
# отключили. Отказ должен наступить здесь и быть понятным.
assert BANNED_WORDS, "banned_vocabulary.toml не содержит ни одного слова"
assert all(word.strip() for word in BANNED_WORDS), "в списке есть пустое слово"

PATTERN = re.compile("|".join(map(re.escape, BANNED_WORDS)), re.IGNORECASE)

#: Пять деревьев, каждое со своей причиной.
#:
#: **Четвёртое добавлено планом 02-18, и без него его же требование было бы
#: вакуумным.** Ручной слой эталона (`tests/eval/manual_anchors.toml`, D-26) —
#: это тексты, которые уезжают в prefill модели: письма, вопросы и ожидаемые
#: ответы, написанные РУКАМИ. План требует, чтобы имени заказчика в них не было,
#: и утверждать это, не показав файл сканеру, значило бы завести узел, который
#: зелен по построению. Тот же каталог несёт литералы канареек инъекции — они
#: тоже видимый модели текст.
#:
#: **Пятое добавлено планом 12-05** (решение A2, `12-PATTERNS.md` факт 5): образец
#: слоя заказчика лежит в репозитории скелета и копируется КАЖДЫМ заказчиком как
#: начало своего слоя. Имя одного заказчика в образце уехало бы всем остальным —
#: та же граница PLAT-05, только на шаг дальше по поставке.
SCANNED_TREES = [
    REPO / "backend" / "src" / "corecrm",  # код, промпты, дефолты, шаблоны логов, генератор сида
    REPO / "frontend" / "src",  # строки интерфейса
    REPO / "backend" / "tests" / "fixtures",  # «в тестах же можно» — самая частая дыра
    REPO / "backend" / "tests" / "eval",  # ручной слой эталона и тексты инъекций (D-26, D-52)
    REPO / "customer-layer-template",  # образец слоя заказчика: копируется каждым (12-05)
]

#: Образец слоя — отдельной константой: узел полноты ниже обходит именно его.
LAYER_TEMPLATE = REPO / "customer-layer-template"

#: Расширения, читаемые как сырой текст. `.css` добавлено к списку из
#: исследования потому, что `frontend/src/styles/` физически существует: `content:`
#: и имена шрифтов — такие же видимые строки, как надписи в разметке.
#:
#: **`.toml` добавлено планом 09-02, и без него его же требование было бы
#: вакуумным.** Золотые наборы объявляют свой текст в манифестах: разметка
#: страниц `golden_pages/markup/*.toml` и эталонные транскрипты дорожек
#: `stt_golden/manifest.toml` — это написанные руками реплики и договорные
#: формулировки, то есть ровно тот текст, который уезжает в сравнение с выдачей
#: модели. Оба манифеста лежат в сканируемом дереве `backend/tests/eval`, но до
#: этой строки сканер их НЕ ЧИТАЛ: суффикса в списке не было, и «вокабуляра в
#: наборе нет» означало «сканер до набора не дотянулся».
#:
#: **`.sh` добавлено планом 12.1-04:** с ним образец слоя получил сценарий сверки
#: колёс `verify-wheels.sh`, а его строки отказа оператор читает у заказчика —
#: такой же видимый текст, как README. Других `.sh` в сканируемых деревьях нет.
TEXT_SUFFIXES = frozenset(
    {
        ".md",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".sql",
        ".jinja",
        ".j2",
        ".csv",
        ".css",
        ".toml",
        ".sh",
    }
)

#: Файлы без суффикса, читаемые как сырой текст, — по ИМЕНИ. **Добавлено планом
#: 12-05:** у `Path("Dockerfile").suffix` и `Path(".gitignore").suffix` суффикса нет,
#: и `Dockerfile` образца слоя (строки `LABEL`, комментарии, аргументы сборки)
#: оставался бы непрочитанным внутри сканируемого дерева. Полноту держит узел
#: `test_every_file_of_the_layer_template_is_read_by_the_scanner`.
TEXT_NAMES = frozenset({"Dockerfile", ".gitignore", ".dockerignore"})

#: Строковые литералы этих файлов разбираются как код фронтенда.
SCRIPT_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})

#: Каталоги сборки и окружения: чужой код, не наша поставка.
SKIPPED_DIRS = frozenset({"__pycache__", "node_modules", ".venv", "dist", ".vite", "build"})


def _display(path: Path) -> str:
    """Путь относительно корня репозитория; для временных деревьев — как есть."""
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def _python_string_literals(path: Path) -> Iterator[tuple[int, str]]:
    """Недокстринговые строковые литералы файла.

    Докстроки отбрасываются по идентичности узла, а не по содержимому: у модуля,
    функции и класса докстрокой является ровно первый ``Expr`` с константой-строкой
    в теле, и только он.
    """
    source = path.read_text("utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:  # pragma: no cover - непарсящийся файл в дереве
        raise AssertionError(f"{_display(path)} не разбирается как Python: {exc}") from exc

    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            docstrings.add(id(body[0].value))

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            yield node.lineno, node.value


def _read_as_text(path: Path) -> bool:
    """Читает ли сканер файл построчно (не-Python): по суффиксу или по имени."""
    return path.suffix in SCRIPT_SUFFIXES or path.suffix in TEXT_SUFFIXES or path.name in TEXT_NAMES


def scan(trees: Iterable[Path]) -> list[str]:
    """Найти вокабуляр заказчика в переданных деревьях.

    Возвращает список находок «путь:строка: фрагмент». Пустой список — чисто.

    Несуществующее дерево — отказ, а не пустой результат: сканер, направленный
    в никуда, зелёный по той же причине, по которой зелёный отключённый сканер.
    """
    offenders: list[str] = []
    for root in trees:
        assert root.exists(), f"сканируемое дерево не существует: {_display(root)}"
        for path in sorted(root.rglob("*")):
            if not path.is_file() or SKIPPED_DIRS & set(path.parts):
                continue
            if path.suffix == ".py":
                for lineno, value in _python_string_literals(path):
                    if PATTERN.search(value):
                        offenders.append(f"{_display(path)}:{lineno}: {value[:60]!r}")
            elif _read_as_text(path):
                text = path.read_text("utf-8", errors="replace")
                for lineno, line in enumerate(text.splitlines(), 1):
                    if PATTERN.search(line):
                        offenders.append(f"{_display(path)}:{lineno}: {line.strip()[:60]!r}")
    return offenders


def test_the_word_list_lives_outside_every_scanned_tree() -> None:
    """Pitfall 5: список внутри сканируемого дерева краснеет на самом себе.

    Дальше сценарий предсказуем — сканирование сужают или тест отключают.
    Поэтому расположение файла проверяется машиной, а не помнится.
    """
    inside = [_display(tree) for tree in SCANNED_TREES if VOCABULARY_FILE.is_relative_to(tree)]
    assert not inside, f"banned_vocabulary.toml перенесён внутрь сканируемого дерева: {inside}"


def test_no_customer_vocabulary_anywhere_in_the_skeleton() -> None:
    """PLAT-05. Имя заказчика в коде, промптах, сидах, фикстурах, логах или UI."""
    offenders = scan(SCANNED_TREES)
    assert offenders == [], "вокабуляр заказчика в скелете:\n  " + "\n  ".join(offenders)


def test_scanner_actually_catches(tmp_path: Path) -> None:
    """Канарейка. Без неё «чисто» неотличимо от «сканер ничего не смотрит».

    Проверяются обе половины механизма разом: текстовая (шаблон промпта) и
    Python-литеральная (строка в коде).
    """
    canary = BANNED["canary"]
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "system.jinja").write_text(
        f"Мы работаем с компанией {canary}.", encoding="utf-8"
    )
    (tmp_path / "code.py").write_text(f'LEAD = "База {canary}"\n', encoding="utf-8")

    offenders = scan([tmp_path])
    assert len(offenders) == 2, f"сканер нашёл {len(offenders)} вместо двух: {offenders}"
    assert any("system.jinja" in item for item in offenders), offenders
    assert any("code.py" in item for item in offenders), offenders


def test_the_scanner_reads_toml_because_the_golden_sets_declare_their_text_there(
    tmp_path: Path,
) -> None:
    """Отдельная канарейка на суффикс, добавленный планом 09-02.

    Канарейка выше проверяет механизм на `.jinja` и на `.py`. Она осталась бы
    зелёной и с выброшенным из списка `.toml` — то есть не доказывала бы, что
    манифест золотого набора виден сканеру. А именно в манифесте и живёт текст:
    эталонные транскрипты дорожек (`stt_golden/manifest.toml`) и разметка
    страниц (`golden_pages/markup/*.toml`) — реплики и договорные формулировки,
    написанные руками.

    Узел про ПОКРЫТИЕ, а не про чистоту: чистоту утверждает узел выше. Разница
    несущая — сканер молчит и о чистом файле, и о файле, до которого не
    дотянулся.
    """
    assert ".toml" in TEXT_SUFFIXES, TEXT_SUFFIXES

    canary = BANNED["canary"]
    (tmp_path / "manifest.toml").write_text(
        f'transcript = "Добрый день, вас беспокоит {canary}."\n', encoding="utf-8"
    )
    offenders = scan([tmp_path])
    assert len(offenders) == 1, f"сканер нашёл {len(offenders)} вместо одного: {offenders}"
    assert "manifest.toml" in offenders[0], offenders


def test_docstrings_and_comments_are_not_offenders(tmp_path: Path) -> None:
    """Обратная сторона канарейки: сканер не шумит там, где шуметь не должен.

    Тест, который краснеет на пояснении в докстроке, будет ослаблен в первый же
    неудобный день — вместе с ним ослабнет и настоящая проверка.
    """
    canary = BANNED["canary"]
    (tmp_path / "legit.py").write_text(
        f'"""Пояснение про {canary} — докстрока, рантайму невидима."""\n'
        f"# Комментарий про {canary} — тоже невидим.\n"
        "VALUE = 'без вокабуляра'\n",
        encoding="utf-8",
    )
    assert scan([tmp_path]) == []


def test_the_system_prompt_is_inside_a_scanned_tree() -> None:
    """Промпт модели — самая опасная поверхность, и она обязана быть под сканером.

    **Узел заведён планом 02-14, и он про РАСПОЛОЖЕНИЕ, а не про содержание.**
    Чистоту текста проверяет узел выше; здесь проверяется, что текст вообще
    попадает ему на глаза. Разница несущая: сканер молчит и о чистом файле, и о
    файле, до которого не дотянулся, — а промпт переехать может.

    Куда именно он может переехать, известно поимённо: модель зовёт ВОРКЕР
    (`D-16`), и держать промпт рядом с вызовом выглядит естественным решением.
    `worker/src` в списке сканируемых деревьев нет и по построению быть не
    может — это отдельный uv-проект, который бэкенд не импортирует. То есть
    переезд промпта в воркер вывел бы его из-под `PLAT-05` МОЛЧА, и оплаченный
    урок движка («Контекст из базы клуба:» в общем слое) повторился бы ровно
    там, где он дороже всего: в тексте, который уезжает в prefill каждому
    заказчику.
    """
    from corecrm.app.ask import markers, prompt

    for module in (prompt, markers):
        path = Path(module.__file__ or "")
        assert path.is_file(), module.__name__
        covered = [tree for tree in SCANNED_TREES if path.is_relative_to(tree)]
        assert covered, (
            f"{_display(path)} лежит вне сканируемых деревьев: "
            f"{[_display(tree) for tree in SCANNED_TREES]}"
        )


def test_the_prompt_text_is_actually_visible_to_the_scanner() -> None:
    """Вторая половина: сканер видит СТРОКИ промпта, а не только его файл.

    Скан ограничен НЕДОКСТРИНГОВЫМИ литералами — правило верное и осознанное, но
    у него есть край: текст, оформленный докстрокой модуля, стал бы для сканера
    невидимым, оставаясь при этом тем, что уезжает в модель. Промпт — ровно тот
    случай, когда это различие перестаёт быть теоретическим.
    """
    from corecrm.app.ask import prompt

    path = Path(prompt.__file__ or "")
    literals = [value for _lineno, value in _python_string_literals(path)]

    assert any("ЦИТАТЫ" in value for value in literals), (
        "текст системного промпта не виден сканеру как литерал — он оформлен "
        "докстрокой или собирается в рантайме, и PLAT-05 его больше не покрывает"
    )


def test_scanner_covers_all_five_declared_trees() -> None:
    """Состав деревьев — часть требования, а не деталь реализации.

    `frontend/src` и `backend/tests/fixtures` названы отдельно: PLAT-05 закрыт
    наполовину, если строки интерфейса или фикстуры остались вне скана.

    **Четвёртое дерево приехало планом 02-18** — ручной слой эталона (`D-26`) и
    тексты писем со встроенными инструкциями (`D-52`). Это написанный руками
    текст, который уезжает в prefill модели; утверждение «имени заказчика в нём
    нет», сделанное без показа файла сканеру, было бы зелёным по построению.
    Узел перечисляет состав поимённо ровно затем, чтобы дерево нельзя было
    убрать из списка молча.

    **Пятое дерево приехало планом 12-05** — образец слоя заказчика
    `customer-layer-template/` (решение A2): его копирует каждый заказчик.
    """
    declared = {_display(tree).replace("\\", "/") for tree in SCANNED_TREES}
    assert declared == {
        "backend/src/corecrm",
        "frontend/src",
        "backend/tests/fixtures",
        "backend/tests/eval",
        "customer-layer-template",
    }, declared
    for tree in SCANNED_TREES:
        assert tree.is_dir(), f"дерево объявлено, но не существует: {_display(tree)}"


def test_every_file_of_the_layer_template_is_read_by_the_scanner() -> None:
    """Полнота пятого дерева: каждый непустой файл образца сканер ЧИТАЕТ.

    Дерево в списке ещё не значит, что сканер видит его файлы: он читает по
    суффиксу, и до плана 12-05 `Dockerfile` образца прошёл бы мимо него молча
    (суффикса у него нет). Узел про ПОКРЫТИЕ, а не про чистоту — чистоту держит
    `test_no_customer_vocabulary_anywhere_in_the_skeleton`.

    Исключения названы: колесо скелета в `wheels/` (`*.whl`, бинарный артефакт
    сборки, в git не попадает) и его сумма (`*.whl.sha256`, план 12.1-04: строка
    `sha256sum`, приходит с колесом из поставки, в git не попадает), и пустые файлы
    (`.gitkeep`).
    """
    assert LAYER_TEMPLATE.is_dir(), f"образца слоя нет: {_display(LAYER_TEMPLATE)}"
    unread = [
        _display(path).replace("\\", "/")
        for path in sorted(LAYER_TEMPLATE.rglob("*"))
        if path.is_file()
        and not SKIPPED_DIRS & set(path.parts)
        and path.suffix not in {".whl", ".sha256"}
        and path.stat().st_size > 0
        and path.suffix != ".py"
        and not _read_as_text(path)
    ]
    assert unread == [], f"файлы образца слоя, которые сканер не читает: {unread}"


def test_the_scanner_reads_files_named_without_a_suffix(tmp_path: Path) -> None:
    """Канарейка на `TEXT_NAMES`: вокабуляр в `Dockerfile` и `.gitignore` находится."""
    canary = BANNED["canary"]
    (tmp_path / "Dockerfile").write_text(f'LABEL vendor="{canary}"\n', encoding="utf-8")
    (tmp_path / ".gitignore").write_text(f"{canary}/\n", encoding="utf-8")
    offenders = scan([tmp_path])
    assert len(offenders) == 2, f"сканер нашёл {len(offenders)} вместо двух: {offenders}"
    assert any("Dockerfile" in item for item in offenders), offenders
    assert any(".gitignore" in item for item in offenders), offenders
