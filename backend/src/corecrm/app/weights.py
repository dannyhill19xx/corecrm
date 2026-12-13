"""Веса поставки: манифест, наличие и размер, sha256, множество пропуска (критерий 7 § Phase 12.1).

**Откуда (план ``12.1-20``, ``D-09-23``, ``D-09-27``, ``D-09-13``).** Веса — артефакт ВНЕ образа:
файлы на 7.5 ГБ, которые администратор кладёт в ``CORECRM_MODELS_DIR`` сам. До плана поставка не
знала их состава: ``bin/corecrm up`` искал в каталоге хоть один ``.gguf``, а сервис без своего
веса уходил в перезапуск по кругу, и приёмочный узел подъёма мерцал вместе с ним. Эмбеддер не
значился нигде — воркер качал его с Hugging Face в ``/tmp`` контейнера при первом вопросе.

**Манифест — раздел ``[weights.*]`` профиля железа** (``deploy/hardware-profile.toml``, в образе —
``/etc/corecrm/hardware-profile.toml``). У каждого веса — файлы (путь от каталога весов, размер,
sha256) и сервисы, которые грузят его САМИ. ``starts_without`` объявляет вес, без которого сервис
поднимается и отвечает на нужду в нём отказом с именем (веса распознавания грузятся лениво,
``stt-weights-absent``). ``[weights.dependents]`` — объявленное замыкание: сервис, грузящий вес, →
все, кто поднимается только после него. Его сверяет с ``depends_on`` compose узел
``tests/boundary/test_weights_closure.py``: у образа compose нет, и замыкание он берёт отсюда.

**Две проверки — разной цены.** :func:`missing` смотрит наличие и размер: это миллисекунды, и
``up`` зовёт её на каждом подъёме. :func:`verify` считает sha256 каждого файла: это десятки секунд
на 6 ГБ GGUF, поэтому сверка — шаг УСТАНОВКИ весов с ненулевым кодом (``bin/corecrm weights
verify``), а не старта.

Модуль — чистые правила и чтение TOML (``tomllib``): ни сети, ни базы, ни compose.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Final

__all__ = [
    "DEPENDENTS",
    "SECTION",
    "SKIP_PREFIX",
    "Manifest",
    "ManifestError",
    "Mismatch",
    "Missing",
    "Weight",
    "WeightFile",
    "check_lines",
    "load_manifest",
    "missing",
    "read_manifest",
    "skip_set",
    "verify",
    "verify_lines",
    "verify_start_line",
]

#: Раздел профиля железа, в котором живёт манифест.
SECTION: Final = "weights"

#: Подраздел объявленного замыкания: сервис, грузящий вес сам, → кто поднимается только после.
DEPENDENTS: Final = "dependents"

#: Начало последней строки ``weights check``: множество пропуска через пробел. ASCII намеренно —
#: её читает ``sh`` обёртки, и кириллица в ней зависела бы от кодовой страницы консоли.
SKIP_PREFIX: Final = "skip:"

#: Строка оператора на файл, которого нет.
ABSENT_LINE: Final = "нет {path} — нужен сервисам {services}"

#: Строка оператора на файл не того размера (докачан не до конца, или другой файл).
WRONG_SIZE_LINE: Final = (
    "не тот размер {path}: {found} Б, в манифесте {expected} Б — нужен сервисам {services}"
)

#: Хвост строки веса, без которого сервисы поднимаются (``starts_without``).
STARTS_WITHOUT_TAIL: Final = " (поднимается без него: {without})"

CHECK_ALL_PRESENT: Final = "weights check: все файлы весов на месте — {count}"
CHECK_SHORT: Final = "weights check: не хватает файлов весов — {missing} из {count}"
CHECK_SKIPPED: Final = "weights check: без весов не поднимутся {services}"

VERIFY_START: Final = "weights verify: сверяю sha256 — файлов {count}, {size} Б"
VERIFY_MISMATCH_LINE: Final = "не совпал sha256 {path}: на диске {found}, в манифесте {expected}"
VERIFY_ABSENT_LINE: Final = "нет {path} — сверять нечего"
VERIFY_PASSED: Final = "weights verify: совпали все файлы весов — {count}"
VERIFY_FAILED: Final = (
    "weights verify: не совпало {bad} из {count} — веса не те, повреждены или не докачаны; "
    "положите файлы по манифесту и повторите"
)

#: Порция чтения при хешировании: GGUF весит 6 ГБ, и читать его целиком в память нельзя.
_CHUNK: Final = 1 << 20

_HEX: Final = frozenset("0123456789abcdef")


class ManifestError(ValueError):
    """Манифест не прочитан или не той формы. Строка называет, что именно не так."""


@dataclass(frozen=True)
class WeightFile:
    """Файл веса: путь от каталога весов (через ``/``), размер в байтах, sha256."""

    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Weight:
    """Вес поставки: файлы, сервисы, которые грузят его сами, и поднимаются ли они без него."""

    name: str
    files: tuple[WeightFile, ...]
    services: tuple[str, ...]
    starts_without: bool = False
    #: Что значит отсутствие для сервиса, который поднимается без веса; пусто — не поднимается.
    without: str = ""


@dataclass(frozen=True)
class Manifest:
    """Веса в порядке профиля и объявленное замыкание сервисов."""

    weights: tuple[Weight, ...]
    dependents: Mapping[str, tuple[str, ...]]

    def files(self) -> list[tuple[Weight, WeightFile]]:
        return [(weight, item) for weight in self.weights for item in weight.files]


@dataclass(frozen=True)
class Missing:
    """Файл, которого нет (``found_size`` — ``None``) или который не того размера."""

    weight: Weight
    file: WeightFile
    found_size: int | None


@dataclass(frozen=True)
class Mismatch:
    """Файл, чей sha256 не тот (``found`` — сумма на диске) или которого нет (``None``)."""

    weight: Weight
    file: WeightFile
    found: str | None


def _names(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ManifestError(f"{where}: ожидался список имён сервисов")
    return tuple(value)


def _file(raw: object, where: str) -> WeightFile:
    if not isinstance(raw, dict):
        raise ManifestError(f"{where}: файл — не таблица {{ path, size, sha256 }}")
    path, size, digest = raw.get("path"), raw.get("size"), raw.get("sha256")
    if not isinstance(path, str) or not path:
        raise ManifestError(f"{where}: у файла нет пути")
    posix = PurePosixPath(path)
    if posix.is_absolute() or ".." in posix.parts or "\\" in path:
        raise ManifestError(f"{where}: путь {path} — не путь от каталога весов")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ManifestError(f"{where}: у {path} нет размера в байтах")
    if not isinstance(digest, str) or len(digest) != 64 or not set(digest) <= _HEX:
        raise ManifestError(f"{where}: у {path} нет sha256 (64 знака, строчные)")
    return WeightFile(path=path, size=size, sha256=digest)


def _weight(name: str, raw: Mapping[str, Any]) -> Weight:
    where = f"[{SECTION}.{name}]"
    files = raw.get("files")
    if not isinstance(files, list) or not files:
        raise ManifestError(f"{where}: у веса нет файлов")
    starts_without = raw.get("starts_without", False)
    if not isinstance(starts_without, bool):
        raise ManifestError(f"{where}: starts_without — да или нет")
    without = raw.get("without", "")
    if not isinstance(without, str) or (starts_without and not without.strip()):
        raise ManifestError(
            f"{where}: вес, без которого сервис поднимается, обязан сказать, что тогда"
        )
    services = _names(raw.get("services"), where)
    if not services:
        raise ManifestError(f"{where}: у веса нет сервисов")
    return Weight(
        name=name,
        files=tuple(_file(item, where) for item in files),
        services=services,
        starts_without=starts_without,
        without=without.strip(),
    )


def read_manifest(profile: Mapping[str, Any]) -> Manifest:
    """Манифест из разобранного профиля железа. Не той формы — :class:`ManifestError`."""
    section = profile.get(SECTION)
    if not isinstance(section, dict) or not section:
        raise ManifestError(f"в профиле нет раздела [{SECTION}] — состав весов не объявлен")
    raw_dependents = section.get(DEPENDENTS)
    if not isinstance(raw_dependents, dict):
        raise ManifestError(f"в профиле нет [{SECTION}.{DEPENDENTS}] — замыкание не объявлено")
    found = tuple(
        _weight(name, raw)
        for name, raw in section.items()
        if name != DEPENDENTS and isinstance(raw, dict)
    )
    if not found:
        raise ManifestError(f"в разделе [{SECTION}] нет ни одного веса")
    dependents = {
        name: _names(value, f"[{SECTION}.{DEPENDENTS}].{name}")
        for name, value in raw_dependents.items()
    }
    loaders = {service for weight in found for service in weight.services}
    absent = sorted(loaders - set(dependents))
    if absent:
        raise ManifestError(
            f"[{SECTION}.{DEPENDENTS}] не называет замыкания для {', '.join(absent)}: сервис, "
            "грузящий вес, обязан объявить, кто поднимается только после него"
        )
    return Manifest(weights=found, dependents=dependents)


def load_manifest(path: Path) -> Manifest:
    """Манифест из файла профиля. Файл не прочитан или не TOML — :class:`ManifestError`."""
    try:
        text = path.read_text("utf-8")
    except (OSError, UnicodeDecodeError) as cannot:
        raise ManifestError(f"профиль {path} не прочитан: {cannot}") from cannot
    try:
        profile = tomllib.loads(text)
    except tomllib.TOMLDecodeError as bad:
        raise ManifestError(f"профиль {path} — не TOML: {bad}") from bad
    return read_manifest(profile)


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


def missing(models_dir: Path, manifest: Manifest) -> list[Missing]:
    """Файлы манифеста, которых в ``models_dir`` нет или которые не того размера — по порядку."""
    found: list[Missing] = []
    for weight, item in manifest.files():
        size = _size(models_dir / item.path)
        if size != item.size:
            found.append(Missing(weight=weight, file=item, found_size=size))
    return found


def skip_set(found_missing: Iterable[Missing], manifest: Manifest) -> tuple[str, ...]:
    """Сервисы, которые без весов НЕ поднимаются: грузящие вес сами и всё их замыкание.

    Порядок — сначала грузящие (по манифесту), затем зависимые (по объявлению): строка ``up``
    читается так, как поднимался бы контур. Веса ``starts_without`` в множество не входят.
    """
    ordered: list[str] = []
    blocked = [item.weight for item in found_missing if not item.weight.starts_without]
    for weight in blocked:
        for service in weight.services:
            if service not in ordered:
                ordered.append(service)
    for service in list(ordered):
        for dependent in manifest.dependents.get(service, ()):
            if dependent not in ordered:
                ordered.append(dependent)
    return tuple(ordered)


def _digest(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None


def verify(models_dir: Path, manifest: Manifest) -> list[Mismatch]:
    """sha256 каждого файла манифеста против записанного — расхождения по порядку."""
    found: list[Mismatch] = []
    for weight, item in manifest.files():
        digest = _digest(models_dir / item.path)
        if digest != item.sha256:
            found.append(Mismatch(weight=weight, file=item, found=digest))
    return found


def _bytes(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def check_lines(found_missing: Sequence[Missing], manifest: Manifest) -> list[str]:
    """Строки ``weights check``: файл на строку, итог, последней — множество пропуска (ASCII)."""
    lines: list[str] = []
    for item in found_missing:
        services = ", ".join(item.weight.services)
        if item.found_size is None:
            line = ABSENT_LINE.format(path=item.file.path, services=services)
        else:
            line = WRONG_SIZE_LINE.format(
                path=item.file.path,
                found=_bytes(item.found_size),
                expected=_bytes(item.file.size),
                services=services,
            )
        if item.weight.starts_without:
            line += STARTS_WITHOUT_TAIL.format(without=item.weight.without)
        lines.append(line)
    count = len(manifest.files())
    skipped = skip_set(found_missing, manifest)
    if found_missing:
        lines.append(CHECK_SHORT.format(missing=len(found_missing), count=count))
    else:
        lines.append(CHECK_ALL_PRESENT.format(count=count))
    if skipped:
        lines.append(CHECK_SKIPPED.format(services=", ".join(skipped)))
    lines.append(" ".join([SKIP_PREFIX, *skipped]))
    return lines


def verify_lines(found: Sequence[Mismatch], manifest: Manifest) -> list[str]:
    """Строки итога ``weights verify``: расхождение на строку, затем итог."""
    lines = [
        VERIFY_ABSENT_LINE.format(path=item.file.path)
        if item.found is None
        else VERIFY_MISMATCH_LINE.format(
            path=item.file.path, found=item.found, expected=item.file.sha256
        )
        for item in found
    ]
    count = len(manifest.files())
    if found:
        lines.append(VERIFY_FAILED.format(bad=len(found), count=count))
    else:
        lines.append(VERIFY_PASSED.format(count=count))
    return lines


def verify_start_line(manifest: Manifest) -> str:
    """Строка до сверки: сколько файлов и байтов — на 6 ГБ GGUF она идёт десятки секунд."""
    files = manifest.files()
    return VERIFY_START.format(count=len(files), size=_bytes(sum(item.size for _, item in files)))
