"""Отметка профиля сборки (OPS-02) и гейт по железу при старте (OPS-07).

Модуль объявлен в ``exhaustive_ignores`` контракта слоёв: он читает свойства
машины, а не домен, и уровня в стопке у него нет. Контракт ``independence``
держит его и ``corecrm.seed`` порознь — здесь нет ни одного импорта оттуда.

**Почему профиль сборки живёт здесь, а не в настройках.** Отметка — это факт о
*машине сборки*, а не конфигурация процесса: её нельзя переопределить,
не пересобрав образ. Читатель у неё общий с гейтом железа, и держать его в одном
месте — единственный способ гарантировать, что ответ о версии, баннер старта и
таблица проверок не разойдутся. Расхождение здесь было бы ровно той «тихой
деградацией», которую запрещает OPS-02.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "BUILD_PROFILE_STAMP",
    "CGROUP_MEMORY_MAX",
    "HARDWARE_PROFILE",
    "KNOWN_PROFILES",
    "PROC_MEMINFO",
    "UNKNOWN_PROFILE",
    "BuildProfile",
    "Check",
    "hardware_profile_path",
    "read_build_profile",
    "run",
    "total_memory_bytes",
]

#: Отметка, которую кладёт стадия ``cpucheck`` из ``deploy/Dockerfile.backend``.
BUILD_PROFILE_STAMP = Path("/etc/corecrm/build-profile")

#: Переопределение пути к отметке. Нужно тестам и разбору инцидента на машине,
#: где образ распакован не в корень.
BUILD_PROFILE_STAMP_ENV = "CORECRM_BUILD_PROFILE_STAMP"

#: Два профиля из OPS-02 и ничего больше. Всё остальное — ``unknown``.
KNOWN_PROFILES = ("avx512", "avx2")

#: Явное состояние, а не пустая строка: «отметки нет» обязано отличаться от
#: «профиль не выбран» и от «поле забыли заполнить» (канон ``10 §1``).
UNKNOWN_PROFILE = "unknown"

#: Декларативный профиль железа. Кладётся в образ из ``deploy/hardware-profile.toml``.
HARDWARE_PROFILE = Path("/etc/corecrm/hardware-profile.toml")
HARDWARE_PROFILE_ENV = "CORECRM_HARDWARE_PROFILE"

#: cgroup v2. В контейнере физический total врёт — смотреть надо сюда (Pitfall 8).
CGROUP_MEMORY_MAX = Path("/sys/fs/cgroup/memory.max")
PROC_MEMINFO = Path("/proc/meminfo")

#: Диагностические переопределения источников числа памяти.
#:
#: Существуют не ради удобства, а ради проверяемости: гейт обязан быть прогоняем
#: как процесс, с настоящим кодом возврата, на машине разработчика под Windows —
#: где ни cgroup, ни ``/proc/meminfo`` не существует физически. Без них строка
#: OPS-07 из карты валидации проверялась бы только внутри контейнера, то есть
#: реже всего и позже всего.
#:
#: Это переопределение **источника числа**, а не вердикта: порог по-прежнему
#: приходит из профиля железа, сравнение то же самое, и подставленный источник
#: попадает в вывод под своим именем. Обойти гейт этим не проще, чем правкой
#: ``hardware-profile.toml`` в том же образе (T-01-05-04, disposition accept).
CGROUP_MEMORY_MAX_ENV = "CORECRM_CGROUP_MEMORY_MAX"
PROC_MEMINFO_ENV = "CORECRM_PROC_MEMINFO"

_GIB = 1024**3


@dataclass(frozen=True)
class BuildProfile:
    """Профиль сборки, прочитанный из отметки образа.

    :param name: ``avx512`` | ``avx2`` | ``unknown``.
    :param forced: профиль задан явно через ``CORECRM_FORCE_BUILD_PROFILE``.
    :param reason: почему профиль такой. Пусто ровно в одном случае — процессор
        хоста сборки сообщил ``avx512f`` и выбор не навязывали.
    :param flags_source: откуда стадия сборки взяла флаги процессора.
    """

    name: str
    forced: bool
    reason: str
    flags_source: str

    @property
    def degraded(self) -> bool:
        """Профиль не самый быстрый из возможных — об этом надо сказать вслух."""
        return self.name != "avx512"

    @property
    def banner(self) -> str:
        """Человекочитаемая строка для лога старта.

        Форма зафиксирована требованием: ``build profile: avx512`` в лучшем
        случае и ``build profile: avx2 (host cpu lacks avx512f)`` во всех
        остальных. Скобка отсутствует ровно тогда, когда добавить к имени нечего.
        """
        return f"build profile: {self.name}" + (f" ({self.reason})" if self.reason else "")


def _path_from(explicit: Path | str | None, env_name: str, default: Path) -> Path:
    """Явный аргумент → переменная окружения → путь в образе. Именно в этом порядке."""
    if explicit is not None:
        return Path(explicit)
    override = os.environ.get(env_name, "").strip()
    return Path(override) if override else default


def _stamp_path(explicit: Path | str | None) -> Path:
    return _path_from(explicit, BUILD_PROFILE_STAMP_ENV, BUILD_PROFILE_STAMP)


def _parse_stamp(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def read_build_profile(path: Path | str | None = None) -> BuildProfile:
    """Профиль сборки из отметки образа.

    Отметки нет — возвращается ``unknown`` с причиной, а не пустая строка и не
    угаданное значение. Локальный прогон вне контейнера попадает именно сюда, и
    это нормальное состояние: ``unknown`` объявлено, а не замаскировано.

    Значение вне ``KNOWN_PROFILES`` тоже становится ``unknown``, но с причиной,
    называющей прочитанное: испорченная отметка обязана быть видна, а не молча
    проехать в ответ о версии.
    """
    stamp = _stamp_path(path)
    try:
        raw = stamp.read_text("utf-8")
    except OSError:
        return BuildProfile(UNKNOWN_PROFILE, forced=False, reason="no build stamp", flags_source="")

    fields = _parse_stamp(raw)
    name = fields.get("profile", "").strip()
    reason = fields.get("reason", "").strip()
    flags_source = fields.get("flags_source", "").strip()
    forced = fields.get("forced", "0").strip() not in ("", "0", "false", "no")

    if not name:
        return BuildProfile(
            UNKNOWN_PROFILE,
            forced=False,
            reason="build stamp has no profile",
            flags_source=flags_source,
        )
    if name not in KNOWN_PROFILES:
        return BuildProfile(
            UNKNOWN_PROFILE,
            forced=forced,
            reason=f"unrecognised profile in build stamp: {name!r}",
            flags_source=flags_source,
        )
    return BuildProfile(name, forced=forced, reason=reason, flags_source=flags_source)


# ---------------------------------------------------------------------------
# Гейт по железу (OPS-07)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Check:
    """Одна проверка машины.

    :param fatal: провал останавливает контейнер. Нефатальные провалы всё равно
        печатаются — «не поднимается **молча**» относится к обоим видам.
    """

    name: str
    ok: bool
    detail: str
    fatal: bool

    @property
    def blocking(self) -> bool:
        return self.fatal and not self.ok


def _gib(value: int) -> str:
    return f"{value / _GIB:.2f} GiB"


def total_memory_bytes(
    cgroup_path: Path | str | None = None,
    meminfo_path: Path | str | None = None,
) -> tuple[int | None, str]:
    """Сколько памяти реально доступно процессу — и **откуда** это число.

    Pitfall 8 дословно: ``psutil.virtual_memory().total`` внутри контейнера
    показывает память хоста (или ВМ WSL2), а не лимит cgroup. Гейт зелёный,
    контейнер убивает OOM-killer. Поэтому берётся ``min`` из того, что нашлось,
    и источник возвращается вместе с числом — иначе в логе окажется цифра,
    происхождение которой никто не восстановит.

    ``None`` означает «на этой платформе спросить не у кого» (Windows, macOS).
    Это не ноль: ноль означал бы «памяти нет» и превращал бы отсутствие
    источника в провал гейта.
    """
    cgroup = _path_from(cgroup_path, CGROUP_MEMORY_MAX_ENV, CGROUP_MEMORY_MAX)
    meminfo = _path_from(meminfo_path, PROC_MEMINFO_ENV, PROC_MEMINFO)

    limits: list[tuple[int, str]] = []

    try:
        raw = cgroup.read_text("utf-8").strip()
    except OSError:
        pass
    else:
        # "max" — лимита нет, а не «лимит равен строке max».
        if raw and raw != "max":
            try:
                limits.append((int(raw), f"cgroup v2 {cgroup}"))
            except ValueError:
                pass

    try:
        meminfo_text = meminfo.read_text("utf-8")
    except OSError:
        pass
    else:
        for line in meminfo_text.splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    limits.append((int(parts[1]) * 1024, f"{meminfo} MemTotal"))
                break

    if not limits:
        return None, f"источник недоступен: нет ни {cgroup}, ни {meminfo}"
    return min(limits)


def _load_profile(path: Path) -> dict[str, object]:
    data: dict[str, object] = tomllib.loads(path.read_text("utf-8"))
    return data


def run(
    profile_path: Path | str | None = None,
    *,
    build_stamp_path: Path | str | None = None,
    cgroup_path: Path | str | None = None,
    meminfo_path: Path | str | None = None,
) -> list[Check]:
    """Проверки машины до того, как что-либо поднялось.

    Три проверки, и ни одна не молчит:

    * ``memory`` — **fatal**. Порог берётся из профиля: ``required_bytes``, если
      модель на машине есть, иначе ``minimum_bytes``. Модели в фазе 1 нет, и
      требовать 16 GiB под контур без модели значило бы поставить ложный гейт:
      контур на такой машине демонстрируемо работает (OPS-01).
    * ``delivery_memory`` — не fatal, но **обязательная**: говорит вслух, тянет
      эта машина поставку с моделью или нет. Ровно то, что C-5 требует
      «зафиксировать в поставке заранее, а не обнаружить у заказчика».
    * ``build_profile`` — не fatal: сборка профиль уже выбрала и напечатала
      (OPS-02). Здесь он только повторяется рядом с остальными фактами.
    * ``model`` — не fatal: отсутствие модели в фазе 1 ожидаемо, но обязано быть
      названо, а не подразумеваться (канон ``10 §1``).
    """
    path = Path(profile_path) if profile_path is not None else hardware_profile_path()
    profile = _load_profile(path)

    memory = profile.get("memory", {})
    model = profile.get("model", {})
    assert isinstance(memory, dict) and isinstance(model, dict)

    required = int(memory["required_bytes"])
    minimum = int(memory.get("minimum_bytes", required))
    rationale = " ".join(str(memory.get("rationale", "")).split())
    minimum_rationale = " ".join(str(memory.get("minimum_rationale", "")).split())

    gguf = Path(str(model.get("gguf_path", "")))
    model_present = bool(str(gguf)) and gguf.exists()

    total, source = total_memory_bytes(cgroup_path, meminfo_path)
    checks: list[Check] = []

    threshold = required if model_present else minimum
    threshold_why = rationale if model_present else minimum_rationale

    if total is None:
        # Платформа не отдаёт ни лимита cgroup, ни MemTotal — это Windows или
        # macOS, то есть машина разработчика, а не поставка. Провал объявляется,
        # но не фатален: гейт действует там, где его можно измерить.
        checks.append(
            Check(
                "memory",
                ok=False,
                detail=(
                    f"объём памяти измерить нечем ({source}). "
                    f"Гейт по железу действует в поставке (Linux-контейнер), здесь он "
                    f"неприменим. Требуется {_gib(threshold)}: {threshold_why}"
                ),
                fatal=False,
            )
        )
    else:
        checks.append(
            Check(
                "memory",
                ok=total >= threshold,
                detail=(
                    f"доступно {_gib(total)} ({source}), требуется {_gib(threshold)}"
                    f"{' с моделью' if model_present else ' без модели'}: {threshold_why}"
                ),
                fatal=True,
            )
        )

    # Требование поставки называется ВСЕГДА, даже когда фатальный порог другой.
    if total is None:
        delivery_detail = (
            f"поставка с моделью требует {_gib(required)}; измерить объём этой машины "
            f"нечем ({source}). {rationale}"
        )
        delivery_ok = False
    else:
        delivery_ok = total >= required
        verdict = "хватает" if delivery_ok else "НЕ хватает — модель на этой машине не запустится"
        delivery_detail = (
            f"поставка с моделью требует {_gib(required)}, на этой машине "
            f"{_gib(total)} ({source}) — {verdict}. {rationale}"
        )
    checks.append(Check("delivery_memory", ok=delivery_ok, detail=delivery_detail, fatal=False))

    build = read_build_profile(build_stamp_path)
    checks.append(
        Check(
            "build_profile",
            ok=not build.degraded,
            detail=(
                f"{build.banner}"
                + (f"; флаги прочитаны из {build.flags_source}" if build.flags_source else "")
                + ("; профиль задан явно" if build.forced else "")
            ),
            fatal=False,
        )
    )

    checks.append(
        Check(
            "model",
            ok=model_present,
            detail=(
                f"{gguf} — установлена"
                if model_present
                else (
                    f"{gguf} — модель не установлена; в фазе 1 это ожидаемо, движка ещё нет. "
                    "Порог памяти проверен по объявленному профилю (source: declared), "
                    "а не по фактическому размеру модели"
                )
            ),
            fatal=False,
        )
    )

    return checks


def hardware_profile_path() -> Path:
    """Профиль железа: ``CORECRM_HARDWARE_PROFILE``, иначе путь в образе.

    Один дом порядка на два читателя — гейт железа и ``corecrm weights``: манифест весов
    лежит в том же файле, и второй порядок поиска нашёл бы его в другом месте.
    """
    return _path_from(None, HARDWARE_PROFILE_ENV, HARDWARE_PROFILE)
