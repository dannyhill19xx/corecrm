"""Правило переноса раскладки тома байтов (критерий 6 § Phase 12.1, план ``12.1-08``, задача 1).

До плана ``12.1-07`` байты лежали по ``ab/cd/<хэш>``; после него — по ``<тенант>/ab/cd/<хэш>``.
Лежащие файлы переносит глагол ``corecrm storage relayout`` (задача 2), а ЧТО и КУДА переносится,
решает одна чистая функция :func:`~corecrm.app.documents.layout.plan_relayout`: вход — ссылки базы
``(тенант, хэш)`` и множество лежащих относительных путей, выход — упорядоченные шаги. Файловой
системы правило не трогает, поэтому каждое его свойство проверяется здесь без тома: шаги
исполняет :func:`_apply` — модель тома на множествах.

Свойства, которые держат узлы:

* **Порядок** — размещения (``Link``/``Skip``/``Missing``) все до первого ``Unlink``, снятия все до
  первого ``Prune``: убийство на любом шаге оставляет у каждой ссылки либо источник, либо цель.
* **Источник снимается последним и только когда у ВСЕХ ссылающихся тенантов цель на месте.**
* **Повтор на результате прохода** — только ``Skip`` (и ``Missing`` у того, чего нет нигде).
* **Наполовину перенесённый вход сходится к тому же итогу** — перебор всех промежуточных
  состояний трёх ссылок.
* **Обратно** (``to="hash"``): копии разных тенантов одного хэша сливаются в один файл, каталоги
  тенантов снимаются, сироты остаются.
* **Круг** «вперёд — назад» возвращает исходное множество файлов.
"""

from __future__ import annotations

import dataclasses
import itertools
import uuid
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Final

import pytest

from corecrm.app.documents.layout import (
    LAYOUTS,
    Link,
    Missing,
    Prune,
    RelayoutPlan,
    Skip,
    Unlink,
    legacy_path,
    plan_relayout,
)
from corecrm.app.documents.storage import InvalidContentHash, InvalidTenant, path_for

TENANT_A: Final = uuid.UUID("0a0a0a0a-0000-4000-8000-00000000000a")
TENANT_B: Final = uuid.UUID("0b0b0b0b-0000-4000-8000-00000000000b")

#: Хэши с разными первыми ступенями: удаление ступени одного не прячется за файлом другого.
H1: Final = "a1" + "1" * 62
H2: Final = "b2" + "2" * 62
H3: Final = "c3" + "3" * 62
#: Хэш сироты — ступень своя.
H4: Final = "d4" + "4" * 62
#: Хэш сироты под той же первой ступенью, что у ``H1``: держит ступень ``a1`` от снятия.
H5: Final = "a1" + "5" * 62

STAGING: Final = "_staging"


def _tenant(tenant: uuid.UUID, digest: str) -> str:
    return path_for(tenant, digest).as_posix()


def _parents(path: str) -> set[str]:
    parts = PurePosixPath(path).parts
    return {PurePosixPath(*parts[:depth]).as_posix() for depth in range(1, len(parts))}


def _directories(files: Iterable[str]) -> frozenset[str]:
    found: set[str] = set()
    for path in files:
        found |= _parents(path)
    return frozenset(found)


def _apply(
    plan: RelayoutPlan, files: frozenset[str], directories: frozenset[str]
) -> tuple[frozenset[str], frozenset[str]]:
    """Модель тома: исполнить шаги на множествах — так, как их исполнит глагол на диске."""
    now = set(files)
    dirs = set(directories)
    for step in plan.steps:
        if isinstance(step, Link):
            assert step.source in now, f"источника {step.source} нет: {step}"
            now.add(step.target)
            dirs |= _parents(step.target)
        elif isinstance(step, Unlink):
            now.discard(step.source)
        elif isinstance(step, Prune):
            inside = [path for path in now if path.startswith(step.directory + "/")]
            assert not inside, f"ступень {step.directory} снимается непустой: {inside}"
            dirs.discard(step.directory)
    return frozenset(now), frozenset(dirs)


def _kinds(plan: RelayoutPlan) -> list[str]:
    return [type(step).__name__ for step in plan.steps]


