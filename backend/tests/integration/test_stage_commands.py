"""DEAL-02, команды состава воронки: ``stage.create`` и ``stage.reorder``.

Три команды стадий — исполнение решения 2 ``10-RESEARCH § 4.5``: одна
человеческая операция над составом воронки есть ОДНА команда, ОДНА строка
``app.action_log`` и ОДИН откат. Узлы этого файла держат две из трёх команд;
``stage.archive`` живёт в ``test_stage_archive.py`` и берёт отсюда фикстуры
ИМПОРТОМ, а не копией — два описания одного контура разошлись бы молча.

**Все узлы идут через настоящее ASGI-приложение и настоящий PostgreSQL.**
Свойства, ради которых команды так устроены, лежат в базе: отложенная
уникальность позиции, частичная уникальность имени среди живых, before-образы
``audit.change_log``, отсутствие ``delete`` у прикладной роли. Тест на моках
подтвердил бы только то, что мы правильно записали собственные ожидания.

**Откат проверяется СУЩЕСТВУЮЩИМ механизмом** — :func:`apply_reverse_diff` из
``action_revert``, напрямую, как это делают property-узлы ``test_revert.py``.
Не повторным вызовом команды с обратным направлением: «две правки складываются в
ноль» зелено и у команды, которая пишет мимо аудита, а предмет узла — «обратный
дифф возвращает все позиции». Прямой вызов, а не HTTP ``/api/actions/…/revert``,
потому что тот путь отказывает всякому субъекту, кроме клиента
(``action_revert.py``: «субъект не клиент. Действия над не-клиентом в фазе 1 не
откатываются»), — и это НАЗВАННОЕ ограничение с адресатом (``deferred-items``),
а не то, что этот файл обходит молча.

**Откат идёт в ОДНОЙ транзакции владельца, не в autocommit.** Обратный дифф
перестановки — несколько ``UPDATE`` по одной строке каждый, и в autocommit
каждый был бы своей транзакцией: ``set constraints … deferred``, который ставит
откат, не дожил бы до второго оператора, и узел мерил бы не механизм, а форму
соединения.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.commands import load_all
from corecrm.app.commands.action_revert import apply_reverse_diff, compensations
from corecrm.app.commands.stage_create import NAME_TAKEN, PIPELINE_ARCHIVED
from corecrm.app.commands.stage_reorder import ALREADY_AT_THE_EDGE
from corecrm.domain.ids import ActionId
from tests.integration import test_auth, test_bus, test_revert

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Три команды этого плана — по имени реестра. Множество, а не список в
#: каждом узле: второй список разошёлся бы с первым на первой правке.
STAGE_COMMANDS: frozenset[str] = frozenset({"stage.create", "stage.reorder", "stage.archive"})

#: Четыре стадии с плотными позициями 1..4 — та же проба, что у
#: ``test_pipeline_order.FOUR_STAGES``: имена РАЗНЫЕ, иначе частичная
#: уникальность имени покрасила бы узел порядка чужой причиной.
FOUR_STAGES: tuple[str, ...] = ("Первый контакт", "Переговоры", "Согласование", "Договор")


# ---------------------------------------------------------------------------
# Контур с воронкой и уборка за ним
# ---------------------------------------------------------------------------


@pytest.fixture
def pipelines(domain: Contour, migrated_db: str) -> Iterator[Contour]:
    """Контур, из которого после теста убраны сделки, стадии и воронки.

    Обязательна по той же причине, по которой существует ``test_custom_fields.
    fields``: все три таблицы ссылаются на ``app.tenant``, а фикстура ``contour``
    в конце удаляет тенант. Зависимость от ``domain`` задаёт порядок разбора —
    сделки раньше клиентов (композитная ссылка ``deal_client_same_tenant_fk``),
    стадии раньше воронок, воронки раньше тенанта.

    Убирает владелец: у прикладной роли ``delete`` на стадии и воронке не
    выдан, и это как раз то свойство, которое ниже утверждается узлом.
    """
    yield domain
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        for table in ("app.deal", "app.stage", "app.pipeline"):
            conn.execute(f"delete from {table} where tenant_id = %s", (domain.tenant_id,))


def seed_pipeline(
    conn: psycopg.Connection[TupleRow], contour: Contour, *, name: str = "Продажи"
) -> uuid.UUID:
    """Воронка, заведённая МИМО шины — чтобы проверять команды стадий, а не её."""
    pipeline_id = uuid.uuid4()
    conn.execute(
        "insert into app.pipeline (id, tenant_id, name) values (%s, %s, %s)",
        (pipeline_id, contour.tenant_id, name),
    )
    return pipeline_id


def seed_stages(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    pipeline_id: uuid.UUID,
    names: Sequence[str],
) -> dict[str, uuid.UUID]:
    """Стадии с позициями ``1..len(names)``. Возвращает «название → идентификатор»."""
    stages: dict[str, uuid.UUID] = {}
    for position, name in enumerate(names, start=1):
        stage_id = uuid.uuid4()
        conn.execute(
            "insert into app.stage (id, tenant_id, pipeline_id, name, position)"
            " values (%s, %s, %s, %s, %s)",
            (stage_id, contour.tenant_id, pipeline_id, name, position),
        )
        stages[name] = stage_id
    return stages


def order_of(conn: psycopg.Connection[TupleRow], pipeline_id: uuid.UUID) -> list[tuple[str, int]]:
    """Живые стадии воронки — «(название, позиция)» по возрастанию позиции."""
    return [
        (str(row[0]), int(row[1]))
        for row in conn.execute(
            "select name, position from app.stage"
            " where pipeline_id = %s and archived_at is null order by position",
            (pipeline_id,),
        )
    ]


def action_rows(conn: psycopg.Connection[TupleRow], contour: Contour) -> int:
    """Число строк ``app.action_log`` тенанта — счёт ДО и ПОСЛЕ одного действия."""
    row = conn.execute(
        "select count(*) from app.action_log where tenant_id = %s", (contour.tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


async def revert_in_one_transaction(migrated_db: str, action_id: int) -> None:
    """Применить обратный дифф действия так, как его применяет ``action.revert``.

    Одна транзакция, ``commit`` в конце: ровно та форма, в которой обратный
    дифф живёт внутри ``ctx.uow`` шины. Соединение владельца — тем же доводом,
    что у ``test_revert._OwnerUow``; ``await`` вместо ``asyncio.run``, потому
    что узлы этого файла сами асинхронны и цикл уже запущен.
    """
    with psycopg.connect(migrated_db) as reverter:
        await apply_reverse_diff(test_revert._OwnerUow(reverter), ActionId(action_id))
        reverter.commit()


async def create_stage(
    http: AsyncClient, pipeline_id: uuid.UUID, name: str, *, stage_id: uuid.UUID | None = None
) -> Any:
    """Завести стадию через единственный путь записи. Ключ идемпотентности обязателен."""
    return await send(
        http,
        "stage.create",
        {
            "stage_id": str(stage_id or uuid.uuid4()),
            "pipeline_id": str(pipeline_id),
            "name": name,
        },
        key=f"stage-create-{uuid.uuid4()}",
    )


# ---------------------------------------------------------------------------
# Декларации трёх команд — ни одной агентской поверхности
# ---------------------------------------------------------------------------


def test_the_three_commands_have_no_agent_surface_and_declare_their_class() -> None:
    """``surfaces == {"api"}`` у всех трёх; обратимость объявлена и она НЕ одна на всех.

    Множество берётся ИЗ РЕЕСТРА (``load_all``), а не из списка в тесте.
    Ровно ``{"api"}``, а не «``agent`` не входит»: поверхность, приехавшая
    третьей, не должна проходить молча. Право ``stage:*`` агенту не выдано
    (``10-02``), и команда без агентской поверхности — вторая половина того же
    рубежа: ``test_the_agent_carries_none_of_the_three_by_declaration`` держит
    права, этот узел — поверхности.
    """
    registry = load_all()
    missing = sorted(STAGE_COMMANDS - set(registry))
    assert not missing, f"команд нет в реестре: {missing}"

    surfaces = {name: registry[name].Meta.surfaces for name in STAGE_COMMANDS}
    assert surfaces == dict.fromkeys(STAGE_COMMANDS, frozenset({"api"})), surfaces

    classes = {name: str(registry[name].Meta.reversibility) for name in STAGE_COMMANDS}
    assert classes == {
        "stage.create": "compensatable",
        "stage.reorder": "reversible",
        "stage.archive": "reversible",
    }, classes

    assert all(registry[name].Meta.idempotency == "required" for name in STAGE_COMMANDS)


# ---------------------------------------------------------------------------
# stage.create
# ---------------------------------------------------------------------------


async def test_a_stage_is_created_last_and_its_name_is_unique_among_the_living_only(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Новая стадия встаёт ПОСЛЕДНЕЙ; имя занято среди живых и свободно после архивации.

    Позиция считается в базе, а не подаётся снаружи: подаваемая позиция дала бы
    два места, где решается порядок. Третья вставка проходит потому, что
    уникальность имени ``stage_live_name_uq`` ЧАСТИЧНАЯ (``0035``): «убрать и
    завести заново» обязано оставаться возможным.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    seed_stages(owner, pipelines, pipeline_id, ("Первый контакт", "Переговоры"))
    await login(client, pipelines.admin)

    before = action_rows(owner, pipelines)
    created = await create_stage(client, pipeline_id, "  Договор ")
    assert created.status_code == 200, created.text
    assert created.json()["outcome"] == "ok"
    assert action_rows(owner, pipelines) == before + 1

    assert order_of(owner, pipeline_id) == [
        ("Первый контакт", 1),
        ("Переговоры", 2),
        ("Договор", 3),
    ], "новая стадия обязана встать последней и с обрезанным названием"

    duplicate = await create_stage(client, pipeline_id, "договор")
    assert duplicate.status_code == 400, duplicate.text
    assert duplicate.json()["detail"] == NAME_TAKEN

    owner.execute(
        "update app.stage set archived_at = now() where pipeline_id = %s and name = %s",
        (pipeline_id, "Договор"),
    )
    again = await create_stage(client, pipeline_id, "Договор")
    assert again.status_code == 200, again.text
    assert order_of(owner, pipeline_id) == [
        ("Первый контакт", 1),
        ("Переговоры", 2),
        ("Договор", 4),
    ], "позиция считается по ВСЕМ стадиям, включая архивированные: слот 3 занят"

    # Строки ленты у этой команды нет — субъект не клиент (форма
    # `custom_field.create`); след действия при этом полный.
    feed = owner.execute(
        "select count(*) from public.history_event where tenant_id = %s",
        (pipelines.tenant_id,),
    ).fetchone()
    assert feed is not None and int(feed[0]) == 0
    # Образы, ПРИВЯЗАННЫЕ к действиям: посев владельцем и его же `archived_at`
    # триггер тоже пишет, но без `action_id` — их предмет узла не касается.
    # Отвергнутый дубликат образа не оставляет: вставка откатилась вместе с
    # транзакцией команды.
    images = owner.execute(
        "select op, action_id from audit.change_log"
        " where table_name = 'app.stage' and tenant_id = %s and action_id is not null"
        " order by id",
        (pipelines.tenant_id,),
    ).fetchall()
    assert [(str(op), int(action)) for op, action in images] == [
        ("I", created.json()["action_id"]),
        ("I", again.json()["action_id"]),
    ], images


async def test_stage_create_refuses_an_archived_pipeline_by_word(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Воронка видна и не архивирована — первая проверка; остальные имеют смысл после неё."""
    pipeline_id = seed_pipeline(owner, pipelines)
    owner.execute("update app.pipeline set archived_at = now() where id = %s", (pipeline_id,))
    await login(client, pipelines.admin)

    refused = await create_stage(client, pipeline_id, "Договор")
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == PIPELINE_ARCHIVED

    missing = await create_stage(client, uuid.uuid4(), "Договор")
    assert missing.status_code == 404, missing.text


