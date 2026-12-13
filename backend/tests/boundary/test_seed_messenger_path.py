"""Сессии в сиде кладёт ПРОДУКТОВАЯ цепочка, а не вставка мимо неё.

Вставка мимо цепочки удобнее ровно до первого расхождения, после которого она
маскирует дефект: параллельный путь не проверяет ни смещения спанов
(``ord_base``/``char_base`` второй реплики), ни идемпотентность по
``external_key``, ни форму строки ленты, ни правило продолжения сессии — то есть
контур выглядел бы рабочим при сломанной цепочке. Симптом, по которому такую
регрессию опознают через полгода, известен заранее: **«ASK не знает того, что
человек видит в карточке»**, и ни одна его половина не сопровождается ошибкой.

**Гейт стоит в БЫСТРОЙ полосе, а не рядом со сквозными узлами сида.** Довод
измеренный, а не вкусовой: уборка сида и продуктовый порядок вставки уже
расходились молча (``D9`` фазы 7), и обнаружилось это в постороннем узле
медленного прогона. Правило «положено цепочкой» ломается правкой одной строки
SQL, и краснеть оно обязано за секунды.

ЧТО ИМЕННО ЗАПРЕЩЕНО, И ЧТО НАМЕРЕННО РАЗРЕШЕНО
------------------------------------------------

Запрещено:

* ``insert into app.messenger_message`` где-либо в ``corecrm/seed/`` — провенанс
  реплики пишет ровно один дом, и это цепочка приёма;
* любой ``insert into`` ВНУТРИ прохода сессий (:func:`write_messenger_sessions`),
  включая его вложенные функции и константы, которыми он пользуется.

Разрешено и проверяется отдельной половиной:

* ``insert into public.content_span`` в ``loader.py`` — он кладёт фрагменты
  ПОЧТЫ, документов и заметок (проход активной версии, план ``02-13``), и запрет
  «нет вставок в content_span» отменил бы корпус ASK целиком. Признак поэтому
  сужен до ПРОХОДА СЕССИЙ, а не до имени таблицы: над-широкое правило удаляют,
  вместо того чтобы соблюдать.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

import pytest

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SEED_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm" / "seed"
LOADER: Final[Path] = SEED_ROOT / "loader.py"

#: Провенанс реплики. Имя таблицы, а не «что-нибудь про мессенджер»: признак
#: обязан совпадать ровно с запрещённым и не совпадать с разрешённым.
FORBIDDEN_INSERT: Final = re.compile(r"insert\s+into\s+app\.messenger_message", re.IGNORECASE)

#: Любая вставка. Ищется ТОЛЬКО внутри прохода сессий.
ANY_INSERT: Final = re.compile(r"insert\s+into", re.IGNORECASE)

#: Имя прохода. Переименование функции обязано краснеть здесь, а не молча
#: выключать гейт: узел, не нашедший свой дом, — это узел, который ничего не
#: проверяет (случай №4 каталога фазы 6).
PASS_NAME: Final = "write_messenger_sessions"

#: Что проход обязан звать. Продуктовая цепочка — одна функция, и её имя здесь
#: литерой: гейт «не вставляет» без этой половины зелен и у прохода, который не
#: делает ВООБЩЕ ничего.
CHAIN_CALL: Final = "record_message"


def _sources() -> list[Path]:
    return sorted(path for path in SEED_ROOT.rglob("*.py") if "__pycache__" not in path.parts)


def _strings_of(node: ast.AST) -> list[str]:
    """Все строковые литералы поддерева — включая вложенные функции."""
    return [
        item.value
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    ]


def _pass_node(source: str) -> ast.FunctionDef:
    tree = ast.parse(source)
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == PASS_NAME
    ]
    assert len(found) == 1, (
        f"в {LOADER.name} ровно один проход сессий ожидался, найдено {len(found)}: "
        f"гейт читает дом по имени, и переименование обязано краснеть здесь"
    )
    return found[0]


def _names_of(node: ast.AST) -> set[str]:
    return {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}


def _literals_matching(path: Path, pattern: re.Pattern[str]) -> list[str]:
    """Строковые литералы файла, попавшие под признак — РАЗБОРОМ, а не поиском по тексту.

    **Разбор здесь несущий, а не аккуратность.** Запрет объяснён комментариями в
    самом ``loader.py``, и объяснён он теми же словами, которые запрещает:
    «провенанс пишет цепочка, а не ``insert into app.messenger_message``».
    Поиск по тексту покраснел бы на ПОЯСНЕНИИ — это измерено на первом же
    прогоне гейта, — и лечится такая краснота вычёркиванием пояснения, то есть
    ровно наоборот. Литерал видит рантайм; комментарий не видит никто, кроме
    читателя.
    """
    tree = ast.parse(path.read_text("utf-8"))
    return [text for text in _strings_of(tree) if pattern.search(text)]


# ---------------------------------------------------------------------------
# Запрещённое
# ---------------------------------------------------------------------------


def test_no_file_of_the_seed_inserts_a_messenger_provenance_row() -> None:
    """Провенанс реплики в ``seed/`` не вставляет никто.

    Скан по ВСЕМУ дереву пакета, а не по одному загрузчику: вставка, переехавшая
    в ``mailseed.py`` или в ``generator.py``, была бы тем же дефектом в другом
    файле.
    """
    offenders = [
        path.relative_to(BACKEND_ROOT).as_posix()
        for path in _sources()
        if _literals_matching(path, FORBIDDEN_INSERT)
    ]
    assert offenders == [], (
        f"вставка провенанса реплики мимо цепочки: {offenders}. Провенанс пишет ровно "
        f"один дом — `app.messenger.ingest.record_message`; параллельный путь не "
        f"проверяет ни смещений спанов, ни идемпотентности, ни формы ленты"
    )


def test_the_session_pass_contains_no_insert_at_all() -> None:
    """Внутри прохода сессий нет ни одной вставки — ни в провенанс, ни во фрагменты.

    Признак сужен до ПРОХОДА, а не до имени таблицы: ``insert into
    public.content_span`` в том же файле законен и несёт корпус почты, и запрет
    по имени таблицы отменил бы его.
    """
    node = _pass_node(LOADER.read_text("utf-8"))
    offenders = [text for text in _strings_of(node) if ANY_INSERT.search(text)]
    assert offenders == [], (
        f"проход сессий вставляет строки сам: {offenders}. Он имеет право только звать "
        f"цепочку и приводить метки времени к моменту события"
    )


def test_the_constants_the_pass_uses_insert_nothing_either() -> None:
    """Константы, которыми пользуется проход, тоже не вставляют.

    Без этой половины предыдущий узел обходится переносом текста вставки в
    модульную константу: тело функции остаётся чистым, а вставка происходит.
    """
    source = LOADER.read_text("utf-8")
    tree = ast.parse(source)
    used = _names_of(_pass_node(source))
    assigned = {
        target.id: node
        for node in tree.body
        if isinstance(node, ast.AnnAssign | ast.Assign)
        for target in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)
        if isinstance(target, ast.Name)
    }
    reachable = {name: assigned[name] for name in used if name in assigned}
    assert reachable, "проход не пользуется ни одной модульной константой — прибор смотрит не туда"
    offenders = [
        (name, text)
        for name, node in reachable.items()
        for text in _strings_of(node)
        if ANY_INSERT.search(text)
    ]
    assert offenders == [], f"константа прохода несёт вставку: {offenders}"


# ---------------------------------------------------------------------------
# Разрешённое — вторая половина, без которой правило над-широко
# ---------------------------------------------------------------------------


def test_the_pass_calls_the_product_chain_by_name() -> None:
    """Проход ЗОВЁТ цепочку. Гейт «не вставляет» без этого зелен и у пустого прохода."""
    node = _pass_node(LOADER.read_text("utf-8"))
    assert CHAIN_CALL in _names_of(node), (
        f"проход сессий не зовёт {CHAIN_CALL}: «положено цепочкой» стало бы утверждением "
        f"о коде, которого нет"
    )


def test_the_loader_still_inserts_the_spans_of_the_mail_corpus() -> None:
    """Вставка во ``content_span`` в загрузчике ОСТАЛАСЬ и остаться обязана.

    Запрет по имени таблицы отменил бы корпус активной версии целиком (план
    ``02-13``), и «модель не нашла» стало бы неотличимо от «нечего было искать».
    Узел держит границу правила с внешней стороны.
    """
    assert _literals_matching(
        LOADER, re.compile(r"insert\s+into\s+public\.content_span", re.IGNORECASE)
    ), "загрузчик перестал вставлять фрагменты активной версии — корпус ASK пуст"


# ---------------------------------------------------------------------------
# Канарейки: прибор обязан НАХОДИТЬ подсаженное
# ---------------------------------------------------------------------------


def test_the_scanner_catches_a_planted_provenance_insert(tmp_path: Path) -> None:
    """Подсаженная вставка провенанса находится. Без канарейки «чисто» = «не смотрит»."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        'SQL = "insert into app.messenger_message (id) values (%s)"\n', encoding="utf-8"
    )
    assert _literals_matching(planted, FORBIDDEN_INSERT), (
        "прибор не нашёл подсаженную вставку провенанса — «чисто» означало бы «не смотрит»"
    )