def _forward_world() -> tuple[set[tuple[uuid.UUID, str]], frozenset[str]]:
    """A: H1, H2; B: H2, H3 (байтов нет нигде). Лежат H1, H2 и сироты H4, H5 по-старому."""
    references = {(TENANT_A, H1), (TENANT_A, H2), (TENANT_B, H2), (TENANT_B, H3)}
    files = frozenset(legacy_path(digest) for digest in (H1, H2, H4, H5))
    return references, files


# ---------------------------------------------------------------------------
# Форма
# ---------------------------------------------------------------------------


def test_the_legacy_address_is_the_tail_of_the_tenant_address() -> None:
    """Старая раскладка — хвост правила адреса без каталога тенанта, второго правила нет."""
    assert legacy_path(H1) == f"a1/11/{H1}"
    assert _tenant(TENANT_A, H1) == f"{TENANT_A}/{legacy_path(H1)}"
    with pytest.raises(InvalidContentHash):
        legacy_path("A1" + "1" * 62)


def test_the_two_layouts_are_named_and_nothing_else_is_accepted() -> None:
    assert LAYOUTS == ("tenant", "hash")
    with pytest.raises(ValueError, match="tenant"):
        plan_relayout((), (), to="other")  # type: ignore[arg-type]


def test_a_reference_is_a_uuid_and_a_hash_of_the_right_form() -> None:
    """Ссылка базы с тенантом строкой или хэшем не той формы — громкий отказ, а не тихий пропуск."""
    with pytest.raises(InvalidTenant):
        plan_relayout([(str(TENANT_A), H1)], (), to="tenant")  # type: ignore[list-item]
    with pytest.raises(InvalidContentHash):
        plan_relayout([(TENANT_A, H1[:-1])], (), to="tenant")


def test_the_steps_are_frozen_values() -> None:
    step = Link(source=legacy_path(H1), target=_tenant(TENANT_A, H1))
    with pytest.raises(dataclasses.FrozenInstanceError):
        step.source = "x"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Вперёд: to="tenant"
# ---------------------------------------------------------------------------


def test_forward_links_every_reference_and_names_what_was_never_there() -> None:
    references, files = _forward_world()
    plan = plan_relayout(references, files, to="tenant", directories=_directories(files))

    assert plan.of(Link) == (
        Link(source=legacy_path(H1), target=_tenant(TENANT_A, H1)),
        Link(source=legacy_path(H2), target=_tenant(TENANT_A, H2)),
        Link(source=legacy_path(H2), target=_tenant(TENANT_B, H2)),
    ), plan.steps
    assert plan.of(Skip) == ()
    assert plan.of(Missing) == (Missing(target=_tenant(TENANT_B, H3)),)
    assert plan.of(Unlink) == (Unlink(source=legacy_path(H1)), Unlink(source=legacy_path(H2)))
    # Ступень `a1/11` пуста после снятия H1, но `a1` держит сирота H5 (`a1/55/…`).
    assert plan.of(Prune) == (Prune(directory="a1/11"), Prune(directory="b2/22"), Prune("b2"))
    assert plan.orphans == (legacy_path(H5), legacy_path(H4))


def test_forward_places_everything_before_any_unlink_and_unlinks_before_any_prune() -> None:
    """Порядок — несущее свойство: размещения, затем снятия, затем ступени. Ни одного шага назад."""
    references, files = _forward_world()
    kinds = _kinds(plan_relayout(references, files, to="tenant", directories=_directories(files)))
    rank = {"Link": 0, "Skip": 0, "Missing": 0, "Unlink": 1, "Prune": 2}
    assert [rank[kind] for kind in kinds] == sorted(rank[kind] for kind in kinds), kinds