async def test_stage_create_refuses_a_blank_name_by_the_model_not_by_the_database(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``validate_name`` стоит валидатором модели: отказ виден в контракте, с полем."""
    pipeline_id = seed_pipeline(owner, pipelines)
    await login(client, pipelines.admin)

    blank = await create_stage(client, pipeline_id, "   ")
    assert blank.status_code == 422, blank.text
    assert "name" in str(blank.json()["detail"])


def test_the_create_is_compensated_by_the_archive_command_and_not_by_a_delete(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """ДВЕ половины одного утверждения, и одна без другой зелена при сломанной второй.

    ``stage.create`` объявлена ``COMPENSATABLE``, и компенсация — продуктовая
    ``stage.archive``, а не хук: обратный дифф для INSERT есть DELETE, а
    ``delete`` на ``app.stage`` прикладной роли не выдан (``0035``, копия
    решения ``0006``). Половина 1 — хука ``@compensates`` у команды НЕТ (иначе
    откат пошёл бы им, минуя архивацию). Половина 2 — права ``delete`` у роли
    НЕТ (иначе «переживает откат» держалось бы дисциплиной, а не конструкцией).
    """
    load_all()
    assert "stage.create" not in compensations(), (
        "у stage.create появился хук компенсации — откат создания стадии обязан быть "
        "продуктовой архивацией, а не хуком"
    )

    row = owner.execute(
        "select has_table_privilege('corecrm_app', 'app.stage', 'DELETE')"
    ).fetchone()
    assert row is not None and bool(row[0]) is False, (
        "прикладной роли выдан delete на app.stage — удалённая стадия осиротила бы "
        "before-образы сделок, а откат бессрочен"
    )


# ---------------------------------------------------------------------------
# stage.reorder
# ---------------------------------------------------------------------------


async def reorder_stage(
    http: AsyncClient, pipeline_id: uuid.UUID, stage_id: uuid.UUID, direction: str
) -> Any:
    """Нажать «Выше»/«Ниже» через единственный путь записи."""
    return await send(
        http,
        "stage.reorder",
        {"pipeline_id": str(pipeline_id), "stage_id": str(stage_id), "direction": direction},
        key=f"stage-reorder-{uuid.uuid4()}",
    )


async def test_a_reorder_of_the_second_and_third_of_four_is_one_action_with_dense_positions(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Обмен ВТОРОЙ и ТРЕТЬЕЙ — ОДНА команда, ОДНА строка журнала, позиции ``1..4`` без дыр.

    Счёт строк ``app.action_log`` ДО и ПОСЛЕ — прямое исполнение довода
    ``triage_attach.py:9-15``: две команды на одну человеческую операцию дали бы
    две строки и два отката. Обмен именно СОСЕДНИХ: это единственная транспозиция,
    которую порождает экран (кнопки «Выше»/«Ниже»), и единственная, что проходит
    через состояние, где две позиции совпадают.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    await login(client, pipelines.admin)

    before = action_rows(owner, pipelines)
    moved = await reorder_stage(client, pipeline_id, stages["Согласование"], "up")
    assert moved.status_code == 200, moved.text
    assert moved.json()["outcome"] == "ok"
    assert action_rows(owner, pipelines) == before + 1, "одно нажатие — одна строка журнала"

    assert order_of(owner, pipeline_id) == [
        ("Первый контакт", 1),
        ("Согласование", 2),
        ("Переговоры", 3),
        ("Договор", 4),
    ]

    # Обратный дифф — РОВНО две строки образов: тронуты только переставленные,
    # и обе привязаны к этому действию. Нетронутые строки образа не получают.
    images = owner.execute(
        "select changed_cols from audit.change_log"
        " where action_id = %s and table_name = 'app.stage' order by id",
        (moved.json()["action_id"],),
    ).fetchall()
    assert [list(image[0]) for image in images] == [["position"], ["position"]], images


async def test_a_reorder_at_the_edge_answers_with_a_declared_code_not_with_a_driver_error(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«Выше» у первой и «Ниже» у последней — отказ СЛОВОМ, состав не тронут.

    Кнопки у крайней строки на экране нет, но команда обязана отвечать словом,
    а не молчанием и не исключением: путь снаружи экрана (прямой вызов API)
    существует, и «нет обработчика — нет кнопки» его не закрывает.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    await login(client, pipelines.admin)

    first_up = await reorder_stage(client, pipeline_id, stages["Первый контакт"], "up")
    assert first_up.status_code == 400, first_up.text
    assert first_up.json()["detail"] == ALREADY_AT_THE_EDGE

    last_down = await reorder_stage(client, pipeline_id, stages["Договор"], "down")
    assert last_down.status_code == 400, last_down.text
    assert last_down.json()["detail"] == ALREADY_AT_THE_EDGE

    assert order_of(owner, pipeline_id) == list(zip(FOUR_STAGES, (1, 2, 3, 4), strict=True))

    stranger = await reorder_stage(client, pipeline_id, uuid.uuid4(), "up")
    assert stranger.status_code == 404, stranger.text


async def test_the_reverse_diff_of_one_reorder_restores_all_positions(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Откат ОДНОЙ строки журнала возвращает ВСЕ позиции — существующим механизмом.

    Не обратной командой: «две правки складываются в ноль» зелено и у команды,
    пишущей мимо аудита. Предмет — обратный дифф из ``audit.change_log``, и он
    применяется по одной строке за оператор: транспозиция в обратную сторону
    проходит через то же состояние с совпавшими позициями, что и прямая, только
    теперь ДВУМЯ операторами. Без отложенной проверки внутри транзакции отката
    это ``UniqueViolation`` — замер 2 плана ``10-02``
    (``test_a_two_statement_swap_needs_the_deferred_lever``).
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    await login(client, pipelines.admin)

    moved = await reorder_stage(client, pipeline_id, stages["Переговоры"], "down")
    assert moved.status_code == 200, moved.text
    assert order_of(owner, pipeline_id) == [
        ("Первый контакт", 1),
        ("Согласование", 2),
        ("Переговоры", 3),
        ("Договор", 4),
    ]

    await revert_in_one_transaction(migrated_db, int(moved.json()["action_id"]))

    assert order_of(owner, pipeline_id) == list(zip(FOUR_STAGES, (1, 2, 3, 4), strict=True)), (
        "обратный дифф обязан вернуть исходный порядок целиком"
    )


async def test_a_reorder_never_reuses_the_slot_of_an_archived_stage(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Архивированная стадия свой слот не отпускает; перестановка живых его не занимает.

    Уникальность позиции НЕ частичная (отложенность выразима только
    констрейнтом, а констрейнт не бывает частичным — ``10-02``). Значит после
    архивации третьей из четырёх живые стоят на ``1, 2, 4``, и запись плотных
    ``1, 2, 3`` заняла бы слот архивированной — ``UniqueViolation`` на первом
    же нажатии после первой же архивации. Чистая ``reorder`` отдаёт ПОРЯДОК;
    обработчик раздаёт его по СУЩЕСТВУЮЩИМ слотам живых стадий по возрастанию.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    owner.execute(
        "update app.stage set archived_at = now() where id = %s", (stages["Согласование"],)
    )
    await login(client, pipelines.admin)

    moved = await reorder_stage(client, pipeline_id, stages["Договор"], "up")
    assert moved.status_code == 200, moved.text
    assert order_of(owner, pipeline_id) == [
        ("Первый контакт", 1),
        ("Договор", 2),
        ("Переговоры", 4),
    ], "живые обменялись слотами 2 и 4; слот 3 остался за архивированной"

    archived = owner.execute(
        "select position from app.stage where id = %s", (stages["Согласование"],)
    ).fetchone()
    assert archived is not None and int(archived[0]) == 3
