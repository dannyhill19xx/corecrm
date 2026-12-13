"""Этапы задач тестового контура — так же, как у контура продукта после ревизии ``0055``.

**Зачем помощник.** Общие фикстуры кладут контур СЫРОЙ вставкой владельцем ПОСЛЕ миграций
(``tests/integration/test_auth.py::_lay_contour``), и засев ревизии ``0055`` такой контур не
видит: ревизия засевает тех, кто жил до неё. А контур продукта после ``0055`` этапы имеет
ВСЕГДА — живым их кладёт ревизия, новым (план ``12.2-05``) онбординг. Без этапов
``task.create`` отвечает ``NO_WORKING_STAGE``, ``task.close`` — ``NO_FINAL_STAGE``, а сырая
вставка задачи без ``stage_id``/``rank`` падает на ``not null``: полоса краснела бы десятками
узлов «не о том» (``12.2-PATTERNS.md`` § 0, факт 1).

**Форма — ``test_stage_commands.seed_pipeline``/``seed_stages``:** строки этапов кладёт
владелец мимо шины, потому что предмет узлов — не команды этапов, а то, что на этапах живёт.
Имена — ``DEFAULT_TASK_STAGE_NAMES`` (дом — сервер), позиции ``1..4``, последний финальный.

**Обратная сторона засева ревизии — уборка.** Узел, который кладёт контур НИЖЕ ``0055`` и
поднимает базу до ``head``, получает этому контуру четыре этапа от самой ревизии: она
засевает каждый живой контур кластера. Уборка «права → роли → строка реестра» руками тогда
падает на внешнем ключе ``app.task_stage``. :func:`forget_task_stages` снимает их перед
строкой реестра; на базе ниже ``0055`` таблицы нет, и помощник молчит.
"""

from __future__ import annotations

import ast
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Final

import psycopg
from psycopg.rows import TupleRow

from corecrm.app.tasks.rank import rank_top
from corecrm.app.tasks.stages import DEFAULT_TASK_STAGE_NAMES

__all__ = [
    "TASK_BOARD_REVISION_FILE",
    "TaskStages",
    "forget_task_stages",
    "seed_task_stages",
    "task_board_literal",
    "task_stages_of",
    "top_of",
]

#: Файл ревизии доски задач. Его литералы — второй дом трёх фактов, первый у которых в
#: приложении: имена этапов по умолчанию (``app/tasks/stages.DEFAULT_TASK_STAGE_NAMES``) и имена
#: двух отказов рубежа (``action_revert._TASK_STAGE_CONSTRAINTS``). Миграция приложение не
#: импортирует, приложение — миграцию; равенство держат узлы, читающие ЭТОТ файл.
TASK_BOARD_REVISION_FILE: Final[Path] = (
    Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0055_task_board.py"
)


def task_board_literal(name: str) -> object:
    """Литерал шапки ревизии ``0055`` — разбором текста, без исполнения модуля.

    Разбор, а не импорт: каталог ``versions`` — не пакет, модуль ревизии исполняет Alembic по
    пути файла, и узлу нужна ровно буква шапки, а не исполненный модуль. Константы нет —
    громкий отказ, а не пустое значение, с которым равенство сошлось бы вакуумно.
    """
    tree = ast.parse(TASK_BOARD_REVISION_FILE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            return ast.literal_eval(node.value)
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and node.value is not None
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"в шапке ревизии {TASK_BOARD_REVISION_FILE.name} нет константы {name}")


@dataclass(frozen=True, slots=True)
class TaskStages:
    """Живые этапы задач контура: имя → идентификатор, плюс первый рабочий и финальный."""

    by_name: dict[str, uuid.UUID]
    first_working: uuid.UUID
    final: uuid.UUID

    def for_task(self, *, closed: bool) -> uuid.UUID:
        """Этап, на котором задача обязана стоять: закрытая — финальный, открытая — первый."""
        return self.final if closed else self.first_working


def task_stages_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> TaskStages:
    """Прочесть живые этапы контура владельцем. Этапов нет — громкий отказ, а не пустота."""
    rows = conn.execute(
        "select id, name, is_final from app.task_stage"
        " where tenant_id = %s and archived_at is null order by position, id",
        (tenant_id,),
    ).fetchall()
    working = [uuid.UUID(str(row[0])) for row in rows if not row[2]]
    finals = [uuid.UUID(str(row[0])) for row in rows if row[2]]
    assert working and len(finals) == 1, (
        f"у контура {tenant_id} нет этапов задач (рабочих {len(working)}, финальных "
        f"{len(finals)}): контур положен мимо seed_task_stages"
    )
    return TaskStages(
        by_name={str(row[1]): uuid.UUID(str(row[0])) for row in rows},
        first_working=working[0],
        final=finals[0],
    )


def seed_task_stages(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> TaskStages:
    """Положить контуру четыре этапа по умолчанию — или вернуть те, что уже есть.

    «Уже есть» — законный исход, а не дефект: контур, живший при подъёме базы через ``0055``,
    этапы получил от ревизии, и второй набор упёрся бы в уникальность позиции.
    """
    exists = conn.execute(
        "select 1 from app.task_stage where tenant_id = %s limit 1", (tenant_id,)
    ).fetchone()
    if exists is None:
        last = len(DEFAULT_TASK_STAGE_NAMES)
        for position, name in enumerate(DEFAULT_TASK_STAGE_NAMES, start=1):
            conn.execute(
                "insert into app.task_stage (id, tenant_id, name, position, is_final)"
                " values (%s, %s, %s, %s, %s)",
                (uuid.uuid4(), tenant_id, name, position, position == last),
            )
    return task_stages_of(conn, tenant_id)


def top_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, stage_id: uuid.UUID
) -> Decimal:
    """Ранг «в начало этапа» для сырой вставки — тем же правилом, что у команд."""
    row = conn.execute(
        "select min(rank) from app.task where tenant_id = %s and stage_id = %s",
        (tenant_id, stage_id),
    ).fetchone()
    return rank_top(None if row is None else row[0])


def forget_task_stages(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Снять этапы контура перед его строкой реестра. Ниже ``0055`` таблицы нет — молча.

    Задачи контура к этому моменту обязаны быть сняты: этап держит внешний ключ задачи, и
    помощник не прячет задачу, оставленную узлом, — он падает так же громко, как упал бы
    без него.
    """
    present = conn.execute("select to_regclass('app.task_stage') is not null").fetchone()
    if present is not None and present[0]:
        conn.execute("delete from app.task_stage where tenant_id = %s", (tenant_id,))
