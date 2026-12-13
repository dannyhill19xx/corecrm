"""P8-27: подпись извлечённого поля живёт НА СЕРВЕРЕ, и во фронтенде её нет ни одной.

Предмет гейта — ``PLAT-05``, а не аккуратность. «Сумма», «Срок», «Стороны»
названы критерием фазы, но слой заказчика добавит свои поля, и литеральный
список подписей в скелете сделал бы скелет знающим ВОКАБУЛЯР ЗАКАЗЧИКА. Дефект
этот невидим по построению: экран, у которого подпись зашита, выглядит
исправным ровно до отгрузки другому заказчику — и там показывает чужие слова.

Прецедент готов и работает: ``FieldValue`` рисует кастомное поле от метаданных
рантайма ровно поэтому.

## Почему сканируются ОБА дерева, а не только фронтенд

План называл предметом ``frontend/src/features/documents/``. Объём расширен, и
расширен по причине, а не на всякий случай: второй дом подписи в БЭКЕНДЕ ничем
не лучше второго дома во фронтенде — запрос полки, собравший подпись своим
литералом, разойдётся с реестром так же молча. Поэтому предмет —
«подпись встречается РОВНО в одном файле продукта», и файл этот
``app/documents/fields.py``.

## Комментарии вырезаются, и это НЕ послабление

Урок ``08-07`` дословно: запрещённое слово законно стоит в ДОВОДЕ, почему его
нет. Гейт, красный на собственном пояснении, сначала сужают, потом выключают.
Обе половины приёма проверены канарейками: подсаженный ЛИТЕРАЛ находится,
подсаженный КОММЕНТАРИЙ с тем же текстом — нет.

## Вторая половина: подпись ОБЯЗАНА приезжать контрактом

Без неё гейт зелен и у продукта, где подписи нет НИГДЕ ВОВСЕ: «литерала во
фронтенде нет» и «подпись доезжает до браузера» — разные утверждения, и второе
из первого не следует. Поэтому :func:`test_the_label_is_a_field_of_the_contract`
спрашивает ``openapi.json`` и сгенерированные типы: поле ``label`` схемы
``DocumentFieldRow`` — единственная дверь, которой подпись попадает на экран.

## Чего этот гейт не доказывает

Что ЗНАЧЕНИЕ подписи верно: сверять его не с чем — реестр и есть источник. И
что компонент рисует именно её: это предмет ``DocumentFieldsBlock.test.tsx``,
и мокает он там ДРУГИЕ подписи, а не реестровые, — фикстура, повторяющая
продуктовое значение, измеряет ноль (урок ``08-07``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.documents import fields as registry

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

#: Единственный дом подписи. Исключается из скана поимённо — он и есть предмет.
HOME: Final[Path] = REPO_ROOT / "backend" / "src" / "corecrm" / "app" / "documents" / "fields.py"

#: Два дерева продукта. Фронтенд — потому что литерал там и есть дефект
#: ``PLAT-05``; бэкенд — потому что второй дом подписи в запросе полки ничем не
#: лучше.
SCANNED_TREES: Final[tuple[Path, ...]] = (
    REPO_ROOT / "frontend" / "src",
    REPO_ROOT / "backend" / "src" / "corecrm",
)

#: Расширения, которые читаются. ``.json`` включён намеренно: ``openapi.json``
#: — сгенерированный файл, и подпись, попавшая в ``description`` модели ответа,
#: уехала бы в него вместе с продуктом.
SUFFIXES: Final[frozenset[str]] = frozenset({".ts", ".tsx", ".py", ".json"})

SKIPPED_DIRS: Final[frozenset[str]] = frozenset(
    {"__pycache__", "node_modules", ".venv", "dist", ".vite", "build"}
)

#: Как чинить. Гейт, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final[str] = (
    "подписи полей приезжают С СЕРВЕРА (P8-27): единственный их дом — "
    "backend/src/corecrm/app/documents/fields.py, а интерфейс берёт подпись из "
    "поля label ответа. Литеральный список в скелете делает скелет знающим "
    "вокабуляр заказчика, и PLAT-05 краснеет на нём падающим узлом"
)

needs_frontend = pytest.mark.skipif(
    not (REPO_ROOT / "frontend" / "src").exists(),
    reason="frontend/src отсутствует — прогон вне репозитория, сверять нечего",
)


def strip_comments(text: str, suffix: str) -> str:
    """Убрать комментарии, сохранив длину строк. Форма — ``test_agent_action_labels``.

    Питон и TypeScript комментируются по-разному, поэтому вырезается и то и
    другое: ``#`` до конца строки, ``//`` до конца строки (кроме ``://``, чтобы
    не съесть адрес) и блок ``/* … */``. Докстроки Python при этом остаются —
    и это правильно: докстрока видна ``help()`` и уезжает в OpenAPI, то есть
    является таким же текстом продукта, как литерал.
    """
    if suffix == ".py":
        return re.sub(r"#[^\n]*", lambda m: " " * len(m.group()), text)
    without_blocks = re.sub(
        r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S
    )
    return re.sub(
        r"(^|[^:])//[^\n]*",
        lambda m: m.group(1) + " " * (len(m.group()) - len(m.group(1))),
        without_blocks,
    )


def scanned_files() -> Iterator[Path]:
    """Файлы продукта под гейтом, кроме единственного дома подписи."""
    for tree in SCANNED_TREES:
        if not tree.exists():
            continue
        for path in sorted(tree.rglob("*")):
            if not path.is_file() or path.suffix not in SUFFIXES:
                continue
            if any(part in SKIPPED_DIRS for part in path.parts):
                continue
            if path == HOME:
                continue
            yield path


def _display(path: Path) -> str:
    """Путь от корня репозитория — или как есть у канареечного дерева.

    Канарейки подсаживают файл во временный каталог вне репозитория, и
    ``relative_to`` на нём падает. Падение прибора вместо его РЕЗУЛЬТАТА —
    ровно тот исход, ради предотвращения которого канарейка и написана.
    """
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def offenders(label: str) -> list[str]:
    """Где подпись встречается ЛИТЕРАЛОМ. Пусто — единственный дом соблюдён."""
    found: list[str] = []
    for path in scanned_files():
        text = strip_comments(path.read_text(encoding="utf-8"), path.suffix)
        for number, line in enumerate(text.splitlines(), start=1):
            if label in line:
                found.append(f"{_display(path)}:{number}")
    return found


# ---------------------------------------------------------------------------
# Единственный дом подписи
# ---------------------------------------------------------------------------


def test_the_gate_watches_something() -> None:
    """Пустой реестр или пустой скан сделали бы все узлы ниже вечно зелёными."""
    assert registry.DEFINITIONS, "реестр определений пуст — сверять нечего"
    assert HOME.exists(), f"дом подписи {HOME} не существует"
    scanned = list(scanned_files())
    assert len(scanned) > 100, f"скан нашёл {len(scanned)} файлов — матчер промахнулся"
    # Дерево фазы названо ПОИМЁННО: непустоты скана недостаточно, он непуст
    # всегда (урок P6-09). Промахнись матчер мимо дерева документов — и гейт
    # остался бы зелёным именно там, где его и завели.
    names = {path.relative_to(REPO_ROOT).as_posix() for path in scanned}
    assert "frontend/src/lib/copy.ts" in names
    assert any(name.startswith("frontend/src/features/documents/") for name in names), (
        "дерева features/documents/ нет в скане — гейт смотрит мимо своего предмета"
    )


@needs_frontend
@pytest.mark.parametrize("definition", registry.DEFINITIONS, ids=lambda item: item.key)
def test_no_label_of_a_document_field_is_written_out_anywhere_but_its_home(
    definition: registry.FieldDefinition,
) -> None:
    """Подпись встречается РОВНО в одном файле продукта — в реестре определений."""
    found = offenders(definition.label)
    assert not found, f"подпись «{definition.label}» стоит литералом вне реестра: {found}. {FIX}"


# ---------------------------------------------------------------------------
# Канарейки: гейт видит литерал и НЕ видит довод
# ---------------------------------------------------------------------------


def test_the_gate_finds_a_planted_literal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Подсаженная во временное дерево подпись НАХОДИТСЯ.

    Без этой канарейки правило, чей матчер промахнулся мимо расширения или мимо
    дерева, зелено ВСЕГДА — и неотличимо от соблюдённого запрета.
    """
    planted = tmp_path / "src" / "features" / "documents" / "Planted.tsx"
    planted.parent.mkdir(parents=True)
    label = registry.DEFINITIONS[0].label
    planted.write_text(f"export const TITLE = '{label}'\n", encoding="utf-8")
    monkeypatch.setattr(
        "tests.boundary.test_document_field_labels.SCANNED_TREES", (tmp_path / "src",)
    )
    assert offenders(label), "подсаженный литерал не найден — матчер слеп"


