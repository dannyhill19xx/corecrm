"""Пины весов распознавания в профиле железа — один читатель на узлы воркера (план 12.1-20).

С плана ``12.1-20`` пины живут в двух разделах профиля, и у каждой суммы — один дом:

* файлы ВЕТКИ ПОСТАВКИ (``e2e_rnnt`` fp32 и ``silero_vad.onnx``) — в манифесте весов
  ``[weights.gigaam_v3_e2e_rnnt]`` и ``[weights.silero_vad]``: путь от каталога весов, размер,
  sha256;
* файлы ВЕТОК ЗАМЕРА ``09-03`` (int8, CTC, прочие детекторы) — в ``[stt.sha256]``, по имени файла.

Узлы воркера, которым нужен «каждый припиненный файл», читают оба раздела отсюда: второе
собственное чтение разошлось бы с первым на следующем переезде.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Final

#: Записи манифеста весов с файлами распознавания.
STT_ENTRIES: Final = ("gigaam_v3_e2e_rnnt", "silero_vad")


def delivered_stt_files(profile: Mapping[str, Any]) -> dict[str, str]:
    """Путь от каталога весов → sha256 файлов распознавания, которые едут в поставку."""
    section = profile["weights"]
    return {
        str(item["path"]): str(item["sha256"])
        for name in STT_ENTRIES
        for item in section[name]["files"]
    }


def stt_directories(profile: Mapping[str, Any]) -> dict[str, set[str]]:
    """Запись манифеста → каталоги (первое слово пути) её файлов."""
    section = profile["weights"]
    return {
        name: {PurePosixPath(str(item["path"])).parts[0] for item in section[name]["files"]}
        for name in STT_ENTRIES
    }


def stt_pins_by_name(profile: Mapping[str, Any]) -> dict[str, str]:
    """Имя файла → sha256 по ОБОИМ разделам: ветки замера и ветка поставки."""
    pins = {str(name): str(digest) for name, digest in profile["stt"]["sha256"].items()}
    for path, digest in delivered_stt_files(profile).items():
        name = PurePosixPath(path).name
        assert name not in pins, f"{name}: сумма в двух домах — [stt.sha256] и манифест"
        pins[name] = digest
    return pins