def test_forward_keeps_a_source_while_any_referencing_tenant_lacks_its_copy() -> None:
    """Источник снимается, только когда у ВСЕХ ссылающихся тенантов цель будет на месте.

    Том после обрыва: H2 у A уже перенесён, у B — ещё нет, источник лежит. Правило не снимает
    источник «потому что одна копия уже есть»: сначала ``Link`` для B, и только после него —
    ``Unlink`` источника.
    """
    references = {(TENANT_A, H2), (TENANT_B, H2)}
    files = frozenset({legacy_path(H2), _tenant(TENANT_A, H2)})
    plan = plan_relayout(references, files, to="tenant", directories=_directories(files))
    assert plan.of(Skip) == (Skip(target=_tenant(TENANT_A, H2)),)
    assert plan.of(Link) == (Link(source=legacy_path(H2), target=_tenant(TENANT_B, H2)),)
    assert plan.of(Unlink) == (Unlink(source=legacy_path(H2)),)
    assert _kinds(plan).index("Unlink") > _kinds(plan).index("Link")


def test_forward_twice_is_only_skips_and_the_names_of_what_never_was() -> None:
    """Повтор на результате первого прохода: ни переноса, ни снятия, ни ступени."""
    references, files = _forward_world()
    first = plan_relayout(references, files, to="tenant", directories=_directories(files))
    after, dirs = _apply(first, files, _directories(files))
    second = plan_relayout(references, after, to="tenant", directories=dirs)
    assert set(_kinds(second)) == {"Skip", "Missing"}, second.steps
    assert len(second.of(Skip)) == 3
    assert second.orphans == first.orphans

    clean = {(TENANT_A, H1), (TENANT_B, H2)}
    files = frozenset({legacy_path(H1), legacy_path(H2)})
    once, dirs = _apply(
        plan_relayout(clean, files, to="tenant", directories=_directories(files)),
        files,
        _directories(files),
    )
    twice = plan_relayout(clean, once, to="tenant", directories=dirs)
    assert set(_kinds(twice)) == {"Skip"}, twice.steps


def test_forward_from_any_half_moved_state_converges_to_the_same_volume() -> None:
    """Каждое промежуточное состояние трёх ссылок (источник ли лежит, цель ли лежит) сходится.

    Перебор — все 4³ комбинаций «источник есть/нет × цель есть/нет» для трёх ссылок, кроме
    тех, где у ссылки нет ни того, ни другого при живом исходе (их правило честно называет
    ``Missing``). Итог каждого состояния — тот же, что у прохода с исходного тома.
    """
    references = [(TENANT_A, H1), (TENANT_A, H2), (TENANT_B, H2)]
    origin = frozenset({legacy_path(H1), legacy_path(H2), legacy_path(H4)})
    expected, _ = _apply(
        plan_relayout(references, origin, to="tenant", directories=_directories(origin)),
        origin,
        _directories(origin),
    )
    checked = 0
    for targets in itertools.product((False, True), repeat=3):
        for sources in itertools.product((False, True), repeat=2):
            files = {legacy_path(H4)}
            files |= {
                legacy_path(digest) for digest, kept in zip((H1, H2), sources, strict=True) if kept
            }
            files |= {
                _tenant(tenant, digest)
                for (tenant, digest), done in zip(references, targets, strict=True)
                if done
            }
            # Состояние, достижимое обрывом: источник снят только после всех целей хэша.
            reachable = all(
                kept
                or all(done for (_, d), done in zip(references, targets, strict=True) if d == h)
                for h, kept in zip((H1, H2), sources, strict=True)
            )
            if not reachable:
                continue
            state = frozenset(files)
            plan = plan_relayout(references, state, to="tenant", directories=_directories(state))
            assert plan.of(Missing) == (), (targets, sources, plan.steps)
            result, _ = _apply(plan, state, _directories(state))
            assert result == expected, (targets, sources, sorted(result ^ expected))
            checked += 1
    assert checked >= 10, checked


def test_forward_prunes_only_old_steps_never_a_tenant_and_never_staging() -> None:
    """Пустые ступени старой раскладки снимаются (и при повторе после обрыва); каталоги тенантов
    и ``_staging`` — никогда. Чужой файл в ступени держит её и в сироты не попадает."""
    junk = f"a1/11/{H1}.restore-part"
    files = frozenset({_tenant(TENANT_A, H2), junk})
    directories = _directories(files) | {
        "c3/33",
        "c3",
        f"{TENANT_B}/d4/44",
        f"{TENANT_B}/d4",
        str(TENANT_B),
        STAGING,
    }
    plan = plan_relayout({(TENANT_A, H2)}, files, to="tenant", directories=directories)
    assert plan.of(Prune) == (Prune(directory="c3/33"), Prune(directory="c3")), plan.steps
    assert plan.orphans == ()


