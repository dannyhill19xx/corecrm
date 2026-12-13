"""Ни одного числа уверенности: ни в ответе API, ни в колонке базы.

``PROJECT.md`` § Anti-features запрещает скоринг числом; ``05-UI-SPEC`` P5-16
запрещает показывать уверенность «ни числом, ни цветом, ни длиной штриха —
никак». **На фронте сторож этого запрета есть с фазы 5** (правило 10
``design-lint.test.ts``), **а на бэкенде его не было** — и без него число уедет
в API раньше, чем в разметку: поле в ответе появляется на одну правку раньше
полосы, которая его рисует, и первую правку никто не заметит, потому что по
одному вхождению она безобидна.

Три узла, и предмет у каждого свой:

===============================  ======================================
узел                             что стережёт
===============================  ======================================
имена читаются у фронтенда       два списка запрещённых имён не разойдутся
ответы API                       число не выходит наружу
колонки базы                     число не хранится
===============================  ======================================

**Имена берутся у ФРОНТЕНДА, а не пишутся здесь вторым списком** (приём паритета
``05-09``/``05-10``). Список, набранный в двух домах, расходится молча: у
фронтенда появится седьмой признак, бэкенд его пропустит, и запрет станет
наполовину выключенным. Поэтому здесь читается объявление ``CONFIDENCE_SIGNALS``
и сверяется на РАВЕНСТВО: и потерянное, и лишнее имя красят одинаково.

**Лексические признаки отбираются по флагу** ``/i``, **и это структурное
свойство, а не совпадение.** Имя поля пишут и ``confidence``, и ``Confidence``,
и ``CONFIDENCE`` — признак имени обязан быть регистронезависимым. Признаки
РАЗМЕТКИ (``role="progressbar"``, ``<meter>``, ``aria-valuenow``, ширина
значением) регистр различают, потому что фиксирован сам синтаксис. Бэкенду
нужны первые: колонок и полей ответа разметка не касается.

**Гейт разбирает СТРУКТУРУ, а не ищет подстроку в тексте файла.** Колонки
берутся из DDL, имена полей — из схемы OpenAPI. Иначе гейт покраснел бы на
собственном объяснении — на этой самой докстроке, — а гейт, красный на своём
объяснении, живёт недолго: его сначала сужают, потом выключают.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.api.app import create_app

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Сторож того же запрета на фронте. Живёт у потребителя контракта — там же, где
#: ``openapi.json``, и по той же причине.
DESIGN_LINT: Final[Path] = REPO_ROOT / "frontend" / "src" / "test" / "design-lint.test.ts"

#: Имя объявления во фронтендовом стороже.
DECLARATION: Final = "CONFIDENCE_SIGNALS"

#: Каталог ревизий: колонки читаются из DDL, а не из каталога БД. Довод тот же,
#: что у пятого дома словаря ``blocker``: гейт обязан работать без кластера —
#: он стоит в быстрой полосе, а она уходит в режим «БД-контейнером».
VERSIONS: Final[Path] = BACKEND_ROOT / "migrations" / "versions"

#: Ревизия, с которой начинается фаза 6. Колонки фазы обязаны найтись
#: (канарейка): читатель, вернувший пустое множество, сделал бы узел зелёным
#: молча — пустое множество не пересекается ни с чем.
FIRST_REVISION_OF_THE_PHASE: Final = "0016"

#: Как чинить. Гейт, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX_PARITY: Final = (
    f"приведите два дома к одному набору имён: лексические признаки "
    f"{DECLARATION} в frontend/src/test/design-lint.test.ts (регексы с флагом i) "
    f"и то, что читает этот гейт. Список, живущий в двух местах, расходится молча"
)

FIX_SURFACE: Final = (
    "уверенность выражается конъюнкцией предикатов (app/agent/confidence.py), а "
    "не величиной: ход, закрытый неполной конъюнкцией, отличается КЛЮЧОМ "
    "закрытого словаря (not_confident), а не числом. Число, попавшее в ответ или "
    "в колонку, отменяет и anti-feature PROJECT.md, и правило P5-16"
)

#: Строки объявления, которые являются регексами.
_SIGNAL: Final = re.compile(r"^/(?P<body>.*)/(?P<flags>[a-z]*),?$")

#: Токен-кандидат в имя поля. Три символа минимум: ``\\b`` и ``\\w`` разбора не
#: переживают, а односимвольные альтернативы утилит Tailwind именами не бывают.
_TOKEN: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")

#: ``create table схема.имя ( … )``. Тело берётся до строки с одинокой
#: закрывающей скобкой: перечень колонок содержит скобки типов внутри себя.
_CREATE_TABLE: Final = re.compile(
    r"create\s+table\s+[a-z_]+\.[a-z_]+\s*\((?P<body>.*?)\n\s*\)", re.S | re.I
)

_ADD_COLUMN: Final = re.compile(
    r"alter\s+table\s+[a-z_]+\.[a-z_]+\s+add\s+column\s+(?P<name>[a-z_]+)", re.I
)

#: Имя колонки в теле ``create table``: слово, за которым идёт тип.
_COLUMN: Final = re.compile(r"^(?P<name>[a-z_]+)\s+[a-z]")

#: Слова, которыми начинается ограничение, а не колонка.
_CONSTRAINTS: Final = frozenset({"primary", "unique", "check", "constraint", "foreign", "exclude"})


def _forbidden_names() -> frozenset[str]:
    """Лексические признаки оценки — прочитанные у фронтендового сторожа.

    Возвращает ИМЕНА, а не регексы: бэкенду нужно сравнивать имена полей и
    колонок, и перенос JS-регекса в питон был бы переводом, то есть третьим
    объявлением того же правила.
    """
    source = DESIGN_LINT.read_text(encoding="utf-8")
    assert f"const {DECLARATION}" in source, (
        f"во фронтендовом стороже нет объявления {DECLARATION}: {FIX_PARITY}"
    )
    block = source.split(f"const {DECLARATION}", 1)[1]
    block = block[: block.index("\n]\n") + 2]

    names: set[str] = set()
    for line in (row.strip() for row in block.splitlines()):
        signal = _SIGNAL.match(line)
        if signal is None or "i" not in signal.group("flags"):
            continue
        # Экранированные последовательности (`\b`, `\w`) — синтаксис регекса, а
        # не слова: их место занимает пробел, иначе `b` и `w` попали бы в имена.
        plain = re.sub(r"\\.", " ", signal.group("body"))
        for token in _TOKEN.finditer(plain):
            # `data-` и `aria-` — префиксы атрибутов, а не имена полей.
            if plain[token.end() : token.end() + 1] == "-":
                continue
            names.add(token.group(0).lower())
    return frozenset(names)


def _columns_of_the_schema() -> list[tuple[str, str]]:
    """Пары «ревизия → имя колонки» из DDL всех ревизий.

    Разбирается ``upgrade``: ``downgrade`` говорит о ПРЕЖНЕМ наборе, и колонка,
    которую ревизия убирает, действующей не является (то же правило и тот же
    довод, что у читателя словаря ``blocker``).
    """
    found: list[tuple[str, str]] = []
    for path in sorted(VERSIONS.glob("*.py")):
        head = path.read_text(encoding="utf-8").split("\ndef downgrade(", 1)[0]
        for table in _CREATE_TABLE.finditer(head):
            for row in (line.strip() for line in table.group("body").splitlines()):
                column = _COLUMN.match(row)
                if column is not None and column.group("name") not in _CONSTRAINTS:
                    found.append((path.name, column.group("name")))
        for added in _ADD_COLUMN.finditer(head):
            found.append((path.name, added.group("name")))
    return found


def _names_of_the_document(document: Any, *, path: str = "") -> list[tuple[str, str]]:
    """Пары «адрес → имя поля» из схем и параметров документа OpenAPI.

    Обходятся ИМЕНА, а не значения и не описания: слово «уверенность» в тексте
    поля — это объяснение запрета, и гейт, красный на объяснении, выключают.
    """
    found: list[tuple[str, str]] = []
    if isinstance(document, dict):
        for key, value in document.items():
            if key == "properties" and isinstance(value, dict):
                found.extend((f"{path}.{name}", str(name)) for name in value)
            if key == "name" and isinstance(value, str) and path.endswith("parameters"):
                found.append((path, value))
            found.extend(_names_of_the_document(value, path=f"{path}.{key}"))
    elif isinstance(document, list):
        for index, item in enumerate(document):
            found.extend(_names_of_the_document(item, path=f"{path}.{index}"))
    return found


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    """Документ приложения, а не закоммиченная копия: предмет — САМ API."""
    return dict(create_app().openapi())


def test_the_gate_reads_the_same_names_as_the_frontend_guard() -> None:
    """Восемь имён — и они прочитаны у фронтенда, а не написаны здесь.

    Равенство, а не включение: имя, потерянное на фронте, оставляет разметку без
    сторожа; имя, появившееся там и не приехавшее сюда, оставляет без сторожа
    API. Оба случая — половина выключенного запрета.

    **Седьмое и восьмое имя — ``forecast`` и ``weighted``** (фаза 10, ``10-01``,
    P10-28): прогноз и взвешенная сумма суть ровно то, чем запрет критерия 1
    («без прогнозов, вероятностей и баллов») обходится на практике. И обходился
    бы молча: ИЗМЕРЕНО, что ни одно из прежних ШЕСТИ имён не встречается
    подстрокой ни в ``weighted_amount``, ни в ``forecast_total`` — поле с таким
    именем в схеме ответа оставляло этот гейт ЗЕЛЁНЫМ.

    **Обе половины списка приехали ОДНИМ коммитом, и иначе нельзя.** Признак
    живёт во фронтендовом стороже, литерал равенства — здесь; правка одного дома
    без второго красит ЭТОТ узел в любом порядке: добавили признак первым —
    прочитается восемь имён против литерала из шести; поправили литерал первым —
    шесть против восьми.
    """
    names = _forbidden_names()

    assert names, f"из объявления {DECLARATION} не прочитано ни одного имени: {FIX_PARITY}"
    assert names == frozenset(
        {
            "confidence",
            "certainty",
            "score",
            "similarity",
            "relevance",
            "probability",
            "forecast",
            "weighted",
        }
    ), FIX_PARITY


def test_the_gate_is_not_blind_to_a_confidence_field() -> None:
    """Канарейка обоих читателей: они находят непустое и ловят подложенное.

    Гейт, направленный в пустой документ или в пустой каталог, зелен по той же
    причине, по которой зелен выключенный гейт. Поэтому оба читателя обязаны
    что-то ВЕРНУТЬ, а проба — покраснеть на подложенном имени.
    """
    names = _forbidden_names()
    columns = _columns_of_the_schema()

    assert len(columns) > 100, f"из DDL прочитано {len(columns)} колонок — читатель ослеп"
    phase = {name for revision, name in columns if revision[:4] >= FIRST_REVISION_OF_THE_PHASE}
    assert {"run_id", "policy_revision", "default_mode", "rules"} <= phase, (
        f"колонки фазы 6 не прочитаны: {sorted(phase)}"
    )

    probe = _names_of_the_document(
        {"components": {"schemas": {"Run": {"properties": {"confidence": {"type": "number"}}}}}}
    )
    assert any(any(bad in name for bad in names) for _, name in probe), (
        "читатель схемы не видит поля `confidence` — узел ниже зелен ни о чём"
    )


def test_no_answer_of_the_api_carries_a_confidence_number(document: dict[str, Any]) -> None:
    """Ни одно поле схемы и ни один параметр не назван оценкой."""
    names = _forbidden_names()
    offenders = [
        (where, name)
        for where, name in _names_of_the_document(document)
        if any(bad in name.lower() for bad in names)
    ]

    assert offenders == [], f"{offenders}: {FIX_SURFACE}"


def test_no_column_of_the_schema_carries_a_confidence_number() -> None:
    """Ни одна колонка ни одной ревизии не хранит оценку.

    Читаются ВСЕ ревизии, а не только цепочка фазы 6, и это шире буквы плана
    намеренно: «уверенность не хранится числом» — свойство ПРОДУКТА, а не
    эпизод одной фазы, и гейт, ограниченный номерами ревизий, промолчал бы о
    колонке, приехавшей фазой 7. Сегодня прочитано 230 объявлений колонок в 20
    ревизиях и ни одного нарушения, то есть сужение ничего бы не сэкономило.
    """
    names = _forbidden_names()
    offenders = [
        (revision, column)
        for revision, column in _columns_of_the_schema()
        if any(bad in column for bad in names)
    ]

    assert offenders == [], f"{offenders}: {FIX_SURFACE}"
