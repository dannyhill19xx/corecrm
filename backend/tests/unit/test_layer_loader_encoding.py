"""Кодировка исходников слоя — загрузчик читает их, как Python (``IN-B02``, план ``12.1-24``).

Запрет импортов (``app/layer.py``, ``_layer_trees``) разбирает КАЖДЫЙ ``.py`` дистрибутива
слоя. До плана файл читался ``read_text(encoding="utf-8")``: модуль, сохранённый в cp1251 с
объявлением ``# -*- coding: cp1251 -*-`` (PEP 263), Python импортирует, а загрузчик падал
``UnicodeDecodeError`` и отказывал старту строкой «загрузка точек … прервалась
(UnicodeDecodeError)» — не называя ни файла, ни кодировки. Рабочий слой не стартовал.

Два узла:

* модуль с объявленной кодировкой cp1251 — слой стартует (код 0);
* файл с байтами, которых его кодировка не читает (cp1251 без объявления), — отказ
  строкой, называющей ФАЙЛ и «кодировк…», а не трейсбэком декодера.

Прибор подпроцесса — тот же, что у ``test_layer_loader.py`` (ребёнок-интерпретатор,
дистрибутив во временном каталоге). Байты пишутся поверх текста после установки:
установщик прибора пишет UTF-8.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from tests.unit.test_layer_loader import (
    LOAD_ALL,
    command,
    install,
    layer_with,
    refusal_of,
    run_python,
)

#: Модуль слоя в cp1251 с объявлением кодировки: строка с кириллицей вне ASCII.
LEGACY_CP1251: Final = (
    "# -*- coding: cp1251 -*-\n"
    '"""Подписи слоя, сохранённые редактором в cp1251."""\n\n'
    'LABEL = "Проверить порог"\n'
).encode("cp1251")

#: Те же байты без объявления: ни UTF-8, ни объявленная кодировка их не читают.
UNDECLARED_CP1251: Final = '"""Модуль без объявления."""\n\nLABEL = "Проверить порог"\n'.encode(
    "cp1251"
)


def _layer(root: Path, extra: str, data: bytes, *, imported: bool) -> None:
    """Слой с инструментом и модулем ``extra`` в байтах ``data``.

    ``imported`` — импортирует ли его модуль инструмента: модуль без импорта загрузчик
    видит только по ``RECORD`` (запрет импортов перечисляет ВСЕ модули дистрибутива).
    """
    tools = command("sample.check")
    if imported:
        tools = f"\nfrom sample_layer import {extra} as _labels  # noqa: F401\n" + tools
    layer = layer_with(tools, extra={f"sample_layer/{extra}.py": ""})
    install(root, layer)
    (root / "sample_layer" / f"{extra}.py").write_bytes(data)


def test_a_layer_module_declared_cp1251_starts(tmp_path: Path) -> None:
    """Python импортирует модуль с объявлением PEP 263 — загрузчик обязан тоже."""
    _layer(tmp_path, "legacy", LEGACY_CP1251, imported=True)
    result = run_python(tmp_path, LOAD_ALL)
    assert result.returncode == 0, (
        "слой с модулем в объявленной кодировке cp1251 не стартовал — загрузчик читает "
        f"исходник не так, как Python:\n{result.stderr[-3000:]}"
    )


def test_an_unreadable_layer_module_is_refused_by_a_line_naming_the_file(tmp_path: Path) -> None:
    """Байты, которых не читает ни UTF-8, ни объявление, — отказ строкой с файлом и кодировкой."""
    _layer(tmp_path, "garbled", UNDECLARED_CP1251, imported=False)
    refusal = refusal_of(run_python(tmp_path, LOAD_ALL))
    assert "sample_layer/garbled.py" in refusal, refusal
    assert "кодировк" in refusal, refusal
    assert "UnicodeDecodeError" not in refusal, (
        f"отказ назвал класс исключения декодера, а не файл и кодировку: {refusal}"
    )
