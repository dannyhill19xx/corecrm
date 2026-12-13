"""Генератор фикстуры tool-схем воркера: ``worker/tests/fixtures/tool_schemas.json``.

Воркер не может импортировать ``corecrm`` (import-linter, D-16), а конвейеру
GBNF, порту ``LlmDecisionPort`` и SC1-эвалу схемы agent-команд нужны. Поэтому
схемы едут в тестовое дерево воркера ФАЙЛОМ — данными, не кодом, — той же
golden/contract-дисциплиной, что в фазах 1–3. Дрейф файла от живого реестра —
красный ``backend/tests/boundary/test_tool_schema_fixture.py``: гейт паритета
пересчитывает содержимое функцией :func:`build_fixture_payload` при каждом
quick-прогоне, поэтому провенанс не нуждается в шапке внутри самого JSON —
файл несёт чистый массив схем.

Правило сборки — РОВНО то же, что у ``tool_registry.all_tool_schemas``, но без
БД, и «ровно то же» здесь буквально: обе стороны зовут
``tool_registry.model_facing_commands()`` — одно объявление правила «что
является инструментом агента» (agent-поверхность МИНУС канал вывода, ``K-6``),
отсортированное по имени (стабильный префикс tool-блока, D-16). Схема каждой
команды — ``tool_schema_of(command, ())``.

Пустые ``defs`` — осознанная граница: наполнение свойства ``fields`` кастомными
полями — данные тенанта в рантайме, а не статический контракт; в фикстуре
свойство ``fields`` остаётся в форме команды — закрытым объектом без ключей
тенанта, ровно как у тенанта без кастомных полей.

Запуск: ``cd backend && uv run python scripts/export_tool_schemas.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from corecrm.app.layer import layer_registry
from corecrm.app.tool_registry import model_facing_commands, tool_schema_of

#: Путь от корня репозитория: фикстура живёт у ПОТРЕБИТЕЛЯ (тестовое дерево
#: воркера), а не у производителя — воркер читает файл, которого в его дереве
#: иначе не было бы (та же логика, что у ``frontend/src/lib/openapi.json``).
FIXTURE = (
    Path(__file__).resolve().parents[2] / "worker" / "tests" / "fixtures" / "tool_schemas.json"
)


def build_fixture_payload() -> list[dict[str, Any]]:
    """Схемы agent-команд тем же правилом, что ``all_tool_schemas``, но без БД.

    Чистая функция, вынесенная нарочно: гейт паритета грузит этот модуль
    ``importlib``-ом по пути и пересчитывает фикстуру ЭТИМ ЖЕ кодом — второго
    объявления правила сборки не существует.

    **Правило берётся у :func:`~corecrm.app.tool_registry.model_facing_commands`,
    а не переписывается здесь.** Обещание «РОВНО то же правило» переписанным
    условием не выполняется: у правила два условия, и второе (канал вывода
    агента инструментом не является, ``K-6``) до плана ``05-05`` существовало
    только в ``all_tool_schemas``. Переписанное здесь одно условие из двух
    собрало бы ``agent.propose`` в tool-блок воркера — то есть показало бы
    модели её собственный канал записи.

    **Команды слоя заказчика исключаются ЯВНО, по происхождению** (план ``12-11``):
    фикстура — блок СКЕЛЕТА, тот же, что у тенанта без включённого слоя
    (:func:`~corecrm.app.tool_registry.skeleton_model_facing_commands`). Исключение
    написано здесь словами, а не спрятано в имени функции: генератор читают как
    документ того, что уезжает в дерево воркера, и сборка заказчика со
    слоем обязана выдать ту же фикстуру байт-в-байт. Происхождение берётся через
    :func:`~corecrm.app.layer.layer_registry` — единственный вход, который сам
    загружает слой: прямое чтение словаря в свежем процессе генератора увидело бы
    пустоту и пропустило бы слой в фикстуру.
    """
    layer = layer_registry().origin
    return [
        tool_schema_of(command, ())
        for name, command in model_facing_commands()
        if name not in layer
    ]


def main() -> None:
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    payload = build_fixture_payload()
    # ensure_ascii=False — русские описания команд читаемы глазами; ключи БЕЗ
    # сортировки — порядок свойств внутри схемы уже детерминирован реестром и
    # является частью стабильного префикса, пересортировка его исказила бы.
    # newline="\n" — байт-в-байт одинаковый артефакт на любой ОС: без него
    # Windows пишет CRLF, git нормализует в LF, и «идемпотентность» генератора
    # зависела бы от платформы запуска.
    FIXTURE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"wrote {len(payload)} schemas -> {FIXTURE}")


if __name__ == "__main__":
    main()
