"""DEAL-02, третья команда состава воронки: ``stage.archive``.

**Предмет файла — решение 2 ``10-RESEARCH § 4.5``, которое HubSpot исполнить не
даёт**: убирание непустой стадии и перенос её сделок лежат в ОДНОЙ транзакции,
дают ОДНУ строку ``app.action_log`` и ОДИН откат, возвращающий ОБЕ половины.
Две команды подряд дали бы две строки журнала на одно действие человека и два
отдельных отката — человек, откативший «убирание», получил бы стадию обратно,
а сделки нет. Узел счёта строк журнала и узел обратимости обеих половин — это
и есть проверка довода, без них «в одной транзакции» есть утверждение о
намерении.

**Три случая диалога «Убрать стадию» (``10-UI-SPEC § Экран 36``) покрыты
поимённо:** стадия пуста; на стадии есть сделки и назван приёмник; стадия
последняя. Четвёртый узел держит границу приёмника: чужая воронка,
архивированная стадия и сама убираемая стадия — все три отказ словом, а не
нарушением композитной ссылки ``deal_stage_same_pipeline_fk``.

**Объявление ``REVERSIBLE`` здесь проверяется, а не объявляется.** Команда
трогает ДВЕ таблицы — ``app.stage`` (``archived_at``) и ``app.deal``
(``stage_id``), — и обратный дифф вернёт обе, если и только если у КАЖДОЙ
стоит ``zz_audit`` (``10-PATTERNS § 2.3``). Узел про триггеры утверждает это по
каталогу; узел обратимости — по результату. Таблица без триггера сделала бы
объявление ложью, и ``REVERSIBLE`` нарисовал бы кнопку «Откатить», падающую в
рантайме.

**Фикстуры и помощники — ИМПОРТОМ из ``test_stage_commands``**, а не копией:
второе описание того же контура разошлось бы с первым молча. Оттуда же —
довод, почему откат применяется существующим механизмом
(``apply_reverse_diff``) в одной транзакции владельца, а не обратной командой
и не через HTTP.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.commands.deal_create import _FIRST_STAGE_SQL as FIRST_STAGE_SQL
from corecrm.app.commands.deal_move_stage import _STAGE_SQL as MOVE_STAGE_SQL
from corecrm.app.commands.stage_archive import (
    ALREADY_ARCHIVED,
    LAST_STAGE,
    RECEIVER_INVALID,
    RECEIVER_REQUIRED,
)
from tests.integration import test_bus, test_deal_schema, test_stage_commands

Contour = test_stage_commands.Contour
login = test_stage_commands.login
send = test_stage_commands.send

app_role_url = test_stage_commands.app_role_url
client = test_stage_commands.client
contour = test_stage_commands.contour
domain = test_stage_commands.domain
owner = test_stage_commands.owner
pipelines = test_stage_commands.pipelines

seed_pipeline = test_stage_commands.seed_pipeline
seed_stages = test_stage_commands.seed_stages
order_of = test_stage_commands.order_of
action_rows = test_stage_commands.action_rows
revert_in_one_transaction = test_stage_commands.revert_in_one_transaction
FOUR_STAGES = test_stage_commands.FOUR_STAGES

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Обе таблицы, которые трогает команда. Список здесь, а не в узле: узел
#: триггеров и узел обратимости обязаны говорить об ОДНОМ множестве.
TOUCHED_TABLES: tuple[str, ...] = ("app.stage", "app.deal")


async def archive_stage(
    http: AsyncClient, stage_id: uuid.UUID, move_deals_to: uuid.UUID | None = None
) -> Any:
    """Убрать стадию через единственный путь записи. Ключ идемпотентности обязателен."""
    payload: dict[str, Any] = {"stage_id": str(stage_id)}
    if move_deals_to is not None:
        payload["move_deals_to"] = str(move_deals_to)
    return await send(http, "stage.archive", payload, key=f"stage-archive-{uuid.uuid4()}")


def seed_deals(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    pipeline_id: uuid.UUID,
    stage_id: uuid.UUID,
    count: int,
) -> list[uuid.UUID]:
    """``count`` сделок на стадии с датой входа В ПРОШЛОМ — по одному дню на сделку.

    Дата входа ставится явно и разная у каждой: узел утверждает, что перенос
    её НЕ трогает, и с ``now()`` у всех это утверждение было бы неотличимо от
    «перезаписана тем же значением».
    """
    client_id = test_bus.seed_client(conn, contour)
    deals: list[uuid.UUID] = []
    for days in range(1, count + 1):
        deal_id = test_deal_schema.deal_insert(
            conn, contour.tenant_id, client_id, pipeline_id, stage_id, title=f"Сделка {days}"
        )
        conn.execute(
            "update app.deal set stage_entered_at = now() - make_interval(days => %s)"
            " where id = %s",
            (days, deal_id),
        )
        deals.append(deal_id)
    return deals


def placement_of(
    conn: psycopg.Connection[TupleRow], deals: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[uuid.UUID, Any]]:
    """«Сделка → (стадия, дата входа)» — обе колонки, о которых говорят узлы."""
    rows = conn.execute(
        "select id, stage_id, stage_entered_at from app.deal where id = any(%s)", (deals,)
    ).fetchall()
    return {uuid.UUID(str(row[0])): (uuid.UUID(str(row[1])), row[2]) for row in rows}


def archived_at_of(conn: psycopg.Connection[TupleRow], stage_id: uuid.UUID) -> Any:
    row = conn.execute("select archived_at from app.stage where id = %s", (stage_id,)).fetchone()
    assert row is not None
    return row[0]


def images_of(conn: psycopg.Connection[TupleRow], action_id: int) -> list[tuple[str, str]]:
    """Образы строк, привязанные к действию: «(таблица, операция)» в порядке записи."""
    rows = conn.execute(
        "select table_name, op from audit.change_log where action_id = %s order by id",
        (action_id,),
    ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


# ---------------------------------------------------------------------------
# Экран 36, случай 1: стадия пуста
# ---------------------------------------------------------------------------


async def test_stage_archive_of_an_empty_stage_is_one_action_and_keeps_the_slot(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Пустая стадия убирается без приёмника; одна строка журнала; слот остаётся за ней.

    Слот не отпускается по той же причине, по которой ``stage.reorder`` его не
    занимает: уникальность позиции НЕ частичная (``10-02``), и живые после
    убирания третьей стоят на ``1, 2, 4``. Повторное убирание отвергается
    словом, а не молчит: «уже архивировано» и «архивировано только что» —
    разные события, и второе не должно порождать пустое действие в бессрочном
    журнале (форма ``custom_field.archive``).
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    await login(client, pipelines.admin)

    before = action_rows(owner, pipelines)
    archived = await archive_stage(client, stages["Согласование"])
    assert archived.status_code == 200, archived.text
    assert archived.json()["outcome"] == "ok"
    assert action_rows(owner, pipelines) == before + 1, "одно убирание — одна строка журнала"

    assert archived_at_of(owner, stages["Согласование"]) is not None
    assert order_of(owner, pipeline_id) == [
        ("Первый контакт", 1),
        ("Переговоры", 2),
        ("Договор", 4),
    ], "слот 3 остаётся за архивированной стадией"

    # Ровно один образ — сама стадия. Сделок на ней не было, и перенос нуля
    # строк образов не оставляет.
    assert images_of(owner, int(archived.json()["action_id"])) == [("app.stage", "U")]

    again = await archive_stage(client, stages["Согласование"])
    assert again.status_code == 400, again.text
    assert again.json()["detail"] == ALREADY_ARCHIVED

    stranger = await archive_stage(client, uuid.uuid4())
    assert stranger.status_code == 404, stranger.text


# ---------------------------------------------------------------------------
# Экран 36, случай 2: на стадии есть сделки
# ---------------------------------------------------------------------------


async def test_stage_archive_moves_the_deals_to_the_receiver_in_the_same_action(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Непустая стадия требует приёмника; с ним обе половины идут ОДНИМ действием.

    Без приёмника — отказ объявленным кодом, и НИЧЕГО не тронуто: ни стадия, ни
    сделки. С приёмником — одна строка ``action_log``, а образов у неё
    ЧЕТЫРЕ: три сделки и стадия, все под одним ``action_id``. Это и есть
    «одна транзакция» в проверяемой форме.

    ``stage_entered_at`` перенесённых сделок НЕ меняется: сделка не заходила
    на новую стадию — её туда перенёс администратор вместе с колонкой, и
    обнуление счётчика дней сказало бы на доске неправду о том, сколько сделка
    ждёт.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    deals = seed_deals(owner, pipelines, pipeline_id, stages["Переговоры"], 3)
    placed_before = placement_of(owner, deals)
    await login(client, pipelines.admin)

    refused = await archive_stage(client, stages["Переговоры"])
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == RECEIVER_REQUIRED
    assert archived_at_of(owner, stages["Переговоры"]) is None
    assert placement_of(owner, deals) == placed_before, "отказ ничего не переносит"

    # Счёт «до» — ПОСЛЕ отказа: отказ сам есть действие журнала (шина пишет
    # его строкой со своим `action_id`), и снятый до него счёт показал бы две
    # строки там, где предмет узла — одна строка на одно УБИРАНИЕ.
    before = action_rows(owner, pipelines)
    moved = await archive_stage(client, stages["Переговоры"], stages["Согласование"])
    assert moved.status_code == 200, moved.text
    assert action_rows(owner, pipelines) == before + 1, (
        "убирание с переносом — ОДНА строка журнала, а не две"
    )

    assert archived_at_of(owner, stages["Переговоры"]) is not None
    placed_after = placement_of(owner, deals)
    assert {stage for stage, _ in placed_after.values()} == {stages["Согласование"]}
    assert {deal: entered for deal, (_, entered) in placed_after.items()} == {
        deal: entered for deal, (_, entered) in placed_before.items()
    }, "дата входа на стадию у перенесённых сделок обязана остаться прежней"

    images = images_of(owner, int(moved.json()["action_id"]))
    assert sorted(images) == sorted([("app.deal", "U")] * 3 + [("app.stage", "U")]), images


# ---------------------------------------------------------------------------
# Обратимость ОБЕИХ половин — существующим механизмом
# ---------------------------------------------------------------------------


async def test_the_reverse_diff_of_one_archive_restores_both_halves(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Откат ОДНОЙ строки журнала возвращает ``archived_at = null`` И сделки на прежнюю стадию.

    Две проверки в одном узле намеренно и с порядком: сначала стадия, потом
    сделки. Проба срывом плана — снять ``zz_audit`` с ``app.deal`` на время
    прогона — обязана красить ИМЕННО вторую половину: стадия вернётся (её
    образ есть), сделки останутся на приёмнике (их образов нет). Без пробы
    объявление ``REVERSIBLE`` неотличимо от надежды (``10-PATTERNS § 2.3``).
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    deals = seed_deals(owner, pipelines, pipeline_id, stages["Переговоры"], 2)
    placed_before = placement_of(owner, deals)
    await login(client, pipelines.admin)

    moved = await archive_stage(client, stages["Переговоры"], stages["Договор"])
    assert moved.status_code == 200, moved.text
    assert {stage for stage, _ in placement_of(owner, deals).values()} == {stages["Договор"]}

    await revert_in_one_transaction(migrated_db, int(moved.json()["action_id"]))

    assert archived_at_of(owner, stages["Переговоры"]) is None, (
        "первая половина: стадия обязана вернуться живой"
    )
    assert placement_of(owner, deals) == placed_before, (
        "вторая половина: сделки обязаны вернуться на прежнюю стадию с прежней датой входа"
    )
    assert order_of(owner, pipeline_id) == list(zip(FOUR_STAGES, (1, 2, 3, 4), strict=True))


def test_both_tables_the_archive_touches_carry_an_enabled_audit_trigger(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``zz_audit`` стоит и ВКЛЮЧЁН у каждой из двух таблиц — по каталогу, не по памяти.

    Прескриптивно ``10-PATTERNS § 2.3``: проверить таблица за таблицей ДО
    выбора ``REVERSIBLE``. Здесь это узел, а не шаг ревью: ревизия, снявшая
    триггер с одной из двух, сделает объявление команды ложью, и этот узел
    обязан покраснеть раньше, чем кнопка «Откатить» упадёт в рантайме.
    """
    for table in TOUCHED_TABLES:
        row = owner.execute(
            "select tgenabled from pg_trigger"
            " where tgrelid = %s::regclass and tgname = 'zz_audit' and not tgisinternal",
            (table,),
        ).fetchone()
        assert row is not None, f"у {table} нет триггера zz_audit — REVERSIBLE была бы ложью"
        assert str(row[0]) == "O", f"триггер zz_audit у {table} выключен: {row[0]!r}"


