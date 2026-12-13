"""WR-B02: ключ реализации ``identity.canonicalize`` проверяется в одном доме скелета.

Реализация точки — код слоя заказчика. Скелет передавал её результат прямо в
``i.match_key = %s`` и в хранимый ключ: пустая строка образца для номера без цифр
(``"нет"``, ``"anonymous"``) совпадала со ВСЕМИ такими значениями — скрытый номер
привязывал звонок к клиенту с мусорным телефоном (over-merge дороже under-merge), а две
мусорные идентичности давали ложное «столкновение» у ``tenant.set_layer``.

Правило одно на все реализации, включая образец и ``exact``: результат — непустая строка,
иначе «ключа нет». Поиск без ключа базу не спрашивает (совпадения нет — разбор), писатель
кладёт значение как записано. Дом — :func:`corecrm.app.identity_keys.key_of`; узел-перепись
ниже держит, что ни один модуль продукта не зовёт реализацию мимо него.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app import identity_keys
from corecrm.app.commands.tenant_set_layer import recompute_keys
from corecrm.app.identity_keys import exact, key_of, stored_key
from tests.fixtures.sample_layer.canonicalize import phone_ru

SRC: Final = Path(__file__).resolve().parents[2] / "src" / "corecrm"

#: Дом вызова реализации — единственный модуль, где её зовут напрямую.
HOME: Final = "app/identity_keys.py"

#: Входы, чей результат — реализация точки (имя, связанное с их ``await``, — реализация).
ENTRIES: Final = frozenset({"canonicalizer_for", "canonicalizer_for_write"})


class _LogSpy:
    """Строки журнала модуля ключей — подменой логгера модуля (``cache_logger_on_first_use``)."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []

    def _record(self, event: str, **fields: Any) -> None:
        self.lines.append({"event": event, **fields})

    debug = info = warning = error = exception = _record


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _LogSpy:
    found = _LogSpy()
    monkeypatch.setattr(identity_keys, "log", found)
    return found


@pytest.mark.parametrize("result", ["", "   ", "\t\n"], ids=["empty", "spaces", "control"])
def test_a_blank_key_is_no_key(result: str, spy: _LogSpy) -> None:
    """Пустой ключ и ключ из пробелов — «ключа нет», и это названо строкой журнала."""
    assert key_of(lambda kind, value: result, "phone", "нет") is None
    assert [line["event"] for line in spy.lines] == [identity_keys.CANONICALIZE_REFUSED]
    assert spy.lines[0]["kind"] == "phone"


@pytest.mark.parametrize(
    "result", [None, 79991234567, b"79991234567"], ids=["none", "int", "bytes"]
)
def test_a_key_that_is_not_text_is_no_key(result: object, spy: _LogSpy) -> None:
    """Реализация, вернувшая не строку, ключа не даёт — и не роняет поиск ``TypeError`` драйвера."""
    assert key_of(lambda kind, value: result, "phone", "+7 999") is None  # type: ignore[arg-type,return-value]
    assert len(spy.lines) == 1 and spy.lines[0]["reason"] == type(result).__name__, spy.lines


def test_a_canonicalizer_that_raises_is_no_key_and_does_not_fail_the_caller(spy: _LogSpy) -> None:
    """Упавшая реализация — «ключа нет» и строка журнала, а не сырое исключение у канала."""

    def broken(kind: str, value: str) -> str:
        raise ValueError("слой упал")

    assert key_of(broken, "email", "a@example.test") is None
    assert len(spy.lines) == 1 and spy.lines[0]["reason"] == "ValueError", spy.lines
    assert "a@example.test" not in repr(spy.lines), "значение идентичности попало в журнал"


def test_a_key_is_passed_through_and_the_writer_falls_back_to_the_value() -> None:
    assert key_of(phone_ru, "phone", "8 999 123 45 67") == "79991234567"
    assert stored_key(phone_ru, "phone", "8 999 123 45 67") == "79991234567"
    assert stored_key(phone_ru, "phone", "нет") == "нет"
    assert key_of(exact, "phone", "нет") == "нет"


def test_the_sample_has_no_key_for_a_phone_without_digits() -> None:
    """Образец для номера без цифр отдаёт пустую строку — и это «ключа нет», а не ключ ``""``."""
    for hidden in ("anonymous", "Unavailable", "Restricted", "нет"):
        assert phone_ru("phone", hidden) == ""
        assert key_of(phone_ru, "phone", hidden) is None


def test_two_identities_without_a_key_are_not_a_collision() -> None:
    """Две мусорные идентичности под образцом — не «склейка»: их ключи остаются значениями."""
    rows = [
        ("a", "phone", "нет", "нет"),
        ("b", "phone", "не указан", "не указан"),
        ("c", "phone", "8 999 123 45 67", "8 999 123 45 67"),
    ]
    result = recompute_keys(rows, phone_ru)
    assert (result[0], result[1]) == ([("c", "79991234567")], 0), result


def test_rows_without_a_key_are_counted_separately() -> None:
    rows = [("a", "phone", "нет", "нет"), ("b", "phone", "+7 999 1", "+7 999 1")]
    result = recompute_keys(rows, phone_ru)
    assert result.unkeyed == 1 and result.collisions == 0, result


def _canonicalizer_names(tree: ast.Module) -> set[str]:
    """Имена, под которыми модуль держит реализацию точки."""
    names = {"exact"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            if (
                isinstance(value, ast.Await)
                and isinstance(value.value, ast.Call)
                and isinstance(value.value.func, ast.Name)
                and value.value.func.id in ENTRIES
            ):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names |= {target.id for target in targets if isinstance(target, ast.Name)}
        if isinstance(node, ast.arg) and node.annotation is not None:
            annotation = ast.unparse(node.annotation)
            if annotation.endswith("IdentityCanonicalizer"):
                names.add(node.arg)
    return names


def direct_calls(root: Path) -> list[str]:
    """Вызовы реализации точки мимо :func:`key_of` — ``файл:строка`` вне дома."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts or path.relative_to(root).as_posix() == HOME:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names = _canonicalizer_names(tree)
        found += [
            f"{path.relative_to(root).as_posix()}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in names
        ]
    return found


def test_no_product_module_calls_a_canonicalizer_outside_its_home() -> None:
    """Перепись: результат реализации проверяет ОДИН дом — ни одного вызова мимо него."""
    assert direct_calls(SRC) == [], (
        "реализация identity.canonicalize зовётся мимо corecrm.app.identity_keys.key_of / "
        "stored_key — её пустой ключ совпал бы со всеми такими значениями"
    )


def test_the_census_catches_a_direct_call(tmp_path: Path) -> None:
    """Канарейка переписи: прямой вызов по имени из ``canonicalizer_for`` и по аннотации."""
    (tmp_path / "planted.py").write_text(
        "async def a(uow):\n"
        "    canonicalize = await canonicalizer_for(uow)\n"
        "    return canonicalize('phone', 'x')\n"
        "def b(fn: IdentityCanonicalizer):\n"
        "    return fn('phone', 'x')\n",
        encoding="utf-8",
    )
    assert direct_calls(tmp_path) == ["planted.py:3", "planted.py:5"]
