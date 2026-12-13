"""TASK-05, состав этапов задач: команды ``task_stage.init|create|rename|reorder|archive``.

Этапы задач — конфигурация контура, как воронка сделок (решения B1, B2 ``12.2-CONTEXT``):
состав меняет только администратор, одной командой шины на одно нажатие, с журналом
действий. Финальный этап ровно один и всегда последний: его нельзя сдвинуть и убрать, только
переименовать; последний рабочий этап не убирается; этап с задачами уходит только с рабочим
приёмником. Форма файла — ``test_stage_commands.py`` и ``test_stage_archive.py`` (их
фикстуры и помощники берутся ИМПОРТОМ, а не копией).

**Все узлы идут через настоящее ASGI-приложение и настоящий PostgreSQL.** Свойства, ради
которых команды так устроены, лежат в базе: отложенная уникальность позиции, частичная
уникальность имени среди живых, единственность финального этапа, before-образы
``audit.change_log``, отсутствие ``delete`` у прикладной роли.

**Контур узлов уже несёт четыре этапа по умолчанию** — их кладёт общая фикстура
(``test_auth._lay_contour`` → ``seed_task_stages``), как контуру продукта их кладёт ревизия
``0055`` или онбординг: «Новая · В работе · На проверке · Готово», позиции ``1..4``, последний
финальный. Узлы ``task_stage.init`` снимают их владельцем перед прогоном.

**Откат проверяется существующим механизмом** — :func:`apply_reverse_diff` напрямую, в одной
транзакции владельца (довод ``test_stage_commands.revert_in_one_transaction``): HTTP-путь
``action.revert`` отказывает всякому субъекту, кроме клиента, и это названное ограничение.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.app.authz import Forbidden
from corecrm.app.bus import CommandBus, CommandRejected, SubjectNotFound
from corecrm.app.commands import load_all
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.task_stage_archive import (
    FINAL_NOT_ARCHIVABLE,
    RECEIVER_INVALID,
    RECEIVER_IS_FINAL,
    RECEIVER_REQUIRED,
    ArchiveTaskStage,
)
from corecrm.app.commands.task_stage_create import CreateTaskStage
from corecrm.app.commands.task_stage_init import (
    FOREIGN_CONTOUR,
    STAGE_NAMES_REPEAT,
    STAGES_EXIST,
    TOO_FEW_STAGES,
    InitTaskStages,
)
from corecrm.app.commands.task_stage_rename import RenameTaskStage
from corecrm.app.commands.task_stage_reorder import ReorderTaskStage
from corecrm.app.defaults import capabilities_of
from corecrm.app.tasks.stages import (
    ALREADY_ARCHIVED,
    ALREADY_AT_THE_EDGE,
    DEFAULT_TASK_STAGE_NAMES,
    FINAL_STAGE_FIXED,
    LAST_WORKING_STAGE,
    NAME_TAKEN,
    NOT_BELOW_FINAL,
    STAGE_NOT_FOUND,
    TASK_STAGE_NAME_EMPTY,
    TASK_STAGE_NAME_TOO_LONG,
)
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.conftest import APP_ROLE
from tests.integration import test_agent_shadow, test_auth, test_bus, test_stage_commands
from tests.task_stage_support import forget_task_stages, task_stages_of

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
neighbour = test_auth.neighbour

domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send

database = test_agent_shadow.database
revert_in_one_transaction = test_stage_commands.revert_in_one_transaction
action_rows = test_stage_commands.action_rows

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Команды состава этапов — по имени реестра, с объявленным классом и правом. Словарь, а не
#: список в каждом узле: второй список разошёлся бы с первым на первой правке.
TASK_STAGE_COMMANDS: Final[dict[str, tuple[str, str]]] = {
    "task_stage.init": ("irreversible", "task_stage:create"),
    "task_stage.create": ("compensatable", "task_stage:create"),
    "task_stage.rename": ("reversible", "task_stage:rename"),
    "task_stage.reorder": ("reversible", "task_stage:reorder"),
    "task_stage.archive": ("reversible", "task_stage:archive"),
}

#: Этапы контура по умолчанию — «(название, позиция, финальный)»: то, что кладёт фикстура.
DEFAULT_SET: Final[list[tuple[str, int, bool]]] = [
    (name, position, position == len(DEFAULT_TASK_STAGE_NAMES))
    for position, name in enumerate(DEFAULT_TASK_STAGE_NAMES, start=1)
]


# ---------------------------------------------------------------------------
# Чтение состава владельцем и путь записи
# ---------------------------------------------------------------------------


def live_stages(
    conn: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[str, int, bool]]:
    """Живые этапы контура — «(название, позиция, финальный)» по возрастанию позиции."""
    return [
        (str(row[0]), int(row[1]), bool(row[2]))
        for row in conn.execute(
            "select name, position, is_final from app.task_stage"
            " where tenant_id = %s and archived_at is null order by position",
            (contour.tenant_id,),
        )
    ]


def stage_id_of(conn: psycopg.Connection[TupleRow], contour: Contour, name: str) -> uuid.UUID:
    """Идентификатор ЖИВОГО этапа по названию."""
    return task_stages_of(conn, contour.tenant_id).by_name[name]


def feed_rows(conn: psycopg.Connection[TupleRow], contour: Contour) -> int:
    """Строк ленты клиента у контура: у команд состава их нет — субъект не клиент."""
    row = conn.execute(
        "select count(*) from public.history_event where tenant_id = %s", (contour.tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


def images_of(conn: psycopg.Connection[TupleRow], action_id: int) -> list[tuple[str, str]]:
    """Образы ``audit.change_log`` одного действия — «(таблица, операция)» по порядку."""
    return [
        (str(row[0]), str(row[1]))
        for row in conn.execute(
            "select table_name, op from audit.change_log where action_id = %s order by id",
            (action_id,),
        )
    ]


async def init_stages(http: AsyncClient, contour_id: uuid.UUID, names: list[str]) -> Any:
    """Завести состав этапов целиком. Ключ идемпотентности обязателен."""
    return await send(
        http,
        "task_stage.init",
        {"contour_id": str(contour_id), "names": names},
        key=f"task-stage-init-{uuid.uuid4()}",
    )


async def create_stage(http: AsyncClient, name: str, *, stage_id: uuid.UUID | None = None) -> Any:
    """Завести этап через единственный путь записи."""
    return await send(
        http,
        "task_stage.create",
        {"stage_id": str(stage_id or uuid.uuid4()), "name": name},
        key=f"task-stage-create-{uuid.uuid4()}",
    )


async def rename_stage(http: AsyncClient, stage_id: uuid.UUID, name: str) -> Any:
    """Переименовать этап через единственный путь записи."""
    return await send(
        http,
        "task_stage.rename",
        {"stage_id": str(stage_id), "name": name},
        key=f"task-stage-rename-{uuid.uuid4()}",
    )


def admin_actor(contour: Contour) -> Actor:
    """Администратор контура как актор шины — для узлов, читающих текст исключения."""
    return Actor(
        kind="human",
        id=UserId(contour.admin.user_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=capabilities_of(Role.ADMIN),
    )


@contextmanager
def as_app(migrated_db: str, tenant_id: uuid.UUID) -> Iterator[psycopg.Connection[TupleRow]]:
    """Транзакция РОЛЬЮ ПРИЛОЖЕНИЯ с тенантом контура — всегда откатываемая.

    ``set local role`` в транзакции владельца (форма ``test_task_stage_invariant._as_app``):
    RLS и гранты — роли приложения, а проба срывом может снять индекс в этой же транзакции и
    вернуть его откатом (DDL в Postgres транзакционен). Роль сессии утверждается.
    """
    with psycopg.connect(migrated_db) as conn:
        try:
            conn.execute(f"set local role {APP_ROLE}")
            conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            role = conn.execute("select current_user").fetchone()
            assert role is not None and str(role[0]) == APP_ROLE, f"роль сессии: {role}"
            yield conn
        finally:
            conn.rollback()


# ---------------------------------------------------------------------------
# Декларации — ни одной агентской поверхности, ни одного права у агента
# ---------------------------------------------------------------------------


def test_the_commands_have_no_agent_surface_and_declare_their_class() -> None:
    """``surfaces == {"api"}`` у каждой; класс обратимости и право объявлены и НЕ одни на всех.

    Множество берётся ИЗ РЕЕСТРА (``load_all``). Ровно ``{"api"}``, а не «``agent`` не
    входит»: поверхность, приехавшая третьей, не должна проходить молча. Агент, умеющий завести
    или убрать этап, умеет переписать доску задач целиком (довод ``stage.create``).
    """
    registry = load_all()
    missing = sorted(set(TASK_STAGE_COMMANDS) - set(registry))
    assert not missing, f"команд нет в реестре: {missing}"

    surfaces = {name: registry[name].Meta.surfaces for name in TASK_STAGE_COMMANDS}
    assert surfaces == dict.fromkeys(TASK_STAGE_COMMANDS, frozenset({"api"})), surfaces

    declared = {
        name: (str(registry[name].Meta.reversibility), registry[name].Meta.capability)
        for name in TASK_STAGE_COMMANDS
    }
    assert declared == TASK_STAGE_COMMANDS, declared
    assert all(registry[name].Meta.idempotency == "required" for name in TASK_STAGE_COMMANDS)
    assert all(registry[name].Meta.authorize is None for name in TASK_STAGE_COMMANDS), (
        "право команд состава сводится к capability целиком: настройка контура, у неё нет "
        "ответственного и дерева подчинения"
    )


def test_the_agent_role_carries_no_task_stage_right() -> None:
    """Вторая половина рубежа T-12.2-03-01: права ``task_stage:*`` у роли агента нет.

    Поверхность и право — два независимых замка: снятый один не должен открывать дверь.
    """
    agent = {str(right) for right in capabilities_of(Role.AGENT)}
    needed = {right for _class, right in TASK_STAGE_COMMANDS.values()}
    assert not agent & needed, f"роль агента несёт право состава этапов: {sorted(agent & needed)}"
    assert not {right for right in agent if right.startswith("task_stage:")}


async def test_an_agent_actor_is_refused_by_the_right_before_any_write(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Актор-агент с правами роли агента — ``Forbidden`` ДО транзакции, состав не тронут.

    Проверка права стоит в шине раньше ``begin_action``: строки журнала от попытки не
    остаётся, и узел это утверждает счётом.
    """
    agent = Actor(
        kind="agent",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(domain.tenant_id),
        capabilities=capabilities_of(Role.AGENT),
    )
    bus = CommandBus(database)
    before = action_rows(owner, domain)
    final = task_stages_of(owner, domain.tenant_id).final
    attempts = (
        InitTaskStages(contour_id=domain.tenant_id, names=["Входящие", "Сдано"]),
        CreateTaskStage(stage_id=uuid.uuid4(), name="Согласование"),
        RenameTaskStage(stage_id=final, name="Сделано"),
        ReorderTaskStage(stage_id=final, direction="up"),
        ArchiveTaskStage(stage_id=final, move_tasks_to=None),
    )
    for attempt in attempts:
        with pytest.raises(Forbidden):
            await bus.execute(attempt, agent, idempotency_key=f"agent-{uuid.uuid4()}")

    assert action_rows(owner, domain) == before
    assert live_stages(owner, domain) == DEFAULT_SET