def test_the_scanner_does_not_catch_the_same_words_in_a_comment(tmp_path: Path) -> None:
    """Те же слова В КОММЕНТАРИИ — не находка, и это вторая половина канарейки.

    Признак-подстрока по исходнику не различает код и пояснение, а пояснение
    здесь законно и обильно: ровно этот запрет объяснён комментариями в
    ``loader.py``. Поэтому строки-литералы берутся РАЗБОРОМ, а не поиском по
    тексту, и узел утверждает именно это различие.
    """
    planted = tmp_path / "commented.py"
    planted.write_text(
        "# нельзя писать insert into app.messenger_message — пишет цепочка\nVALUE = 1\n",
        encoding="utf-8",
    )
    assert _literals_matching(planted, FORBIDDEN_INSERT) == [], (
        "разбор нашёл вставку в комментарии — гейт краснел бы на пояснении, и лечилось "
        "бы это вычёркиванием пояснения"
    )


def test_the_pass_prober_refuses_a_tree_without_the_pass(tmp_path: Path) -> None:
    """Прибор, не нашедший свой дом, ОТКАЗЫВАЕТ, а не зеленеет.

    Случай №4 каталога фазы 6 в чистом виде: переименовали проход — гейт молча
    перестал что-либо проверять.
    """
    with pytest.raises(AssertionError):
        _pass_node("def something_else() -> None:\n    return None\n")
