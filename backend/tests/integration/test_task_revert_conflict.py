"""Конфликт отката по задаче: «что там сейчас» — ИМЕНЕМ этапа, без ранга (задача Б, ``12.2-08``).

**Предмет — ответ API, а не диалог.** Экран 5 (``RevertConflictDialog``) печатает
``value_now`` КАК ЕСТЬ: строку — строкой, прочее — ``JSON.stringify``. Образ переноса задачи
несёт ``rank`` (число порядка) и ``stage_id`` (uuid), и до этого плана конфликт отката
переноса печатал «Порядок в этапе: 3.5» и идентификатор этапа (PATTERNS § 0, факт 6). Подпись
поля — дело клиента, а ЗНАЧЕНИЕ разрешает сервер: ``revert_conflict._CONFLICTS_SQL`` отдаёт
для ``app.task`` ключ ``stage_id`` именем этапа (``app.task_stage`` по ``(tenant_id, id)``
строки изменения) и опускает ``rank`` целиком; колонка остаётся в ``overlapping_cols`` —
человек видит, ЧТО затрёт откат, без числа, которое ему ничего не говорит.

Что здесь доказано:

* два переноса задачи двумя людьми, откат первого — конфликт по ``{rank, stage_id}``;
  ``value_now`` — имя этапа второго переноса, ``rank`` в нём нет, ни одного uuid и ни одного
  числа (T-12.2-08-01);
* этап, убранный в архив ПОСЛЕ чужого переноса, разрешается именем — строки этапов не
  удаляются, а конфликт может прийти через месяц;
* момент закрытия остаётся моментом (строка ISO): дату словами печатает клиент тем же
  форматтером, что мету задачи; этап финального рубежа — именем;
* конфликт по СДЕЛКЕ не тронут: ``stage_id`` сделки по-прежнему идентификатор — это остаток
  ``10-10`` п. 2, записанный как ``D-12.2-09`` (план называл его ``D-12.2-01``).

Ответ читается ровно так, как его видит браузер: ``POST /api/actions/{id}/revert`` → 409 и
JSON-тело (``test_revert.test_conflict_dialog_payload`` — та же форма). Действия-предмет
делает шина двумя РАЗНЫМИ людьми: конфликт определяется журналом, а не автором, но диалог
называет автора, и узел обязан видеть именно чужую правку.

Только testcontainers (``slow``): узлы кладут и снимают домен контура.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.actions import CONFLICT_CODE
from corecrm.app.bus import CommandBus
from corecrm.app.commands.task_close import CloseTask
from corecrm.app.commands.task_stage_archive import ArchiveTaskStage
from corecrm.domain.ids import ClientId
from tests.integration import (
    test_agent_shadow,
    test_auth,
    test_bus,
    test_revert,
    test_task_move_stage,
)
from tests.integration.test_deal_commands import a_deal
from tests.integration.test_deal_move_stage import move_deal
from tests.integration.test_stage_commands import pipelines
from tests.task_stage_support import task_stages_of

__all__ = ["pipelines"]

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

a_client = test_task_move_stage.a_client
create_task = test_task_move_stage.create_task
place = test_task_move_stage.place
move = test_task_move_stage.move
where = test_task_move_stage.where
broken = test_task_move_stage.broken

pytestmark = [pytest.mark.slow, pytest.mark.db]

TASK_MOVE = "task:move"
TASK_CLOSE = "task:close"
STAGE_ARCHIVE = "task_stage:archive"

#: Идентификатор где угодно в строке — так он выглядел бы в ячейке диалога.
UUID_SHAPE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

#: Десятичное число целиком — так в ячейке выглядел бы ранг, пришедший строкой.
NUMBER_SHAPE = re.compile(r"-?\d+(?:\.\d+)?")


async def conflicts_of(http: AsyncClient, contour: Contour, action_id: int) -> list[dict[str, Any]]:
    """Откат действия администратором по HTTP — тело 409, как его получает браузер."""
    await login(http, contour.admin)
    refused = await test_revert.revert(http, action_id)
    assert refused.status_code == 409, f"откат прошёл или отказал не конфликтом: {refused.text}"
    assert refused.headers["X-Error-Code"] == CONFLICT_CODE
    conflicts: list[dict[str, Any]] = refused.json()["conflicts"]
    return conflicts


def of_table(conflicts: list[dict[str, Any]], table: str) -> list[dict[str, Any]]:
    return [conflict for conflict in conflicts if conflict["table_name"] == table]


def raw_leaks(value_now: dict[str, Any]) -> list[tuple[str, Any]]:
    """Значения, которые человек увидел бы как машинные: число или uuid."""
    leaks: list[tuple[str, Any]] = []
    for key, value in value_now.items():
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            leaks.append((key, value))
        elif isinstance(value, str) and (UUID_SHAPE.search(value) or NUMBER_SHAPE.fullmatch(value)):
            leaks.append((key, value))
    return leaks


async def test_a_task_move_conflict_names_the_stage_and_carries_no_rank(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Человек A: «Новая → В работе»; человек B: «В работе → На проверке»; откат A — конфликт.

    Ранг меняется в КАЖДОМ действии, иначе образ его не несёт и узел зелен на ответе с рангом
    (урок пробы P1 плана ``12.2-06``): задача стоит в «Новой» рангом 5, «В работе» пуста (верх —
    0), в «На проверке» уже есть задача рангом 3 (верх — 2).
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    working = stages.by_name["В работе"]
    review = stages.by_name["На проверке"]
    task = await create_task(bus, domain, mine, owner)
    neighbour = await create_task(bus, domain, mine, owner, title="уже на проверке")
    place(owner, task, stages.first_working, 5)
    place(owner, neighbour, review, 3)

    person_a = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE)
    person_b = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, TASK_MOVE)
    first = await move(bus, person_a, mine, task, working)
    await move(bus, person_b, mine, task, review)
    assert where(owner, task)[:2] == (review, 2), "ранг второго переноса не сдвинулся"

    found = of_table(await conflicts_of(client, domain, first), "app.task")
    assert len(found) == 1, f"ждали один конфликт по задаче: {found}"
    conflict = found[0]
    assert conflict["row_id"] == str(task)
    assert conflict["actor_kind"] == "human"
    assert {"stage_id", "rank"} <= set(conflict["overlapping_cols"]), conflict
    value_now = conflict["value_now"]
    assert value_now.get("stage_id") == "На проверке", (
        f"этап «сейчас» приехал не именем: {value_now}"
    )
    assert "rank" not in value_now, f"ранг вышел наружу через конфликт отката: {value_now}"
    assert not raw_leaks(value_now), (
        f"«что там сейчас» несёт машинные значения: {raw_leaks(value_now)} в {value_now}"
    )
    assert broken(owner, domain.tenant_id) == 0


async def test_a_stage_archived_after_the_move_still_resolves_by_name(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Этап второго переноса убран в архив — его имя всё равно разрешается.

    Уборка переносит задачу на приёмник — это ТРЕТЬЕ действие над строкой и второй конфликт.
    Оба приезжают именами по порядку журнала: убранный «На проверке», потом приёмник.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    working = stages.by_name["В работе"]
    review = stages.by_name["На проверке"]
    task = await create_task(bus, domain, mine, owner)

    person_a = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE)
    person_b = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, TASK_MOVE)
    first = await move(bus, person_a, mine, task, working)
    await move(bus, person_b, mine, task, review)
    admin = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, STAGE_ARCHIVE)
    archived = await bus.execute(
        ArchiveTaskStage(stage_id=review, move_tasks_to=working),
        admin,
        idempotency_key=f"task-stage-archive-{uuid.uuid4()}",
    )
    assert archived.outcome == "ok", f"уборка этапа не прошла: {archived}"
    gone = owner.execute(
        "select archived_at is not null from app.task_stage where id = %s", (review,)
    ).fetchone()
    assert gone == (True,), "этап не убран — узел проверяет не то"

    found = of_table(await conflicts_of(client, domain, first), "app.task")
    names = [conflict["value_now"].get("stage_id") for conflict in found]
    assert names == ["На проверке", "В работе"], (
        f"этапы «сейчас» приехали не именами (убранный — первым): {[c['value_now'] for c in found]}"
    )
    for conflict in found:
        assert "rank" not in conflict["value_now"], conflict["value_now"]
        assert not raw_leaks(conflict["value_now"]), conflict["value_now"]


async def test_a_close_conflict_keeps_the_moment_and_names_the_final_stage(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """A открыл закрытую задачу переносом, B закрыл её снова — откат A затрёт закрытие B.

    ``closed_at`` в ``value_now`` — МОМЕНТ (строка ISO), а не слово: дату словами печатает
    клиент (``formatDate``, тот же форматтер, что мета задачи). Этап — именем финального.
    """
    bus = CommandBus(database)
    mine = a_client(owner, domain, responsible=domain.manager.user_id)
    stages = task_stages_of(owner, domain.tenant_id)
    working = stages.by_name["В работе"]
    final_name = next(name for name, sid in stages.by_name.items() if sid == stages.final)
    task = await create_task(bus, domain, mine, owner)

    closer = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_MOVE, TASK_CLOSE)
    await move(bus, closer, mine, task, stages.final)
    reopening = await move(bus, closer, mine, task, working)
    person_b = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, TASK_CLOSE)
    closed = await bus.execute(
        CloseTask(client_id=ClientId(mine), task_id=task),
        person_b,
        idempotency_key=f"close-{uuid.uuid4()}",
    )
    assert closed.outcome == "ok", f"закрытие не прошло: {closed}"

    found = of_table(await conflicts_of(client, domain, reopening), "app.task")
    assert len(found) == 1, found
    value_now = found[0]["value_now"]
    assert {"closed_at", "stage_id"} <= set(found[0]["overlapping_cols"]), found[0]
    assert value_now.get("stage_id") == final_name, value_now
    moment = value_now.get("closed_at")
    assert isinstance(moment, str) and datetime.fromisoformat(moment), (
        f"момент закрытия приехал не моментом: {value_now}"
    )
    assert "rank" not in value_now, value_now
    assert broken(owner, domain.tenant_id) == 0


async def test_a_deal_move_conflict_is_left_as_it_was(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сторож границы: конфликт по СДЕЛКЕ печатает ``stage_id`` идентификатором, как до плана.

    Разрешение имён — только для ``app.task``. Сделки — остаток ``10-10`` п. 2 (``D-12.2-09``):
    та же механика сменила бы Экран 5 фазы 10, и CONTEXT 12.2 выносит её за границу фазы.
    Узел зелен ДО правки и после неё; покраснеет, если правка задачи заденет сделку.
    """
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    first = await move_deal(client, client_id, deal_id, stages["Переговоры"], span_id=None)
    assert first.status_code == 200, first.text
    later = await move_deal(client, client_id, deal_id, stages["Договор"], span_id=None)
    assert later.status_code == 200, later.text

    found = of_table(
        await conflicts_of(client, pipelines, int(first.json()["action_id"])), "app.deal"
    )
    assert len(found) == 1, found
    assert found[0]["value_now"]["stage_id"] == str(stages["Договор"]), found[0]["value_now"]
