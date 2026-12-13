"""Перенос раскладки тома байтов: ЧТО и КУДА переносится — одной чистой функцией.

ЗАЧЕМ ПРАВИЛО ОТДЕЛЬНО ОТ ГЛАГОЛА
---------------------------------

До плана ``12.1-07`` байты лежали по ``ab/cd/<хэш>``, после него — по
``<тенант>/ab/cd/<хэш>`` (:func:`~corecrm.app.documents.storage.path_for`, критерий 6
§ Phase 12.1, ``D-09-20``). Лежащие файлы переносит глагол ``corecrm storage relayout`` —
шаг процедуры обновления между ``migrate`` и ``up`` (и тот же глагол с ``--to hash`` —
шаг отката ДО ``downgrade``). Глагол трогает диск; решение «что куда» диска не трогает и
живёт здесь: вход — ссылки базы ``(тенант, хэш)`` и множество лежащих относительных путей,
выход — упорядоченные шаги. Поэтому каждое свойство переноса (порядок, сходимость после
обрыва, слияние копий) проверяется без тома, на множествах, а глагол остаётся исполнителем.

Модуль на одной stdlib и правиле адреса — без файловой системы и без адаптеров (контракт
слоёв): его импортирует и глагол, и сверка бэкапа.

ПОРЯДОК — НЕСУЩЕЕ СВОЙСТВО, А НЕ АККУРАТНОСТЬ
--------------------------------------------

Шаги идут тремя полосами: сначала все размещения (:class:`Link`, :class:`Skip`,
:class:`Missing`), затем все снятия источников (:class:`Unlink`), затем пустые ступени
(:class:`Prune`). Убийство процесса на любом шаге оставляет у каждой ссылки либо источник,
либо цель, — повтор строит план заново по тому, что лежит, и доделывает. Источник
снимается, только когда у КАЖДОЙ ссылки его хэша цель будет на месте: перенос, который
удалял бы источник раньше цели, терял бы файл ровно на обрыве между двумя шагами.

**Две копии одного хэша у двух тенантов — два имени одного инода** (глагол ставит их
``os.link``): ``unlink`` у одного не трогает другого. Файлы не правятся на месте — адрес
есть хэш содержимого, запись идёт ``os.replace``, — поэтому общий инод безопасен.

СИРОТЫ НАЗЫВАЮТСЯ, НО НЕ УДАЛЯЮТСЯ
----------------------------------

Файл раскладки, которую покидаем, без единой ссылки в базе — сирота (``D-11-27``: пять
таких на контуре разработки). Правило отдаёт их отдельным списком, глагол печатает число и
где лежит перечень. Удаление сирот — предмет ``D-08-05`` (решение по Open Question 8
исследования фазы 12.1: оставить с числом); правило шага удаления для них не строит.

ДВА НАПРАВЛЕНИЯ
---------------

* ``to="tenant"`` — вперёд: ссылка ``(T, h)`` получает ``T/ab/cd/h`` из ``ab/cd/h``.
* ``to="hash"`` — назад, для отката на образ до ``12.1-07``: копии разных тенантов одного
  хэша сливаются в один ``ab/cd/h`` (источник — копия тенанта, первого по печати UUID), и
  каталоги тенантов снимаются, когда в них не осталось ни файла.

Ступени снимаются только у раскладки, которую покидаем: вперёд — ``ab`` и ``ab/cd``, назад
— ``<тенант>``, ``<тенант>/ab``, ``<тенант>/ab/cd``. ``_staging`` и всё, что не имеет формы
ни одной раскладки, правило не трогает никогда.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final, Literal, TypeVar
from uuid import UUID

from corecrm.app.documents.storage import InvalidContentHash, path_for

__all__ = [
    "LAYOUTS",
    "Layout",
    "Link",
    "Missing",
    "Prune",
    "RelayoutPlan",
    "Skip",
    "Step",
    "Unlink",
    "legacy_path",
    "plan_relayout",
]

Layout = Literal["tenant", "hash"]

#: Две раскладки и только они: ``tenant`` — текущая (``12.1-07``), ``hash`` — прежняя.
LAYOUTS: Final[tuple[Layout, ...]] = ("tenant", "hash")

#: Тенант, которым правило адреса спрашивается о ХВОСТЕ пути. Любой UUID дал бы тот же
#: хвост; нулевой назван, чтобы никто не принял его за контур.
_ANY_TENANT: Final = UUID(int=0)

#: Глубина файла старой раскладки (``ab/cd/h``) и текущей (``T/ab/cd/h``).
_LEGACY_DEPTH: Final = 3
_TENANT_DEPTH: Final = 4


@dataclass(frozen=True, slots=True)
class Link:
    """Поставить ``target`` из ``source``: ``os.link`` во временное имя и ``os.replace``."""

    source: str
    target: str


@dataclass(frozen=True, slots=True)
class Skip:
    """Цель уже на месте — переносить нечего."""

    target: str


@dataclass(frozen=True, slots=True)
class Missing:
    """Адрес в базе есть, а байтов нет ни по одному адресу — ни источника, ни цели.

    Не отказ: сидовый звонок несёт адрес записи без байтов («БАЙТОВ ЗАПИСИ СИД НЕ КЛАДЁТ»),
    и такие ссылки были «без байтов» и до переноса.
    """

    target: str


@dataclass(frozen=True, slots=True)
class Unlink:
    """Снять источник — только после того, как каждая ссылка его хэша нашла цель."""

    source: str


@dataclass(frozen=True, slots=True)
class Prune:
    """Снять пустую ступень покидаемой раскладки — после всех снятий, глубже — раньше."""

    directory: str


Step = Link | Skip | Missing | Unlink | Prune

_S = TypeVar("_S", Link, Skip, Missing, Unlink, Prune)


@dataclass(frozen=True, slots=True)
class RelayoutPlan:
    """Шаги переноса по порядку исполнения и сироты покидаемой раскладки (не удаляются)."""

    to: Layout
    steps: tuple[Step, ...]
    orphans: tuple[str, ...]

    def of(self, kind: type[_S]) -> tuple[_S, ...]:
        """Шаги одного вида в порядке плана — для счёта и для узлов."""
        return tuple(step for step in self.steps if isinstance(step, kind))


def legacy_path(content_hash: str) -> str:
    """Адрес старой раскладки (до ``12.1-07``) — ``ab/cd/<хэш>``.

    Это хвост :func:`~corecrm.app.documents.storage.path_for` без каталога тенанта, а не
    вторая сборка ступеней: правило ступеней в продукте одно, и форму хэша проверяет оно же
    (:class:`~corecrm.app.documents.storage.InvalidContentHash`).
    """
    return PurePosixPath(*path_for(_ANY_TENANT, content_hash).parts[1:]).as_posix()


def _tenant_path(tenant_id: UUID, content_hash: str) -> str:
    return path_for(tenant_id, content_hash).as_posix()


def _legacy_hash(path: str) -> str | None:
    """Хэш файла старой раскладки — или ``None``, если путь не той формы."""
    parts = PurePosixPath(path).parts
    if len(parts) != _LEGACY_DEPTH:
        return None
    try:
        return parts[-1] if legacy_path(parts[-1]) == path else None
    except InvalidContentHash:
        return None


def _tenant_pair(path: str) -> tuple[UUID, str] | None:
    """Пара ``(тенант, хэш)`` файла текущей раскладки — или ``None``, если путь не той формы."""
    parts = PurePosixPath(path).parts
    if len(parts) != _TENANT_DEPTH:
        return None
    try:
        tenant = UUID(parts[0])
        return (tenant, parts[-1]) if _tenant_path(tenant, parts[-1]) == path else None
    except (ValueError, InvalidContentHash):
        return None


def _is_legacy_step(directory: str) -> bool:
    """``ab`` или ``ab/cd`` — ступень старой раскладки."""
    parts = PurePosixPath(directory).parts
    return 1 <= len(parts) <= 2 and all(
        len(part) == 2 and all(char in "0123456789abcdef" for char in part) for part in parts
    )


def _is_tenant_step(directory: str) -> bool:
    """``<тенант>``, ``<тенант>/ab`` или ``<тенант>/ab/cd`` — каталог текущей раскладки."""
    parts = PurePosixPath(directory).parts
    if not 1 <= len(parts) <= 3:
        return False
    try:
        if str(UUID(parts[0])) != parts[0]:
            return False
    except ValueError:
        return False
    return len(parts) == 1 or _is_legacy_step(PurePosixPath(*parts[1:]).as_posix())


def _prunes(candidates: Iterable[str], remaining: frozenset[str]) -> tuple[Prune, ...]:
    """Ступени, под которыми не осталось ни одного файла; глубже — раньше, затем по имени.

    Занятые каталоги считаются ОДНИМ проходом по оставшимся файлам, а не сравнением каждой
    ступени с каждым файлом: у тома на десятки тысяч документов ступеней ~65k, и
    попарное сравнение стоило бы миллиардов шагов.
    """
    occupied: set[str] = set()
    for path in remaining:
        occupied |= _ancestors(path)
    empty = {directory for directory in candidates if directory not in occupied}
    return tuple(
        Prune(directory=directory)
        for directory in sorted(empty, key=lambda name: (-name.count("/"), name))
    )


def _ancestors(path: str) -> set[str]:
    """Каталоги над файлом: ``T/ab/cd/h`` -> ``T``, ``T/ab``, ``T/ab/cd``."""
    parts = PurePosixPath(path).parts
    return {PurePosixPath(*parts[:depth]).as_posix() for depth in range(1, len(parts))}


def plan_relayout(
    references: Iterable[tuple[UUID, str]],
    present: Iterable[str],
    *,
    to: Layout,
    directories: Iterable[str] = (),
) -> RelayoutPlan:
    """Шаги переноса тома к раскладке ``to`` и сироты покидаемой раскладки.

    ``references`` — ссылки базы ``(тенант, хэш)`` (повторы сливаются); ``present`` —
    относительные пути лежащих файлов (``/``-разделитель); ``directories`` — лежащие
    каталоги, чтобы ступень, опустевшая в прерванном проходе, снималась и при повторе.
    Тенант строкой и хэш не той формы — громкий отказ правила адреса, а не пропуск ссылки.
    """
    if to not in LAYOUTS:
        raise ValueError(f"раскладка {to!r} неизвестна; известны {', '.join(LAYOUTS)}")
    pairs = {(tenant, digest) for tenant, digest in references}
    for tenant, digest in pairs:
        path_for(tenant, digest)
    files = frozenset(present)
    by_hash: dict[str, list[UUID]] = {}
    for tenant, digest in pairs:
        by_hash.setdefault(digest, []).append(tenant)
    for tenants in by_hash.values():
        tenants.sort(key=str)

    placements: list[Link | Skip | Missing] = []
    unlinks: list[Unlink] = []
    if to == "tenant":
        placed = set(files)
        for tenant, digest in sorted(pairs, key=lambda pair: _tenant_path(*pair)):
            target, source = _tenant_path(tenant, digest), legacy_path(digest)
            if target in files:
                placements.append(Skip(target=target))
            elif source in files:
                placements.append(Link(source=source, target=target))
                placed.add(target)
            else:
                placements.append(Missing(target=target))
        for digest in sorted(by_hash):
            source = legacy_path(digest)
            if source in files and all(
                _tenant_path(tenant, digest) in placed for tenant in by_hash[digest]
            ):
                unlinks.append(Unlink(source=source))
        orphans = sorted(
            path for path in files if (found := _legacy_hash(path)) and found not in by_hash
        )
        steps_of_layout = _is_legacy_step
    else:
        placed = set(files)
        for digest in sorted(by_hash, key=legacy_path):
            target = legacy_path(digest)
            if target in files:
                placements.append(Skip(target=target))
                continue
            sources = [
                _tenant_path(tenant, digest)
                for tenant in by_hash[digest]
                if _tenant_path(tenant, digest) in files
            ]
            if sources:
                placements.append(Link(source=sources[0], target=target))
                placed.add(target)
            else:
                placements.append(Missing(target=target))
        for tenant, digest in sorted(pairs, key=lambda pair: _tenant_path(*pair)):
            source = _tenant_path(tenant, digest)
            if source in files and legacy_path(digest) in placed:
                unlinks.append(Unlink(source=source))
        orphans = sorted(
            path for path in files if (pair := _tenant_pair(path)) and pair not in pairs
        )
        steps_of_layout = _is_tenant_step

    remaining = frozenset(
        (files | {step.target for step in placements if isinstance(step, Link)})
        - {step.source for step in unlinks}
    )
    # Кандидаты — лежащие каталоги (ступень, опустевшая в прерванном проходе) и каталоги над
    # снятыми источниками; снимаются только ступени покидаемой раскладки.
    candidates = set(directories)
    for step in unlinks:
        candidates |= _ancestors(step.source)
    prunes = _prunes((d for d in candidates if steps_of_layout(d)), remaining)
    return RelayoutPlan(
        to=to,
        steps=(*placements, *unlinks, *prunes),
        orphans=tuple(orphans),
    )