async def test_a_manager_is_refused_by_the_right(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Менеджер видит этапы, но не правит их: ``403`` существующей формой (решение B1)."""
    await login(client, domain.manager)
    refused = await create_stage(client, "Согласование")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == FORBIDDEN_DETAIL
    assert live_stages(owner, domain) == DEFAULT_SET


# ---------------------------------------------------------------------------
# task_stage.init — состав целиком, только контуру без этапов
# ---------------------------------------------------------------------------


async def test_init_lays_the_whole_set_and_the_last_stage_is_final(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Контур без этапов, три имени — три этапа ``1..3``, последний финальный, одно действие.

    Субъект — контур (``Subject("tenant", "contour_id")``): состав заводится целиком, у него
    нет одного этапа-предмета. Строки ленты нет — шина пишет её только субъекту-клиенту; след
    полный: строка ``action_log`` и три образа вставки под её ``action_id``.
    """
    forget_task_stages(owner, domain.tenant_id)
    await login(client, domain.admin)

    before = action_rows(owner, domain)
    laid = await init_stages(client, domain.tenant_id, ["Входящие", " В деле ", "Сдано"])
    assert laid.status_code == 200, laid.text
    assert laid.json()["outcome"] == "ok"
    assert action_rows(owner, domain) == before + 1

    assert live_stages(owner, domain) == [
        ("Входящие", 1, False),
        ("В деле", 2, False),
        ("Сдано", 3, True),
    ], "состав обязан встать по порядку имён, обрезанным, с финальным последним"

    action_id = int(laid.json()["action_id"])
    journal = owner.execute(
        "select command, subject_kind, subject_id, reversibility from app.action_log where id = %s",
        (action_id,),
    ).fetchone()
    assert journal is not None
    assert (str(journal[0]), str(journal[1]), str(journal[2]), str(journal[3])) == (
        "task_stage.init",
        "tenant",
        str(domain.tenant_id),
        "irreversible",
    )
    assert images_of(owner, action_id) == [("app.task_stage", "I")] * 3
    assert feed_rows(owner, domain) == 0


async def test_init_on_a_contour_with_stages_refuses_with_a_word_read_as_already(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Этапы есть — объявленный отказ ``STAGES_EXIST``; состав не тронут ни строкой.

    Проход онбординга (план ``12.2-05``) читает этот текст как «уже»: второй набор поверх
    первого дал бы два финальных этапа и две позиции на слот.
    """
    await login(client, domain.admin)
    again = await init_stages(client, domain.tenant_id, ["Входящие", "Сдано"])
    assert again.status_code == 400, again.text
    assert again.json()["detail"] == STAGES_EXIST
    assert live_stages(owner, domain) == DEFAULT_SET


@pytest.mark.parametrize(
    ("names", "text"),
    [
        pytest.param(["Одна"], TOO_FEW_STAGES, id="one-name"),
        pytest.param([], TOO_FEW_STAGES, id="no-names"),
        pytest.param(["Новая", " новая"], STAGE_NAMES_REPEAT, id="repeat-of-any-case"),
        pytest.param(["Новая", "   "], TASK_STAGE_NAME_EMPTY, id="blank-name"),
        pytest.param(["Новая", "Я" * 61], TASK_STAGE_NAME_TOO_LONG, id="too-long"),
    ],
)
async def test_init_refuses_a_bad_set_by_the_model_in_stage_words(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    names: list[str],
    text: str,
) -> None:
    """Меньше двух имён, повтор без учёта регистра, плохое имя — ``422`` словами этапа.

    Проверка — валидатором модели: отказ виден в контракте с именем поля, до обработчика и до
    базы. Контур при этом без этапов: отказ обязан прийти от правила, а не от «этапы есть».
    """
    forget_task_stages(owner, domain.tenant_id)
    await login(client, domain.admin)
    refused = await init_stages(client, domain.tenant_id, names)
    assert refused.status_code == 422, refused.text
    assert text in str(refused.json()["detail"]), refused.text
    assert "names" in str(refused.json()["detail"])
    assert live_stages(owner, domain) == []


async def test_init_refuses_a_foreign_contour_before_any_write(
    client: AsyncClient,
    domain: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Поле ``contour_id`` НАЗЫВАЕТ субъект, а не выбирает тенант: чужое — отказ до записи."""
    forget_task_stages(owner, domain.tenant_id)
    forget_task_stages(owner, neighbour.tenant_id)
    await login(client, domain.admin)

    refused = await init_stages(client, neighbour.tenant_id, ["Входящие", "Сдано"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == FOREIGN_CONTOUR
    assert live_stages(owner, domain) == []
    assert live_stages(owner, neighbour) == []


# ---------------------------------------------------------------------------
# task_stage.create — последним среди рабочих, финальный сдвигается на +1
# ---------------------------------------------------------------------------


async def test_a_stage_is_created_last_among_the_working_and_the_final_moves_down(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Новый этап встаёт ПОСЛЕДНИМ среди рабочих: финальный — на ``+1``, новый — на его место.

    Одно действие, два образа под одним ``action_id``: сдвиг финального (``U``) и вставка
    (``I``) — именно в таком порядке, потому что слот финального занят до сдвига. Строки ленты
    нет.
    """
    await login(client, domain.admin)

    before = action_rows(owner, domain)
    created = await create_stage(client, "  Согласование ")
    assert created.status_code == 200, created.text
    assert created.json()["outcome"] == "ok"
    assert action_rows(owner, domain) == before + 1

    assert live_stages(owner, domain) == [
        ("Новая", 1, False),
        ("В работе", 2, False),
        ("На проверке", 3, False),
        ("Согласование", 4, False),
        ("Готово", 5, True),
    ]
    assert images_of(owner, int(created.json()["action_id"])) == [
        ("app.task_stage", "U"),
        ("app.task_stage", "I"),
    ]
    assert feed_rows(owner, domain) == 0


async def test_create_refuses_a_live_name_of_any_case_and_counts_every_slot(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Имя занято среди ЖИВЫХ без учёта регистра — ``NAME_TAKEN``; убранный этап имя отпускает.

    Финальный этап — тоже живой: его имя занято так же. Позиция считается по ВСЕМ строкам
    контура, включая убранные: уникальность позиции не частичная, и убранный этап свой слот не
    отпускает.
    """
    await login(client, domain.admin)

    for taken in ("в работе", "ГОТОВО"):
        refused = await create_stage(client, taken)
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == NAME_TAKEN

    owner.execute(
        "update app.task_stage set archived_at = now() where tenant_id = %s and name = %s",
        (domain.tenant_id, "На проверке"),
    )
    again = await create_stage(client, "На проверке")
    assert again.status_code == 200, again.text
    assert live_stages(owner, domain) == [
        ("Новая", 1, False),
        ("В работе", 2, False),
        ("На проверке", 4, False),
        ("Готово", 5, True),
    ], "слот 3 остался за убранным этапом; новый встал на прежнее место финального"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        pytest.param("   ", TASK_STAGE_NAME_EMPTY, id="blank"),
        pytest.param("Я" * 61, TASK_STAGE_NAME_TOO_LONG, id="too-long"),
    ],
)
async def test_create_refuses_a_bad_name_by_the_model_in_stage_words(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    name: str,
    text: str,
) -> None:
    """Правило названия — общее с доской сделок, текст — этапа; ``422`` с полем ``name``."""
    await login(client, domain.admin)
    refused = await create_stage(client, name)
    assert refused.status_code == 422, refused.text
    assert text in str(refused.json()["detail"]), refused.text
    assert "стади" not in refused.text.lower()
    assert live_stages(owner, domain) == DEFAULT_SET


def test_the_create_is_compensated_by_the_archive_command_and_not_by_a_delete(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Две половины одного утверждения (форма ``stage.create``): хука нет И ``delete`` нет.

    Обратный дифф для INSERT есть DELETE, а ``delete`` на ``app.task_stage`` прикладной роли
    не выдан (``0055``): удалённый этап осиротил бы before-образы задач, а откат бессрочен.
    Компенсация продуктовая — ``task_stage.archive``.
    """
    load_all()
    assert "task_stage.create" not in compensations(), (
        "у task_stage.create появился хук компенсации — откат заведения этапа обязан быть "
        "продуктовой уборкой, а не хуком"
    )
    row = owner.execute(
        "select has_table_privilege('corecrm_app', 'app.task_stage', 'DELETE')"
    ).fetchone()
    assert row is not None and bool(row[0]) is False


# ---------------------------------------------------------------------------
# task_stage.rename — финальный тоже, место не меняется
# ---------------------------------------------------------------------------


async def test_a_rename_changes_the_name_and_the_composition_time_but_not_the_place(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Переименование: имя обрезано, ``updated_at`` сдвинут, позиция и финальность прежние.

    ``updated_at`` несущий: из него собрана версия состава (``composition_version``), и
    открытая доска замечает переименование только по ней. Финальный этап переименовывается
    (решение B2) и остаётся финальным.
    """
    working = stage_id_of(owner, domain, "В работе")
    final = stage_id_of(owner, domain, "Готово")
    stamp = owner.execute(
        "select updated_at from app.task_stage where id = %s", (working,)
    ).fetchone()
    assert stamp is not None
    await login(client, domain.admin)

    renamed = await rename_stage(client, working, "  В деле ")
    assert renamed.status_code == 200, renamed.text
    final_renamed = await rename_stage(client, final, "Сделано")
    assert final_renamed.status_code == 200, final_renamed.text

    assert live_stages(owner, domain) == [
        ("Новая", 1, False),
        ("В деле", 2, False),
        ("На проверке", 3, False),
        ("Сделано", 4, True),
    ]
    moved = owner.execute(
        "select updated_at from app.task_stage where id = %s", (working,)
    ).fetchone()
    assert moved is not None and moved[0] > stamp[0], "переименование не сдвинуло updated_at"
    assert feed_rows(owner, domain) == 0


async def test_a_rename_refuses_a_taken_live_name_but_not_its_own_case(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Чужое живое имя — ``NAME_TAKEN``; своё имя другим регистром — законно."""
    working = stage_id_of(owner, domain, "В работе")
    await login(client, domain.admin)

    refused = await rename_stage(client, working, "новая")
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == NAME_TAKEN

    recased = await rename_stage(client, working, "В РАБОТЕ")
    assert recased.status_code == 200, recased.text
    assert [name for name, _p, _f in live_stages(owner, domain)][1] == "В РАБОТЕ"


async def test_a_rename_of_an_unknown_foreign_or_removed_stage_is_refused(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Нет и чужое — один ответ «Такой записи нет» (D-18); в шине — слова этапа; убранный — словом.

    Наружу текст ``STAGE_NOT_FOUND`` не выходит: граница API подставляет общий. Но журнал, CLI
    и узлы читают текст исключения шины — и там он обязан говорить словами этапа.
    """
    await login(client, domain.admin)
    foreign = task_stages_of(owner, neighbour.tenant_id).first_working
    for stage_id in (uuid.uuid4(), foreign):
        refused = await rename_stage(client, stage_id, "Сделано")
        assert refused.status_code == 404, refused.text
        assert refused.json()["detail"] == NOT_FOUND_DETAIL

    with pytest.raises(SubjectNotFound) as missing:
        await CommandBus(database).execute(
            RenameTaskStage(stage_id=foreign, name="Сделано"),
            admin_actor(domain),
            idempotency_key=f"rename-{uuid.uuid4()}",
        )
    assert str(missing.value) == STAGE_NOT_FOUND

    removed = stage_id_of(owner, domain, "На проверке")
    owner.execute("update app.task_stage set archived_at = now() where id = %s", (removed,))
    gone = await rename_stage(client, removed, "Сделано")
    assert gone.status_code == 400, gone.text
    assert gone.json()["detail"] == ALREADY_ARCHIVED

    assert [name for name, _p, _f in live_stages(owner, neighbour)] == list(
        DEFAULT_TASK_STAGE_NAMES
    ), "переименование задело контур соседа"


async def test_the_reverse_diff_of_one_rename_restores_the_name(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], migrated_db: str
) -> None:
    """``REVERSIBLE`` проверено, а не объявлено: обратный дифф возвращает прежнее имя."""
    working = stage_id_of(owner, domain, "В работе")
    await login(client, domain.admin)
    renamed = await rename_stage(client, working, "В деле")
    assert renamed.status_code == 200, renamed.text

    await revert_in_one_transaction(migrated_db, int(renamed.json()["action_id"]))
    assert live_stages(owner, domain) == DEFAULT_SET


# ---------------------------------------------------------------------------
# Второй финальный этап невыразим в схеме
# ---------------------------------------------------------------------------


def test_a_second_final_stage_is_inexpressible_in_the_schema(
    domain: Contour, migrated_db: str
) -> None:
    """Ровно один финальный — по построению: второй финальный — ``task_stage_one_final_uq``.

    Ролью приложения, под RLS своего контура. Ни одна команда второго финального не ставит
    (``task_stage.init`` — только контуру без этапов, ``task_stage.create`` вставляет рабочий),
    и рубеж в схеме — то, что держит инвариант против записи мимо команд.

    **Проба срывом:** ``drop index app.task_stage_one_final_uq`` в транзакции узла перед
    вставкой — вставка проходит, узел красен ``DID NOT RAISE``.
    """
    with as_app(migrated_db, domain.tenant_id) as conn:
        with pytest.raises(psycopg.errors.UniqueViolation) as refused:
            conn.execute(
                "insert into app.task_stage (id, tenant_id, name, position, is_final)"
                " values (%s, %s, %s, %s, true)",
                (uuid.uuid4(), domain.tenant_id, "Отменено", 99),
            )
        assert refused.value.diag.constraint_name == "task_stage_one_final_uq"


async def test_a_command_refusal_leaves_no_half_of_a_composition_change(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Отказ вставки ПОСЛЕ сдвига финального откатывает и сдвиг: транзакция одна.

    ``task_stage.create`` пишет двумя операторами (финальный на ``+1``, затем вставка). Отказ
    второго — ``NAME_TAKEN`` — обязан вернуть финальный на место: «полусостав» с дырой в
    позициях был бы ровно тем, что ``POSITION_CLASH`` объявляет дефектом.
    """
    with pytest.raises(CommandRejected) as refused:
        await CommandBus(database).execute(
            CreateTaskStage(stage_id=uuid.uuid4(), name="готово"),
            admin_actor(domain),
            idempotency_key=f"create-{uuid.uuid4()}",
        )
    assert str(refused.value) == NAME_TAKEN
    assert live_stages(owner, domain) == DEFAULT_SET


# ---------------------------------------------------------------------------
# task_stage.reorder — рабочие меняются слотами, финальный неподвижен
# ---------------------------------------------------------------------------


async def reorder_stage(http: AsyncClient, stage_id: uuid.UUID, direction: str) -> Any:
    """Нажать «Выше»/«Ниже» через единственный путь записи."""
    return await send(
        http,
        "task_stage.reorder",
        {"stage_id": str(stage_id), "direction": direction},
        key=f"task-stage-reorder-{uuid.uuid4()}",
    )


async def test_a_reorder_swaps_two_working_stages_in_one_action(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Выше» у третьего рабочего — ОДНА строка журнала, два образа, финальный на месте.

    Обмен СОСЕДЕЙ одним оператором проходит через состояние с совпавшими позициями — его
    допускает отложенная уникальность ``task_stage_tenant_position_uq`` (``0055``).
    """
    await login(client, domain.admin)
    before = action_rows(owner, domain)
    moved = await reorder_stage(client, stage_id_of(owner, domain, "На проверке"), "up")
    assert moved.status_code == 200, moved.text
    assert action_rows(owner, domain) == before + 1, "одно нажатие — одна строка журнала"

    assert live_stages(owner, domain) == [
        ("Новая", 1, False),
        ("На проверке", 2, False),
        ("В работе", 3, False),
        ("Готово", 4, True),
    ]
    assert images_of(owner, int(moved.json()["action_id"])) == [("app.task_stage", "U")] * 2
    assert feed_rows(owner, domain) == 0


async def test_a_reorder_refuses_the_final_the_bottom_and_the_top_by_word(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Финальный — ``FINAL_STAGE_FIXED``; рабочий над финальным «вниз» — ``NOT_BELOW_FINAL``;
    первый «вверх» — ``ALREADY_AT_THE_EDGE``; нет — ``404``. Состав не тронут.

    Кнопок у краёв на экране нет (``can_move_*`` считает сервер), но путь мимо экрана есть, и
    ответ обязан быть словом — у этапов край двух родов, и человек узнаёт, какой.
    """
    await login(client, domain.admin)
    cases = (
        ("Готово", "up", FINAL_STAGE_FIXED),
        ("Готово", "down", FINAL_STAGE_FIXED),
        ("На проверке", "down", NOT_BELOW_FINAL),
        ("Новая", "up", ALREADY_AT_THE_EDGE),
    )
    for name, direction, text in cases:
        refused = await reorder_stage(client, stage_id_of(owner, domain, name), direction)
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == text, (name, direction)

    unknown = await reorder_stage(client, uuid.uuid4(), "up")
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["detail"] == NOT_FOUND_DETAIL
    assert live_stages(owner, domain) == DEFAULT_SET


async def test_the_reverse_diff_of_one_reorder_restores_all_positions(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], migrated_db: str
) -> None:
    """Откат ОДНОЙ строки журнала возвращает ВСЕ позиции — существующим механизмом.

    Обратный дифф идёт построчно и проходит через совпавшие позиции ДВУМЯ операторами — его
    держит ``set constraints all deferred`` откатчика (форма ``test_stage_commands``).
    """
    await login(client, domain.admin)
    moved = await reorder_stage(client, stage_id_of(owner, domain, "Новая"), "down")
    assert moved.status_code == 200, moved.text
    assert [name for name, _p, _f in live_stages(owner, domain)][:2] == ["В работе", "Новая"]

    await revert_in_one_transaction(migrated_db, int(moved.json()["action_id"]))
    assert live_stages(owner, domain) == DEFAULT_SET


async def test_a_reorder_never_reuses_the_slot_of_a_removed_stage(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Убранный этап свой слот не отпускает; перестановка живых его не занимает."""
    owner.execute(
        "update app.task_stage set archived_at = now() where id = %s",
        (stage_id_of(owner, domain, "В работе"),),
    )
    await login(client, domain.admin)
    moved = await reorder_stage(client, stage_id_of(owner, domain, "На проверке"), "up")
    assert moved.status_code == 200, moved.text
    assert live_stages(owner, domain) == [
        ("На проверке", 1, False),
        ("Новая", 3, False),
        ("Готово", 4, True),
    ], "живые обменялись слотами 1 и 3; слот 2 остался за убранным"


# ---------------------------------------------------------------------------
# task_stage.archive — финальный не убирается, задачи — только на рабочий приёмник
# ---------------------------------------------------------------------------


async def archive_stage(
    http: AsyncClient, stage_id: uuid.UUID, move_tasks_to: uuid.UUID | None = None
) -> Any:
    """Убрать этап через единственный путь записи."""
    return await send(
        http,
        "task_stage.archive",
        {
            "stage_id": str(stage_id),
            "move_tasks_to": None if move_tasks_to is None else str(move_tasks_to),
        },
        key=f"task-stage-archive-{uuid.uuid4()}",
    )


def a_task_on(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    stage_id: uuid.UUID,
    rank: int,
) -> uuid.UUID:
    """Открытая задача на рабочем этапе с НАЗВАННЫМ рангом — мимо шины, предмет — уборка."""
    task_id = uuid.uuid4()
    conn.execute(
        "insert into app.task"
        " (id, tenant_id, client_id, title, due_at, assignee_user_id, stage_id, rank)"
        " values (%s, %s, %s, %s, now() + interval '2 days', %s, %s, %s)",
        (
            task_id,
            contour.tenant_id,
            client_id,
            f"Задача {task_id.hex[:6]}",
            contour.admin.user_id,
            stage_id,
            rank,
        ),
    )
    return task_id


def board_of(
    conn: psycopg.Connection[TupleRow], contour: Contour, stage_id: uuid.UUID
) -> list[uuid.UUID]:
    """Задачи этапа в порядке доски — ранг, затем ``id`` (форма индекса ``task_board_ix``)."""
    return [
        uuid.UUID(str(row[0]))
        for row in conn.execute(
            "select id from app.task where tenant_id = %s and stage_id = %s order by rank, id",
            (contour.tenant_id, stage_id),
        )
    ]


def a_hidden_client(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Карточка, НЕВИДИМАЯ администратору: её ответственный — второй корень дерева контура.

    Видимость даёт дерево подчинения (``0005``), а человек без руководителя — корень своего
    дерева: администратор его карточек не видит. Узел уборки утверждает, что такие задачи
    переезжают тоже — этапы суть настройка контура, а не выборка спрашивающего.
    """
    role = conn.execute(
        "select id from app.role where tenant_id = %s and code = 'manager'", (contour.tenant_id,)
    ).fetchone()
    assert role is not None
    loner = uuid.uuid4()
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name, role_id, password_hash)"
        " values (%s, %s, %s, %s, %s, %s)",
        (loner, contour.tenant_id, f"loner-{loner.hex[:8]}@example.test", "Одиночка", role[0], "x"),
    )
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, "ООО «Чужой край»", "Чужой край", loner),
    )
    return client_id


async def test_archive_refuses_the_final_and_the_last_working_stage(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Финальный — ``FINAL_NOT_ARCHIVABLE`` (только переименовать); последний рабочий —
    ``LAST_WORKING_STAGE`` (до финального нужен хотя бы один)."""
    await login(client, domain.admin)
    final = await archive_stage(client, stage_id_of(owner, domain, "Готово"))
    assert final.status_code == 400, final.text
    assert final.json()["detail"] == FINAL_NOT_ARCHIVABLE

    for name in ("Новая", "В работе"):
        gone = await archive_stage(client, stage_id_of(owner, domain, name))
        assert gone.status_code == 200, gone.text
    last = await archive_stage(client, stage_id_of(owner, domain, "На проверке"))
    assert last.status_code == 400, last.text
    assert last.json()["detail"] == LAST_WORKING_STAGE
    assert live_stages(owner, domain) == [("На проверке", 3, False), ("Готово", 4, True)]


async def test_a_stage_with_tasks_needs_a_live_working_receiver_of_this_contour(
    client: AsyncClient,
    domain: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Задачи есть — приёмник обязателен, и только живой рабочий этап этого контура.

    Финальный приёмник закрыл бы задачи уборкой — ``RECEIVER_IS_FINAL``; сам убираемый, убранный
    и чужой — один текст ``RECEIVER_INVALID``: приёмник выбирается из списка того же экрана, и
    различать причины значило бы отвечать оракулом про чужие контуры. Ни одна строка не тронута.
    """
    working = stage_id_of(owner, domain, "В работе")
    client_id = test_bus.seed_client(owner, domain)
    task_id = a_task_on(owner, domain, client_id=client_id, stage_id=working, rank=0)
    removed = stage_id_of(owner, domain, "На проверке")
    owner.execute("update app.task_stage set archived_at = now() where id = %s", (removed,))
    await login(client, domain.admin)

    cases: tuple[tuple[uuid.UUID | None, str], ...] = (
        (None, RECEIVER_REQUIRED),
        (task_stages_of(owner, domain.tenant_id).final, RECEIVER_IS_FINAL),
        (working, RECEIVER_INVALID),
        (removed, RECEIVER_INVALID),
        (task_stages_of(owner, neighbour.tenant_id).first_working, RECEIVER_INVALID),
        (uuid.uuid4(), RECEIVER_INVALID),
    )
    for receiver, text in cases:
        refused = await archive_stage(client, working, receiver)
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == text, receiver

    assert board_of(owner, domain, working) == [task_id]
    assert ("В работе", 2, False) in live_stages(owner, domain)


async def test_an_archive_moves_every_task_after_the_receivers_last_in_their_order(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Задачи убираемого этапа встают ПОСЛЕ последней задачи приёмника, сохраняя свой порядок.

    Переезжают ВСЕ задачи этапа, включая невидимые спрашивающему: этапы — настройка контура, а
    не выборка администратора. Одна строка журнала: перенос задач и архив этапа — одна
    транзакция; образы задач лежат ДО образа этапа, и обратный дифф (``id desc``) вернёт этап
    раньше задач — иначе рубеж ``task_stage_fits`` отверг бы задачу на убранном этапе.
    """
    receiver = stage_id_of(owner, domain, "Новая")
    removed = stage_id_of(owner, domain, "В работе")
    seen = test_bus.seed_client(owner, domain)
    hidden = a_hidden_client(owner, domain)
    first = a_task_on(owner, domain, client_id=seen, stage_id=receiver, rank=0)
    second = a_task_on(owner, domain, client_id=seen, stage_id=receiver, rank=1)
    early = a_task_on(owner, domain, client_id=seen, stage_id=removed, rank=-1)
    middle = a_task_on(owner, domain, client_id=seen, stage_id=removed, rank=0)
    unseen = a_task_on(owner, domain, client_id=hidden, stage_id=removed, rank=2)
    late = a_task_on(owner, domain, client_id=seen, stage_id=removed, rank=5)
    await login(client, domain.admin)

    invisible = await client.get(f"/api/clients/{hidden}")
    assert invisible.status_code == 404, "предпосылка: администратор не видит эту карточку"

    before = action_rows(owner, domain)
    archived = await archive_stage(client, removed, receiver)
    assert archived.status_code == 200, archived.text
    assert action_rows(owner, domain) == before + 1

    assert board_of(owner, domain, receiver) == [first, second, early, middle, unseen, late]
    assert board_of(owner, domain, removed) == []
    ranks = owner.execute(
        "select rank from app.task where id = any(%s) order by rank",
        ([early, middle, unseen, late],),
    ).fetchall()
    assert [int(row[0]) for row in ranks] == [2, 3, 4, 5], "ранги после последней приёмника"
    assert [name for name, _p, _f in live_stages(owner, domain)] == [
        "Новая",
        "На проверке",
        "Готово",
    ]
    assert images_of(owner, int(archived.json()["action_id"])) == [
        *[("app.task", "U")] * 4,
        ("app.task_stage", "U"),
    ]

    repeat = await archive_stage(client, removed, receiver)
    assert repeat.status_code == 400, repeat.text
    assert repeat.json()["detail"] == ALREADY_ARCHIVED


async def test_an_empty_stage_is_archived_without_a_receiver_and_frees_its_name(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Этап без задач уходит без приёмника; убранный отпускает имя, но не слот."""
    await login(client, domain.admin)
    gone = await archive_stage(client, stage_id_of(owner, domain, "На проверке"))
    assert gone.status_code == 200, gone.text
    assert gone.json()["outcome"] == "ok"

    again = await create_stage(client, "На проверке")
    assert again.status_code == 200, again.text
    assert live_stages(owner, domain) == [
        ("Новая", 1, False),
        ("В работе", 2, False),
        ("На проверке", 4, False),
        ("Готово", 5, True),
    ]


async def test_the_reverse_diff_of_one_archive_returns_the_stage_and_its_tasks(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], migrated_db: str
) -> None:
    """``REVERSIBLE`` проверено: обратный дифф возвращает этап живым и задачи на него с рангами.

    Обе таблицы под ``zz_audit`` (``0022`` и ``0055``), и порядок образов несущий: этап
    оживает раньше, чем на него возвращаются задачи — рубеж ``task_stage_live`` иначе
    отказал бы откату.
    """
    receiver = stage_id_of(owner, domain, "Новая")
    removed = stage_id_of(owner, domain, "В работе")
    seen = test_bus.seed_client(owner, domain)
    moved = [
        a_task_on(owner, domain, client_id=seen, stage_id=removed, rank=rank) for rank in (3, 7)
    ]
    await login(client, domain.admin)
    archived = await archive_stage(client, removed, receiver)
    assert archived.status_code == 200, archived.text

    await revert_in_one_transaction(migrated_db, int(archived.json()["action_id"]))
    assert live_stages(owner, domain) == DEFAULT_SET
    assert board_of(owner, domain, removed) == moved
    ranks = owner.execute(
        "select rank from app.task where id = any(%s) order by rank", (moved,)
    ).fetchall()
    assert [int(row[0]) for row in ranks] == [3, 7]
