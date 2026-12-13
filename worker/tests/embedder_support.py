"""Каталог весов эмбеддера для прогона воркера (план ``12.1-20``, критерий 7 § Phase 12.1).

С плана ``12.1-20`` продукт берёт эмбеддер ТОЛЬКО из каталога весов (``CORECRM_EMBEDDER_DIR``,
``fastembed`` ``specific_model_path``) и без него отказывает строкой «нет весов эмбеддера». До
плана прогон воркера опирался на то, что ``fastembed`` сам найдёт или скачает веса в свой кэш.
Теперь каталог называется явно, в одном месте, по порядку:

1. ``CORECRM_EMBEDDER_DIR`` — та же переменная, что у продукта;
2. ``$CORECRM_MODELS_DIR/user2-base`` — раскладка каталога весов поставки (манифест
   ``[weights.user2_base]``), та, что видит воркер контура в ``/models``;
3. снимок того же HF-репозитория в кэше ``fastembed`` этой машины — корень снимка той ревизии, на
   которую смотрит ``refs/main`` (соглашение кэша — ``fastembed.common.utils.define_cache_dir``:
   ``FASTEMBED_CACHE_PATH``, иначе ``<tmp>/fastembed_cache``). Это файлы, которые прогон и раньше
   читал оттуда же; загрузки нет ни в одном пути.

Ничего не нашлось — ``None``, и узлы эмбеддера краснеют строкой продукта: веса кладутся заранее.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Final

#: Переменная продукта (``corecrm_worker.embedder.EMBEDDER_DIR_ENV``) — литералом: модуль
#: поддержки импортируется до продукта (``pytest_configure``), а узел сверяет оба имени.
EMBEDDER_DIR_ENV: Final = "CORECRM_EMBEDDER_DIR"

#: Каталог весов, объявленный окружением (``tests/conftest.py::MODELS_DIR_ENV``).
MODELS_DIR_ENV: Final = "CORECRM_MODELS_DIR"

#: Подкаталог эмбеддера в каталоге весов — первое слово путей ``[weights.user2_base]``.
EMBEDDER_SUBDIR: Final = "user2-base"

#: Каталог репозитория модели в кэше ``fastembed`` (раскладка кэша Hugging Face Hub).
_HF_CACHE_ENTRY: Final = "models--deepvk--USER2-base"


def _cached_snapshot(env: Mapping[str, str]) -> Path | None:
    cache = Path(env.get("FASTEMBED_CACHE_PATH") or Path(tempfile.gettempdir()) / "fastembed_cache")
    entry = cache / _HF_CACHE_ENTRY
    try:
        revision = (entry / "refs" / "main").read_text("utf-8").strip()
    except OSError:
        return None
    snapshot = entry / "snapshots" / revision
    return snapshot if revision and snapshot.is_dir() else None


def embedder_dir_for_the_run(env: Mapping[str, str] | None = None) -> Path | None:
    """Каталог весов эмбеддера по порядку модуля; ``None`` — не нашлось нигде."""
    source = os.environ if env is None else env
    named = source.get(EMBEDDER_DIR_ENV, "").strip()
    if named:
        return Path(named)
    models = source.get(MODELS_DIR_ENV, "").strip()
    if models and (Path(models) / EMBEDDER_SUBDIR).is_dir():
        return Path(models) / EMBEDDER_SUBDIR
    return _cached_snapshot(source)