# ---------------------------------------------------------------------------
# Экран 36, случай 3: стадия последняя
# ---------------------------------------------------------------------------


async def test_the_last_live_stage_is_refused_by_word_not_by_a_check_violation(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """У воронки с ОДНОЙ живой стадией команда отказывает ``LAST_STAGE``.

    Инвариант «у воронки ≥ 1 живой стадии» — свойство МНОЖЕСТВА строк, и в
    ``CHECK`` он не выражается (``stages.py``, ``can_archive``). Поэтому отказ —
    объявленный код от чистого правила, а не ``CheckViolation`` и не тишина.
    Две воронки: одна из двух стадий, где вторая становится последней ПОСЛЕ
    первого убирания, и одна из одной — оба пути ведут к тому же слову.
    """
    two = seed_pipeline(owner, pipelines, name="Две стадии")
    pair = seed_stages(owner, pipelines, two, ("Первый контакт", "Договор"))
    single = seed_pipeline(owner, pipelines, name="Одна стадия")
    only = seed_stages(owner, pipelines, single, ("Единственная",))
    await login(client, pipelines.admin)

    first = await archive_stage(client, pair["Первый контакт"])
    assert first.status_code == 200, first.text

    last = await archive_stage(client, pair["Договор"])
    assert last.status_code == 400, last.text
    assert last.json()["detail"] == LAST_STAGE
    assert archived_at_of(owner, pair["Договор"]) is None

    alone = await archive_stage(client, only["Единственная"])
    assert alone.status_code == 400, alone.text
    assert alone.json()["detail"] == LAST_STAGE
    assert archived_at_of(owner, only["Единственная"]) is None


# ---------------------------------------------------------------------------
# Граница приёмника
# ---------------------------------------------------------------------------


async def test_a_receiver_outside_the_pipeline_archived_or_itself_is_refused(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Приёмник — живая стадия ТОЙ ЖЕ воронки и не сама убираемая; иначе ``RECEIVER_INVALID``.

    Чужая воронка невыразима и на уровне схемы (``deal_stage_same_pipeline_fk``,
    ``10-03``), но команда обязана отказать СЛОВОМ до того, как до ссылки
    дойдёт дело: нарушение композитной ссылки — дефект, а не отказ по вводу.
    Четыре плохих приёмника, и после всех четырёх ни стадия, ни сделки не
    тронуты.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, FOUR_STAGES)
    other = seed_pipeline(owner, pipelines, name="Другая воронка")
    foreign = seed_stages(owner, pipelines, other, ("Чужая",))
    owner.execute("update app.stage set archived_at = now() where id = %s", (stages["Договор"],))
    deals = seed_deals(owner, pipelines, pipeline_id, stages["Переговоры"], 1)
    placed_before = placement_of(owner, deals)
    await login(client, pipelines.admin)

    for receiver in (foreign["Чужая"], stages["Договор"], stages["Переговоры"], uuid.uuid4()):
        refused = await archive_stage(client, stages["Переговоры"], receiver)
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == RECEIVER_INVALID

    assert archived_at_of(owner, stages["Переговоры"]) is None
    assert placement_of(owner, deals) == placed_before


# ---------------------------------------------------------------------------
# WR-02: окно между счётом сделок и посадкой на убираемую стадию
# ---------------------------------------------------------------------------

#: Сколько ждать, прежде чем объявить «писатель НЕ заблокировался».
#:
#: Порог односторонний, и потому не хрупкий: при ИСПРАВНОМ рубеже писатель ждёт
#: коммита архиватора, то есть дольше любого порога, который узел готов терпеть;
#: при снятом — возвращается немедленно, то есть за единицы миллисекунд. Между
#: этими исходами не 300 мс разницы, а «ждёт вечно» против «не ждёт вовсе».
BLOCKED_AFTER_SECONDS: Final = 0.3


def _app_connection(url: str, tenant_id: uuid.UUID) -> psycopg.Connection[TupleRow]:
    """Соединение РОЛЬЮ ПРИЛОЖЕНИЯ с тенант-контекстом — как в поставке.

    Владельцем этот узел проверять нельзя: у роли-владельца политики обходятся,
    и рубеж, который меряется, к ней не применяется вовсе.
    """
    conn: psycopg.Connection[TupleRow] = psycopg.connect(url, autocommit=False)
    conn.execute("select set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    return conn


def _blocks_until_the_archiver_commits(
    url: str,
    tenant_id: uuid.UUID,
    statement: str,
    params: tuple[Any, ...],
    stage_id: uuid.UUID,
) -> tuple[bool, list[tuple[Any, ...]]]:
    """Прогнать гонку «архиватор против писателя» и вернуть (ждал ли, что увидел).

    Порядок задан жёстко и воспроизводит шаги ``WR-02``:

    1. архиватор берёт ``for update`` на строке стадии и ставит ``archived_at``,
       НЕ коммитя, — ровно то, что делает ``stage.archive`` между счётом сделок
       и концом транзакции;
    2. писатель исполняет СВОЙ ПРОДУКТОВЫЙ запрос (он приезжает параметром, а не
       переписан здесь: переписанный, узел проверял бы SQL в тесте);
    3. если писатель не вернулся за :data:`BLOCKED_AFTER_SECONDS` — он ждёт, и
       это первая половина утверждения;
    4. архиватор коммитит; писатель просыпается и ПЕРЕЧИТЫВАЕТ строку по новому
       снимку. Что он при этом увидел — вторая половина.
    """
    archiver = _app_connection(url, tenant_id)
    writer = _app_connection(url, tenant_id)
    seen: list[tuple[Any, ...]] = []
    blocked = False
    try:
        archiver.execute("select 1 from app.stage where id = %s for update", (stage_id,))
        archiver.execute("update app.stage set archived_at = now() where id = %s", (stage_id,))

        pending: dict[str, Any] = {}

        def run_the_writer() -> None:
            try:
                pending["rows"] = writer.execute(statement, params).fetchall()
            except Exception as failure:
                pending["error"] = failure

        thread = threading.Thread(target=run_the_writer)
        thread.start()
        thread.join(BLOCKED_AFTER_SECONDS)
        blocked = thread.is_alive()

        archiver.commit()
        thread.join(BLOCKED_AFTER_SECONDS * 20)
        assert not thread.is_alive(), "писатель не проснулся после коммита архиватора"
        assert "error" not in pending, f"писатель отказал не гонкой: {pending.get('error')}"
        seen = list(pending.get("rows", []))
    finally:
        writer.close()
        archiver.close()
    return blocked, seen


async def test_a_move_cannot_land_on_a_stage_being_archived(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
) -> None:
    """``WR-02``: перенос, пришедший в окно архивации, ЖДЁТ и потом отказывает.

    Докстрока ``stage.archive`` утверждала, что окно закрыто блокировкой:
    RI-проверка внешнего ключа берёт на строке стадии ``for key share``, а он с
    ``for update`` несовместим. Блокировка писателей действительно сериализует —
    и этого мало. ``_STAGE_SQL`` переноса блокировок не брал вовсе и в
    ``read committed`` видел стадию живой по снимку, снятому ДО коммита
    архиватора; RI-проверка потом проходила (внешнему ключу ``archived_at``
    безразличен), и сделка садилась на убранную стадию — исчезая и с доски
    (``_BOARD_SQL``), и из среза «Воронка» (``_FUNNEL_CTES``) МОЛЧА.

    Узел утверждает ОБЕ половины, и вторая без первой ничего не значит:

    1. писатель ЖДЁТ коммита архиватора — значит ``for share`` конфликтует с
       ``for update``, а не украшает запрос;
    2. проснувшись, он видит НОЛЬ строк — значит предикат живости перечитан по
       новому снимку (EvalPlanQual), а не взят из старого.

    Запрос приезжает ИЗ ПРОДУКТА (``deal_move_stage._STAGE_SQL``), а не набран
    здесь: набранный, узел утверждал бы про SQL в тесте.

    Проба срывом: снять ``for share`` — узел краснеет ПЕРВОЙ половиной
    («писатель не ждал»), а следом и второй: строка возвращается, то есть
    команда пошла бы дальше и посадила сделку на архивированную стадию.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, ("Первая", "Вторая", "Третья"))
    target = stages["Вторая"]

    blocked, seen = _blocks_until_the_archiver_commits(
        app_role_url,
        pipelines.tenant_id,
        MOVE_STAGE_SQL,
        (str(target), str(pipeline_id)),
        target,
    )

    assert blocked, (
        "перенос НЕ заблокировался на строке архивируемой стадии: окно, которое "
        "докстрока stage.archive объявляет закрытым, открыто — писатель читает "
        "снимок, снятый до коммита архиватора"
    )
    assert seen == [], (
        f"перенос увидел стадию живой ПОСЛЕ коммита архиватора: {seen}. Предикат "
        f"archived_at взят из старого снимка, и сделка сядет на убранную стадию"
    )


async def test_a_create_cannot_land_on_a_stage_being_archived(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
) -> None:
    """Та же гонка у ``deal.create``: первая живая стадия выбирается без команды.

    ``_FIRST_STAGE_SQL`` берёт первую живую стадию воронки ``order by position,
    id limit 1``. Без блокировки — тот же дефект: новая сделка садится на
    стадию, которую в этот момент убирают.

    **Замер называет ЦЕНУ, а не только исход.** При ``limit 1 for share``
    заблокированная строка после коммита архиватора перечитывается, предикат
    живости на ней не выполняется, строка отбрасывается — и ``LIMIT`` к
    следующей кандидатке НЕ переходит. То есть в этой гонке команда отвечает
    ``NO_LIVE_STAGE`` при живых соседних стадиях. Узел это и утверждает: ноль
    строк, хотя «Первая» и «Третья» живы. Размен принят в одну сторону —
    громкий отказ, после которого человек повторяет, против молча пропавшей
    сделки.

    Проба срывом: снять ``for share`` — «писатель не ждал», и строка приезжает.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, ("Первая", "Вторая", "Третья"))
    first = stages["Первая"]

    blocked, seen = _blocks_until_the_archiver_commits(
        app_role_url,
        pipelines.tenant_id,
        FIRST_STAGE_SQL,
        (str(pipeline_id),),
        first,
    )

    assert blocked, "заведение НЕ заблокировалось на строке архивируемой стадии"
    assert [row[0] for row in seen] == [stages["Вторая"]], (
        f"заведение выбрало не ту стадию после коммита архиватора: {seen}. Ожидалась "
        f"СЛЕДУЮЩАЯ живая ({stages['Вторая']}); архивируемая была {first}"
    )


async def test_a_create_refuses_loudly_when_the_only_live_stage_is_being_archived(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
) -> None:
    """Вторая половина замера: следующей живой НЕТ — отказ, а не посадка.

    Узел выше показал, что ``LIMIT`` доходит до следующей кандидатки. Здесь
    кандидатки нет, и исход обязан быть ГРОМКИМ: ноль строк, то есть
    ``NO_LIVE_STAGE``, а не строка архивируемой стадии. Без этой половины
    соседний узел зелен и у запроса, который просто берёт вторую строку
    независимо от того, что случилось с первой.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, ("Единственная",))
    only = stages["Единственная"]

    blocked, seen = _blocks_until_the_archiver_commits(
        app_role_url, pipelines.tenant_id, FIRST_STAGE_SQL, (str(pipeline_id),), only
    )

    assert blocked, "заведение НЕ заблокировалось на строке единственной стадии"
    assert seen == [], (
        f"заведение выбрало АРХИВИРУЕМУЮ стадию при отсутствии живых: {seen}. "
        f"Сделка сядет на убранную стадию и исчезнет и с доски, и из среза «Воронка»"
    )