def test_the_gate_does_not_redden_on_the_explanation_of_its_own_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Тот же текст В КОММЕНТАРИИ не находится — и это половина приёма, а не поблажка.

    Урок ``08-07``: запрещённое слово законно стоит в доводе, почему его нет.
    Гейт, красный на собственном пояснении, сначала сужают, потом выключают.
    """
    label = registry.DEFINITIONS[0].label
    root = tmp_path / "src"
    (root / "features").mkdir(parents=True)
    (root / "features" / "Explained.tsx").write_text(
        f"// подписи вроде «{label}» сюда не кладутся: они приезжают с сервера\n"
        f"/* и «{label}» тоже */\nexport const NOTHING = 1\n",
        encoding="utf-8",
    )
    (root / "explained.py").write_text(
        f"# подпись «{label}» живёт в реестре определений\nNOTHING = 1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.boundary.test_document_field_labels.SCANNED_TREES", (root,))
    assert offenders(label) == []


def test_the_python_scan_still_reads_docstrings() -> None:
    """Докстрока — текст ПРОДУКТА: она видна ``help()`` и уезжает в OpenAPI.

    Вырезание комментариев не должно превращаться в вырезание всего текста:
    подпись, спрятанная в описании поля модели ответа, доехала бы до
    ``openapi.json`` и до браузера.
    """
    source = '"""Подпись: Сумма договора."""\nX = 1  # Сумма договора\n'
    stripped = strip_comments(source, ".py")
    assert "Сумма договора" in stripped.splitlines()[0]
    assert "Сумма договора" not in stripped.splitlines()[1]


# ---------------------------------------------------------------------------
# Вторая половина: подпись приезжает КОНТРАКТОМ
# ---------------------------------------------------------------------------

#: Схема строки полки и закоммиченные файлы контракта. Адрес взят у
#: ``test_api_contract_chain.py`` дословно, чтобы два гейта не разошлись путями.
_FRONTEND: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib"
COMMITTED_SCHEMA: Final[Path] = _FRONTEND / "openapi.json"
COMMITTED_TYPES: Final[Path] = _FRONTEND / "api-types.d.ts"
ROW_SCHEMA: Final = "DocumentFieldRow"


@needs_frontend
def test_the_label_is_a_field_of_the_contract() -> None:
    """Подпись едет полем ответа — иначе запрет выше запрещает ПУСТОТУ.

    «Литерала во фронтенде нет» и «подпись доезжает до браузера» — разные
    утверждения, и второе из первого не следует. Гейт без этого узла зелен у
    продукта, где подписей нет нигде вовсе, то есть у блока, который показывает
    значения без имён.

    Спрашиваются ОБА закоммиченных файла: ``openapi.json`` и
    ``api-types.d.ts`` — оба МОЛЧАТ при забытой перегенерации (звенья 5 и 6
    цепочки критерия 2).
    """
    schema = json.loads(COMMITTED_SCHEMA.read_text(encoding="utf-8"))
    row = schema["components"]["schemas"].get(ROW_SCHEMA)
    assert row is not None, (
        f"схемы «{ROW_SCHEMA}» нет в openapi.json — строка полки до браузера не доезжает"
    )
    assert "label" in row["properties"], (
        f"у схемы «{ROW_SCHEMA}» нет поля label: подписи приходить неоткуда, и запрет "
        f"на литерал во фронтенде запрещает пустоту. {FIX}"
    )
    assert "label" in row.get("required", []), (
        "label объявлен необязательным: строка без подписи нарисовала бы значение "
        "без имени, и блок сказал бы «2 400 000 ₽» без единого слова о том, что это"
    )
    types = COMMITTED_TYPES.read_text(encoding="utf-8")
    assert f"        {ROW_SCHEMA}: {{" in types, (
        f"схемы «{ROW_SCHEMA}» нет в api-types.d.ts — типы отстали от контракта"
    )


@needs_frontend
def test_the_frontend_reads_the_label_from_the_answer() -> None:
    """Дерево документов ОБРАЩАЕТСЯ к полю ``label`` — а не игнорирует его.

    Узел-предпосылка к запрету выше и его вторая половина: поле контракта, к
    которому никто не обращается, — это подпись, приехавшая в никуда. Ищется
    обращение в ДЕРЕВЕ фазы, а не в конкретном файле: компонент переедет, поле
    останется.
    """
    tree = REPO_ROOT / "frontend" / "src" / "features" / "documents"
    if not tree.exists():
        pytest.skip(f"{tree} ещё не создан — поверхности Экрана 30 нет")
    sources = [
        strip_comments(path.read_text(encoding="utf-8"), path.suffix)
        for path in sorted(tree.rglob("*"))
        if path.is_file() and path.suffix in SUFFIXES and not path.name.endswith(".test.tsx")
    ]
    assert any(".label" in text or "label}" in text for text in sources), (
        "ни один файл features/documents/ не читает подпись из ответа: значит блок "
        f"рисует значения без имён либо взял имена откуда-то ещё. {FIX}"
    )