# ---------------------------------------------------------------------------
# Назад: to="hash"
# ---------------------------------------------------------------------------


def _backward_world() -> tuple[set[tuple[uuid.UUID, str]], frozenset[str]]:
    """После переноса: A — H1, H2; B — H2 (тот же хэш, свой файл); B — сирота-пара H5."""
    references = {(TENANT_A, H1), (TENANT_A, H2), (TENANT_B, H2), (TENANT_B, H3)}
    files = frozenset(
        {
            _tenant(TENANT_A, H1),
            _tenant(TENANT_A, H2),
            _tenant(TENANT_B, H2),
            _tenant(TENANT_B, H5),
            legacy_path(H4),
        }
    )
    return references, files


def test_backward_merges_the_copies_of_one_hash_into_one_file() -> None:
    references, files = _backward_world()
    plan = plan_relayout(references, files, to="hash", directories=_directories(files))
    first = sorted((TENANT_A, TENANT_B), key=str)[0]
    assert plan.of(Link) == (
        Link(source=_tenant(TENANT_A, H1), target=legacy_path(H1)),
        Link(source=_tenant(first, H2), target=legacy_path(H2)),
    ), plan.steps
    assert plan.of(Missing) == (Missing(target=legacy_path(H3)),)
    assert plan.of(Unlink) == (
        Unlink(source=_tenant(TENANT_A, H1)),
        Unlink(source=_tenant(TENANT_A, H2)),
        Unlink(source=_tenant(TENANT_B, H2)),
    )
    # Каталог A снимается целиком; у B остаётся сирота H5 — его ступени и каталог стоят.
    assert plan.of(Prune) == (
        Prune(directory=f"{TENANT_A}/a1/11"),
        Prune(directory=f"{TENANT_A}/b2/22"),
        Prune(directory=f"{TENANT_B}/b2/22"),
        Prune(directory=f"{TENANT_A}/a1"),
        Prune(directory=f"{TENANT_A}/b2"),
        Prune(directory=f"{TENANT_B}/b2"),
        Prune(directory=str(TENANT_A)),
    ), plan.steps
    assert plan.orphans == (_tenant(TENANT_B, H5),)


def test_backward_never_prunes_old_steps_or_staging() -> None:
    files = frozenset({legacy_path(H4)})
    directories = _directories(files) | {"c3/33", "c3", STAGING}
    plan = plan_relayout((), files, to="hash", directories=directories)
    assert plan.steps == ()
    assert plan.orphans == ()


def test_backward_twice_is_only_skips_and_the_names_of_what_never_was() -> None:
    references, files = _backward_world()
    first = plan_relayout(references, files, to="hash", directories=_directories(files))
    after, dirs = _apply(first, files, _directories(files))
    second = plan_relayout(references, after, to="hash", directories=dirs)
    assert set(_kinds(second)) == {"Skip", "Missing"}, second.steps
    assert second.of(Skip) == (Skip(target=legacy_path(H1)), Skip(target=legacy_path(H2)))


# ---------------------------------------------------------------------------
# Круг
# ---------------------------------------------------------------------------


def test_forward_then_backward_returns_the_original_set_of_files() -> None:
    """Круг «вперёд — назад» (шаг обновления, затем шаг отката) — исходное множество файлов."""
    references, origin = _forward_world()
    references.discard((TENANT_B, H3))
    dirs = _directories(origin)
    forward, dirs = _apply(
        plan_relayout(references, origin, to="tenant", directories=dirs), origin, dirs
    )
    assert forward == {
        _tenant(TENANT_A, H1),
        _tenant(TENANT_A, H2),
        _tenant(TENANT_B, H2),
        legacy_path(H4),
        legacy_path(H5),
    }, sorted(forward)
    back, dirs = _apply(
        plan_relayout(references, forward, to="hash", directories=dirs), forward, dirs
    )
    assert back == origin, sorted(back ^ origin)
    assert dirs == _directories(origin), sorted(dirs ^ _directories(origin))
