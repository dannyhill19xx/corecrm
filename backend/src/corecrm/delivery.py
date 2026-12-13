"""Файлы поставки: где лежат ревизии Alembic и ``alembic.ini``. Один дом пути.

Каталог ревизий и ``alembic.ini`` живут в дереве рядом с пакетом
(``backend/migrations``, ``backend/alembic.ini``), а колесо кладёт их ВНУТРЬ пакета —
``corecrm/_delivery/...`` (``[tool.hatch.build.targets.wheel.force-include]`` в
``backend/pyproject.toml``). Отсюда три режима, и резолвер обязан уметь все три:

1. **Переменная** ``CORECRM_MIGRATIONS_PATH`` — каталог ревизий, названный явно;
   корень поставки — его родитель (там ищется ``alembic.ini``).
2. **Колесо** — рядом с этим модулем есть ``_delivery/migrations``.
3. **Дерево разработки и editable-установка** — корень ``backend/``, два уровня
   над пакетом. ``force-include`` к editable-установке не применяется (документация
   hatch об этом молчит — ``12-RESEARCH.md`` A1), поэтому ветка дерева нужна; если
   однажды применится, ветка колеса найдёт файлы раньше, и ответ останется верным.

**Почему путь вычисляет ОДИН модуль.** До плана ``12-04`` его вычисляли двое — ``cli``
от ``parents[2]`` и отчёт разбора от ``parents[4]``, — и оба были верны ровно в дереве
разработки. Из ``site-packages`` оба пути вели в никуда, и ни один узел дерева этого
не видел. Перепись ``tests/boundary/test_version_home.py`` держит правило: путь к
файлам поставки от ``__file__`` вычисляет только этот модуль.

**Отсутствие — громкий отказ** (:class:`DeliveryFilesMissing`) с обоими адресами.
Путь в никуда отказал бы позже и чужими словами: Alembic — «Path doesn't exist»,
отчёт разбора — «не найдена ревизия 0028». Ни один из этих текстов не говорит, что
сломана УСТАНОВКА.

Модуль вне стопки слоёв (``exhaustive_ignores`` контракта 1): его читают и точка
входа ``cli``, и слой ``app`` (``app/documents/report.py``). Поэтому только stdlib.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

__all__ = [
    "MIGRATIONS_PATH_ENV",
    "DeliveryFilesMissing",
    "alembic_ini",
    "delivery_root",
    "migrations_dir",
]

#: Переменная, называющая каталог ревизий явно. Существовала до резолвера
#: (``cli.migrations_path``) — имя и смысл сохранены.
MIGRATIONS_PATH_ENV: Final = "CORECRM_MIGRATIONS_PATH"

#: Каталог файлов поставки внутри пакета — назначение ``force-include``.
PACKAGED_DIR: Final = "_delivery"

_PACKAGE_DIR: Final = Path(__file__).resolve().parent


class DeliveryFilesMissing(RuntimeError):
    """Файлов поставки нет ни там, где их кладёт колесо, ни в дереве разработки."""


def _override() -> Path | None:
    raw = os.environ.get(MIGRATIONS_PATH_ENV, "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_dir():
        raise DeliveryFilesMissing(
            f"{MIGRATIONS_PATH_ENV}={raw}: каталога ревизий по этому пути нет. "
            "Переменная называет каталог migrations целиком; без неё ревизии "
            "ищутся в колесе и в дереве разработки"
        )
    return path


def delivery_root(package_dir: Path | None = None) -> Path:
    """Корень файлов поставки: в нём лежат ``migrations/`` и ``alembic.ini``.

    ``package_dir`` — каталог пакета ``corecrm``; по умолчанию — каталог этого
    модуля. Параметр существует для узла, подсаживающего раскладку колеса во
    временный каталог: установка в чистое venv — медленный гейт плана ``12-05``.
    """
    override = _override()
    if override is not None:
        return override.parent
    here = package_dir if package_dir is not None else _PACKAGE_DIR
    packaged = here / PACKAGED_DIR
    if (packaged / "migrations").is_dir():
        return packaged
    tree = here.parents[1]
    if (tree / "migrations").is_dir():
        return tree
    raise DeliveryFilesMissing(
        "файлов поставки (migrations, alembic.ini) нет: ни в колесе "
        f"({packaged}), ни в дереве разработки ({tree}). Колесо собрано без "
        "force-include либо установка повреждена"
    )


def migrations_dir(package_dir: Path | None = None) -> Path:
    """Каталог ревизий Alembic (``script_location``)."""
    override = _override()
    if override is not None:
        return override
    return delivery_root(package_dir) / "migrations"


def alembic_ini(package_dir: Path | None = None) -> Path:
    """``alembic.ini`` поставки: конфигурация логов и шаблон имени ревизии.

    **Наличие проверяется здесь** (``IN-D01``, план ``12.1-24``): с переменной ini ищется
    в родителе каталога ревизий, в колесе — рядом с ``_delivery/migrations``, и без
    проверки его отсутствие роняло ``corecrm migrate`` в ``logging.config.fileConfig``
    чужими словами (``FileNotFoundError: … doesn't exist``).

    :raises DeliveryFilesMissing: файла нет — с путём, где он искался.
    """
    path = delivery_root(package_dir) / "alembic.ini"
    if not path.is_file():
        named = (
            f" ({MIGRATIONS_PATH_ENV} ищет его в родителе каталога ревизий)" if _override() else ""
        )
        raise DeliveryFilesMissing(
            f"alembic.ini поставки нет: {path}{named}. Рядом с каталогом migrations обязан "
            "лежать alembic.ini — колесо собрано без force-include либо копия поставки неполна"
        )
    return path
