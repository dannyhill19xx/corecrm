"""DEAL-05 / AGENT-17, команда ``deal.move_stage``: ссылка на факт ОБЯЗАТЕЛЬНА АГЕНТУ.

**Все узлы идут через настоящее ASGI-приложение и настоящий PostgreSQL** — по
той же причине, что ``test_deal_commands.py``: свойства, ради которых команда
так устроена, лежат в базе (принадлежность стадии воронке, принадлежность
фрагмента истории клиента, before-образы ``audit.change_log`` с
``changed_cols``, сквозная идемпотентность шины по ``Idempotency-Key``).

**Что здесь измеряется, а что делается недостижимым.** «У переноса, сделанного
агентом, ФАКТ ЕСТЬ» узлом не доказывается — оно делается недостижимым:
``span_id`` стоит в ``Meta.agent_required``, значит в tool-схеме агента он стоит
в ``required`` (ход без ссылки не собирается) и, сверх того, шина отклоняет
актора-агента без ссылки ДО открытия транзакции — то есть перенос агента без
факта не доезжает даже до журнала.

**У ЧЕЛОВЕКА ссылка необязательна, и это решение уровня фазы (``D-10-12``).**
Роадмап требует факт от АГЕНТА (критерий 3, ``DEAL-05``) и не требует его от
человека, перетаскивающего карточку (критерий 1). Первая редакция команды
(план ``10-10``) сделала поле обязательным ТИПОМ, то есть на обеих поверхностях
сразу, — и закрыла первый критерий фазы целиком: у карточки доски нечем взять
ссылку. Разбор целиком — в докстроке ``deal_move_stage.py``; форма расхождения
— под гейтом ``tests/boundary/test_deal_move_surfaces.py``; здесь измеряется
ПОВЕДЕНИЕ обеих поверхностей на живом контуре.

**Откат — существующим ``action.revert`` через шину**, и звено 8 цепочки
критерия 3 («откат переноса идёт ТЕМ ЖЕ путём, что откат человеческого
действия») закрывается УЗЛОМ на ДВУХ переносах — человеческом и агентском — со
СРАВНЕНИЕМ путей, а не двумя независимыми «откатилось». Урок ``05-18``: «по
построению» без узла неотличимо от «мы так думали».

Фикстуры контура берутся ИМПОРТОМ у ``test_stage_commands`` и
``test_deal_commands`` — ``pipelines`` убирает за собой сделки, стадии и воронки
в нужном порядке; фрагмент истории — ``test_tasks.a_span_of`` (форма ingest:
взаимодействие + строка ленты + фрагмент ``observed``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import AgentSurfaceFieldMissing, CommandBus
from corecrm.app.commands import load_all
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.deal_move_stage import (
    MOVE_CAPABILITY,
    SAME_STAGE,
    SPAN_NOT_OF_THIS_CLIENT,
    STAGE_NOT_OF_THIS_PIPELINE,
    MoveDealStage,
)
from corecrm.app.commands.deal_update import DEAL_UNKNOWN
from corecrm.app.defaults import capabilities_of
from corecrm.app.policy import DEFAULT_POLICY_RULES, NARROWEST
from corecrm.domain.access import Role, capability
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass
from tests.integration import test_agent_shadow, test_auth, test_bus, test_tasks
from tests.integration.test_deal_commands import a_deal, create_deal
from tests.integration.test_stage_commands import action_rows, pipelines, seed_pipeline, seed_stages

Contour = test_auth.Contour
login = test_auth.login
app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
agent_actor_as_seeded = test_agent_shadow.agent_actor_as_seeded
a_span_of = test_tasks.a_span_of
shadow_off = test_tasks.shadow_off

__all__ = ["pipelines"]

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Имя команды — по реестру.
MOVE = "deal.move_stage"

#: Обе колонки, которые пишет перенос, — и ТОЛЬКО они попадают в ``changed_cols``
#: (``updated_at`` — бухгалтерская, триггер ``0004`` её вырезает).
MOVED_COLUMNS: frozenset[str] = frozenset({"stage_id", "stage_entered_at"})


# ---------------------------------------------------------------------------
# Помощники
# ---------------------------------------------------------------------------


async def move_deal(
    http: AsyncClient,
    client_id: uuid.UUID,
    deal_id: uuid.UUID,
    to_stage_id: uuid.UUID,
    *,
    span_id: uuid.UUID | None,
    key: str | None = None,
) -> Any:
    """Перенос через единственный путь записи. ``span_id=None`` — НЕ подавать поле."""
    payload: dict[str, Any] = {
        "deal_id": str(deal_id),
        "client_id": str(client_id),
        "to_stage_id": str(to_stage_id),
    }
    if span_id is not None:
        payload["span_id"] = str(span_id)
    return await send(http, MOVE, payload, key=key or f"deal-move-{uuid.uuid4()}")


def deal_state(
    owner: psycopg.Connection[TupleRow], deal_id: uuid.UUID
) -> tuple[uuid.UUID, datetime, str, Any, str | None]:
    """``(stage_id, stage_entered_at, title, amount, currency)`` одной сделки."""
    row = owner.execute(
        "select stage_id, stage_entered_at, title, amount, currency from app.deal where id = %s",
        (deal_id,),
    ).fetchone()
    assert row is not None, f"сделки {deal_id} нет"
    return (row[0], row[1], str(row[2]), row[3], row[4])


def move_rows(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[str, str, dict[str, Any], int]]:
    """Строки ленты ТОЛЬКО о переносах: ``(tool, body, payload, action_id)``.

    Своя выборка, а не ``test_deal_commands.feed_rows``: фрагмент-факт заводится
    формой ingest, и его строка ленты несёт ``action_id is null`` — общий
    помощник на ней падает. Здесь ``action_id`` у строки переноса не бывает
    пустым по построению (её пишет шина), и это утверждается приведением.
    """
    return [
        (str(row[0]), str(row[1]), dict(row[2]), int(row[3]))
        for row in owner.execute(
            "select tool, body, payload, action_id from public.history_event"
            " where tenant_id = %s and tool = %s order by created_at, id",
            (contour.tenant_id, MOVE),
        )
    ]


def deal_images(
    owner: psycopg.Connection[TupleRow], contour: Contour, deal_id: uuid.UUID
) -> list[tuple[str, int | None, frozenset[str]]]:
    """Образы ``audit.change_log`` ОДНОЙ сделки: ``(op, action_id, changed_cols)``."""
    return [
        (str(row[0]), None if row[1] is None else int(row[1]), frozenset(row[2]))
        for row in owner.execute(
            "select op, action_id, changed_cols from audit.change_log"
            " where table_name = 'app.deal' and tenant_id = %s and row_id = %s order by id",
            (contour.tenant_id, deal_id),
        )
    ]


def journal(
    owner: psycopg.Connection[TupleRow], contour: Contour
) -> list[tuple[int, str, str, int | None, dict[str, Any]]]:
    """Журнал тенанта: ``(id, command, actor_kind, undone_by, params)``."""
    return [
        (int(r[0]), str(r[1]), str(r[2]), None if r[3] is None else int(r[3]), dict(r[4]))
        for r in owner.execute(
            "select id, command, actor_kind, undone_by, params from app.action_log"
            " where tenant_id = %s order by id",
            (contour.tenant_id,),
        )
    ]


def let_the_agent_move_deals(
    conn: psycopg.Connection[TupleRow], contour: Contour, mode: str = "auto"
) -> None:
    """Ревизия политики, разрешающая агенту переносить сделки.

    Нужна потому, что ``deal.move_stage`` приезжает в дефолтном наборе порогов с
    самым узким порогом — строка НАЗВАНА (``policy.DEFAULT_POLICY_RULES``), а не
    выведена из умолчания. Форма и довод — ``test_tasks.let_the_agent_put_tasks``:
    кладёт ревизию ВЛАДЕЛЕЦ, чтобы узел не мерил валидатор ``agent.policy_set``.
    """
    conn.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, false, %s::jsonb, 'deny'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), contour.tenant_id, f'{{"{MOVE}": "{mode}"}}', contour.tenant_id),
    )


async def agent_moves(
    database: Database,
    contour: Contour,
    agent_id: uuid.UUID,
    client_id: uuid.UUID,
    deal_id: uuid.UUID,
    to_stage_id: uuid.UUID,
    span_id: uuid.UUID,
) -> None:
    """Перенос, сделанный АГЕНТОМ, — через шину, с ПРОДУКТОВЫМ набором прав роли.

    ``agent_actor_as_seeded``, а не актор с дописанным правом: узел заодно
    утверждает, что право ``deal:move_stage`` в наборе роли агента ЕСТЬ —
    иначе отказ пришёл бы от ``require_capability``, и звено 8 мерило бы не тот
    рубеж.
    """
    outcome = await CommandBus(database).execute(
        MoveDealStage(
            deal_id=deal_id,
            client_id=ClientId(client_id),
            to_stage_id=to_stage_id,
            span_id=span_id,
        ),
        agent_actor_as_seeded(agent_id, contour.tenant_id),
        idempotency_key=f"agent-move-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", outcome


# ---------------------------------------------------------------------------
# Декларация: три отличия от эталона — и каждое утверждается по реестру
# ---------------------------------------------------------------------------


def test_deal_move_stage_declares_two_surfaces_its_own_right_and_the_observed_class() -> None:
    """``{"api", "agent"}`` РОВНО; ``deal:move_stage``; ``OBSERVED``; субъект — клиент.

    Три отличия от эталона ``document_set_field.py`` (``10-PATTERNS § 2.2б``):
    своё право (не ``deal:update``), класс ``OBSERVED`` (перенос СЛУЧИЛСЯ), и
    субъект-клиент (шина пишет ``history_event`` только ему). ``REVERSIBLE`` без
    компенсации — ``compensations()`` команды не знает.
    """
    registry = load_all()
    assert MOVE in registry, f"{MOVE} не зарегистрирована"
    meta = registry[MOVE].Meta
    assert meta.surfaces == frozenset({"api", "agent"}), meta.surfaces
    assert meta.capability == MOVE_CAPABILITY == "deal:move_stage"
    assert meta.capability != registry["deal.update"].Meta.capability, (
        "право на два действия делает «разрешить агенту двигать» неотличимым от "
        "«разрешить переписывать сумму»"
    )
    assert str(meta.reversibility) == "reversible"
    assert MOVE not in compensations(), (
        "у переноса объявлена компенсация — обратный дифф и есть откат"
    )
    assert meta.subject.kind == "client" and meta.subject.field == "client_id"
    assert meta.idempotency == "required"
    assert meta.feed is not None and meta.feed.record_class is RecordClass.OBSERVED, (
        "перенос СЛУЧИЛСЯ — это наблюдение; derived несёт заголовок ХОДА, а не перенос"
    )


def test_the_move_takes_exactly_four_fields_and_the_fact_is_required_of_the_agent() -> None:
    """Четыре поля; ``span_id`` обязателен ОБЪЯВЛЕНИЕМ поверхности, а не типом.

    Тип поля перестал выражать обязательность (``D-10-12``): требовать факт от
    человека роадмап не просит, а доске нечем его взять. Обязательность агенту
    выражает ``Meta.agent_required`` — и выражает её ДВАЖДЫ, в ``required``
    tool-схемы и в рубеже шины. Форма расхождения целиком — под
    ``tests/boundary/test_deal_move_surfaces.py``; здесь только то, без чего
    остальные узлы этого файла мерили бы не тот предмет.
    """
    command = load_all()[MOVE]
    assert set(command.model_fields) == {"deal_id", "client_id", "to_stage_id", "span_id"}
    assert not command.model_fields["span_id"].is_required(), (
        "span_id снова обязателен ТИПОМ, то есть на обеих поверхностях: перенос с доски "
        "не уходит вовсе, и первый критерий фазы закрыт (D-10-12)"
    )
    assert command.Meta.agent_required == frozenset({"span_id"}), (
        "span_id ушёл из Meta.agent_required: модель СМОЖЕТ предложить ход без ссылки, "
        "а шина примет его — DEAL-05 держится «не должна» вместо «не может»"
    )


def test_the_policy_names_the_move_and_names_it_narrowest() -> None:
    """Строка политики ОБЪЯВЛЕНА, а не выведена из умолчания."""
    assert DEFAULT_POLICY_RULES.get(MOVE) == NARROWEST, (
        "порог deal.move_stage не назван в DEFAULT_POLICY_RULES: у тенанта с "
        "default_mode = auto перенос агента получил бы автономию молча"
    )


def test_the_right_to_move_belongs_to_three_human_roles_and_to_the_agent_by_declaration() -> None:
    """Обе стороны решения о правах — по декларации ``DEFAULT_ROLES``.

    Люди: те же три роли, что ``deal:update``. Агент: право ЕСТЬ — и это
    решение, записанное в ``defaults.py``: без права отказ агенту приходил бы
    от ``require_capability``, а не от порога политики, и строка
    ``deal.move_stage: deny`` была бы недоказуема срывом (довод ``document:update``).
    """
    move = capability(MOVE_CAPABILITY)
    for role in (Role.ADMIN, Role.HEAD, Role.MANAGER):
        assert move in capabilities_of(role), f"{role} без права переноса"
    assert move in capabilities_of(Role.AGENT), (
        "агент без deal:move_stage: перенос откажет ПРАВОМ, а не политикой, и "
        "«выключаем тем же пультом, что всё остальное» перестанет быть правдой"
    )
    assert capability("deal:update") not in capabilities_of(Role.AGENT)
    assert capability("deal:create") not in capabilities_of(Role.AGENT)


# ---------------------------------------------------------------------------
# Отказы: порядок проверок — часть предмета
# ---------------------------------------------------------------------------


async def test_a_human_move_without_a_fact_goes_through_and_lands_in_the_journal(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Человек переносит карточку БЕЗ ссылки на факт — перенос проходит целиком.

    Первый критерий фазы дословно: «Пользователь видит доску стадий,
    **перетаскивает сделку**, видит её сумму и сколько дней она висит на текущей
    стадии». Ссылки на документ-основание у него не спрашивают, и взять её на
    доске негде (``D-10-06``). До ``D-10-12`` этот вызов отвечал ``422``, и
    перенос с доски не проходил ни одним из двух путей.

    Утверждается ВЕСЬ путь, а не код ответа: сделка переехала, ``stage_entered_at``
    сдвинулась, строка ленты написана, и в ней ``span_id`` — ``null``, а НЕ
    строка ``"None"`` и не отсутствующий ключ. Различие несущее: читатель блока
    сделок (``queries/deals.py``) разрешает ``payload ->> 'span_id'`` в
    фрагмент, и текст ``"None"`` дал бы факт-призрак там, где факта нет.
    """
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    before = deal_state(owner, deal_id)

    moved = await move_deal(client, client_id, deal_id, stages["Переговоры"], span_id=None)
    assert moved.status_code == 200, moved.text
    assert moved.json()["outcome"] == "ok"

    after = deal_state(owner, deal_id)
    assert after[0] == stages["Переговоры"], "перенос без ссылки не доехал до домена"
    assert after[1] >= before[1], "stage_entered_at не сдвинулась"
    assert after[2:] == before[2:], "перенос тронул имя, сумму или валюту"

    rows = move_rows(owner, pipelines)
    assert len(rows) == 1, rows
    _tool, _body, payload, action_id = rows[0]
    assert action_id == moved.json()["action_id"]
    assert set(payload) == {"deal_id", "from_stage_id", "to_stage_id", "span_id"}, payload
    assert payload["span_id"] is None, (
        f"неназванная ссылка уехала в бессрочную ленту значением {payload['span_id']!r}: "
        "строка «None» разрешилась бы в несуществующий фрагмент"
    )

    journal_rows = [r for r in journal(owner, pipelines) if r[1] == MOVE]
    assert [(r[0], r[2]) for r in journal_rows] == [(action_id, "human")], journal_rows
    assert journal_rows[0][4]["span_id"] is None, journal_rows


async def test_an_agent_move_without_a_fact_is_refused_before_the_journal(
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    client: AsyncClient,
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Агенту ссылка обязательна, и отказ не оставляет СТРОКИ ЖУРНАЛА.

    Вторая половина ``Meta.agent_required``: ``required`` tool-схемы держит
    только МОДЕЛЬ, а вызов, собранный мимо грамматики или мимо воркера, схемой
    не остановлен. Рубеж стоит в ``CommandBus.execute`` ДО транзакции — и это
    ОТЛИЧИЕ от трёх рубежей актора-агента (необратимость, shadow, политика),
    которые отказывают внутри транзакции и оставляют ``outcome = 'failed'``.

    **Отличие не эстетическое, а несущее:** гейт звена 9
    (``tests/boundary/test_deal_move_provenance.py``) утверждает, что среди
    переносов агента в ``app.action_log`` нет ни одного с пустым ``span_id`` —
    ЛЮБОГО исхода, включая отказ. Рубеж, отказывающий внутри транзакции
    (например, хук ``Meta.authorize``, как у ``task.create``), покрасил бы тот
    гейт собственным отказом.
    """
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    before = deal_state(owner, deal_id)
    shadow_off(monkeypatch)
    let_the_agent_move_deals(owner, pipelines)
    rows_before = action_rows(owner, pipelines)

    unfounded = MoveDealStage(
        deal_id=deal_id, client_id=ClientId(client_id), to_stage_id=stages["Переговоры"]
    )
    with pytest.raises(AgentSurfaceFieldMissing, match="span_id"):
        await CommandBus(database).execute(
            unfounded,
            agent_actor_as_seeded(agent_user, pipelines.tenant_id),
            idempotency_key=f"agent-move-{uuid.uuid4()}",
        )

    assert deal_state(owner, deal_id) == before, "отклонённый перенос тронул сделку"
    assert move_rows(owner, pipelines) == []
    assert action_rows(owner, pipelines) == rows_before, (
        "отказ оставил строку журнала: перенос агента с пустым span_id попал в "
        "app.action_log и красит гейт провенанса (звено 9)"
    )


async def test_a_move_with_a_fact_of_another_client_is_refused(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Фрагмент истории ДРУГОГО клиента — отказ объявленным текстом; сделка на месте."""
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    other = uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (other, pipelines.tenant_id, "ООО «Ветропарк»", "Ветропарк", pipelines.admin.user_id),
    )
    foreign_span = a_span_of(owner, pipelines, other)
    before = deal_state(owner, deal_id)

    refused = await move_deal(
        client, client_id, deal_id, stages["Переговоры"], span_id=foreign_span
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == SPAN_NOT_OF_THIS_CLIENT
    assert deal_state(owner, deal_id) == before

    # Несуществующий фрагмент — ТЕ ЖЕ слова: различить «нет» и «чужой» значило
    # бы сообщить о существовании фрагмента у кого-то ещё.
    missing = await move_deal(
        client, client_id, deal_id, stages["Переговоры"], span_id=uuid.uuid4()
    )
    assert missing.status_code == 400 and missing.json() == refused.json()


async def test_a_move_onto_a_stage_outside_this_pipeline_is_refused(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Стадия другой воронки, убранная стадия и несуществующая — ОДИН текст."""
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    span = a_span_of(owner, pipelines, client_id)
    other_pipeline = seed_pipeline(owner, pipelines, name="Закупки")
    other_stages = seed_stages(owner, pipelines, other_pipeline, ("Заявка",))
    owner.execute("update app.stage set archived_at = now() where id = %s", (stages["Договор"],))
    before = deal_state(owner, deal_id)

    answers = []
    for target in (other_stages["Заявка"], stages["Договор"], uuid.uuid4()):
        answer = await move_deal(client, client_id, deal_id, target, span_id=span)
        assert answer.status_code == 400, answer.text
        answers.append(answer.json())
    assert answers[0] == answers[1] == answers[2]
    assert answers[0]["detail"] == STAGE_NOT_OF_THIS_PIPELINE
    assert deal_state(owner, deal_id) == before


async def test_a_move_onto_the_same_stage_is_refused_by_a_declared_code(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Перенос «никуда» — отказ ``SAME_STAGE``: ни строки ленты, ни образа, ни кнопки «Откатить».

    Решение принято ЯВНО (план ``10-10``): перенос на ту же стадию писал бы
    строку «Стадия изменена» без изменения и кнопку отката, за которой ничего
    не стоит.
    """
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    span = a_span_of(owner, pipelines, client_id)
    before = deal_state(owner, deal_id)
    assert before[0] == stages["Первый контакт"]
    rows_before = action_rows(owner, pipelines)

    refused = await move_deal(client, client_id, deal_id, stages["Первый контакт"], span_id=span)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == SAME_STAGE
    assert deal_state(owner, deal_id) == before
    assert move_rows(owner, pipelines) == []
    assert [i for i in deal_images(owner, pipelines, deal_id) if i[0] == "U"] == []
    # Строка ЖУРНАЛА об отказе — есть: попытка была, и след её полный.
    assert action_rows(owner, pipelines) == rows_before + 1


async def test_a_missing_deal_and_a_deal_of_another_client_answer_with_the_same_words(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сделка под ЧУЖИМ адресом клиента и несуществующая — один статус, одно тело."""
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    other = uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (other, pipelines.tenant_id, "ООО «Ветропарк»", "Ветропарк", pipelines.admin.user_id),
    )
    span_of_other = a_span_of(owner, pipelines, other)
    span = a_span_of(owner, pipelines, client_id)

    misaddressed = await move_deal(
        client, other, deal_id, stages["Переговоры"], span_id=span_of_other
    )
    missing = await move_deal(client, client_id, uuid.uuid4(), stages["Переговоры"], span_id=span)
    assert misaddressed.status_code == 400 and missing.status_code == 400
    assert misaddressed.json() == missing.json()
    assert missing.json()["detail"] == DEAL_UNKNOWN
    assert deal_state(owner, deal_id)[0] == stages["Первый контакт"], "чужой адрес перенёс сделку"


# ---------------------------------------------------------------------------
# Эффект: две колонки, одна строка ленты, один образ; идемпотентность
# ---------------------------------------------------------------------------


async def test_a_move_changes_both_columns_and_writes_one_feed_row(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``stage_id`` И ``stage_entered_at`` меняются; одна строка ленты; ``payload`` — адреса.

    ``stage_entered_at`` ОБНОВЛЯЕТСЯ — в отличие от ``stage.archive`` (``10-04``),
    где сделка приезжает на соседнюю стадию вместе со своей датой. Здесь она
    ЗАШЛА на новую стадию, и «сколько дней висит» (DEAL-04) считается от этого
    момента. Имён стадий в ``payload`` нет: стадии переименовываемы, лента
    бессрочна.
    """
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    span = a_span_of(owner, pipelines, client_id)
    owner.execute(
        "update app.deal set stage_entered_at = now() - interval '12 days' where id = %s",
        (deal_id,),
    )
    before = deal_state(owner, deal_id)

    moved = await move_deal(client, client_id, deal_id, stages["Переговоры"], span_id=span)
    assert moved.status_code == 200, moved.text
    assert moved.json()["outcome"] == "ok"

    after = deal_state(owner, deal_id)
    assert after[0] == stages["Переговоры"]
    assert after[1] > before[1], "stage_entered_at не сдвинулась: «сколько дней висит» соврёт"
    assert after[2:] == before[2:], "перенос тронул имя, сумму или валюту"

    rows = move_rows(owner, pipelines)
    assert len(rows) == 1, rows
    _tool, body, payload, action_id = rows[0]
    assert action_id == moved.json()["action_id"]
    assert body == "Поставка щитов"
    assert set(payload) == {"deal_id", "from_stage_id", "to_stage_id", "span_id"}, payload
    assert payload["from_stage_id"] == str(stages["Первый контакт"])
    assert payload["to_stage_id"] == str(stages["Переговоры"])
    assert payload["span_id"] == str(span)
    assert not any(name in str(payload) for name in stages), "имя стадии уехало в бессрочную ленту"

    (record_class, source_kind, source_id) = owner.execute(
        "select record_class, source_kind, source_id from public.history_event"
        " where tenant_id = %s and action_id = %s",
        (pipelines.tenant_id, action_id),
    ).fetchone()  # type: ignore[misc]
    assert record_class == "observed"
    assert source_kind == "action" and source_id is None, (
        "у строки действия появился адрес источника — фрагменты действия стали разрешимы по ?span="
    )

    # Образ ПЕРЕНОСА — по номеру действия: подготовка узла (владелец сдвинул
    # дату) тоже аудируется, но без действия (`action_id is null`).
    images = [i for i in deal_images(owner, pipelines, deal_id) if i[1] == action_id]
    assert images == [("U", action_id, MOVED_COLUMNS)], images


async def test_a_repeat_with_the_same_idempotency_key_moves_once(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Перевыданное сообщение — один перенос: одна строка журнала, ленты и один образ."""
    client_id, deal_id, stages = await a_deal(client, owner, pipelines)
    span = a_span_of(owner, pipelines, client_id)
    rows_before = action_rows(owner, pipelines)
    key = f"deal-move-{uuid.uuid4()}"

    first = await move_deal(client, client_id, deal_id, stages["Переговоры"], span_id=span, key=key)
    second = await move_deal(
        client, client_id, deal_id, stages["Переговоры"], span_id=span, key=key
    )
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["action_id"] == second.json()["action_id"]
    assert action_rows(owner, pipelines) == rows_before + 1
    assert len(move_rows(owner, pipelines)) == 1
    assert len([i for i in deal_images(owner, pipelines, deal_id) if i[0] == "U"]) == 1


# ---------------------------------------------------------------------------
# Звено 8: откат переноса идёт ТЕМ ЖЕ путём, что откат человеческого действия
# ---------------------------------------------------------------------------

#: Ожидаемый путь отката — ОДИН на оба вида переноса. Кортеж, а не два набора
#: проверок: две независимые проверки «откатилось» зелены и у продукта с двумя
#: разными механизмами.
ONE_PATH: tuple[Any, ...] = (
    "action.revert",  # команда отката — существующая, generic
    "human",  # откатывает ЧЕЛОВЕК; агенту action:revert не выдаётся никогда
    True,  # у переноса выставлен undone_by = действие отката
    (("U", MOVED_COLUMNS),),  # образ отката: один U ровно по двум колонкам, привязан к откату
    True,  # обе колонки вернулись к состоянию «до»
    True,  # имя, сумма, валюта не тронуты
    "action.revert",  # «откатить откат» — тот же механизм
    (("U", MOVED_COLUMNS),),  # и тот же образ
    True,  # сделка снова на целевой стадии
    True,  # у отката выставлен undone_by = повторный откат
)


async def revert_path(
    http: AsyncClient,
    owner: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    deal_id: uuid.UUID,
    move_action_id: int,
    before: tuple[Any, ...],
    target: uuid.UUID,
) -> tuple[Any, ...]:
    """Путь отката ОДНОГО переноса и отката этого отката — как его видят журнал, аудит, домен.

    Форма возвращаемого кортежа — :data:`ONE_PATH`; сравнение кортежей и есть
    утверждение «путь один».
    """

    async def revert(action_id: int) -> int:
        answer = await send(
            http,
            "action.revert",
            {"action_id": action_id, "subject_id": str(client_id)},
            key=f"revert-{uuid.uuid4()}",
        )
        assert answer.status_code == 200, answer.text
        assert answer.json()["outcome"] == "ok"
        return int(answer.json()["action_id"])

    revert_id = await revert(move_action_id)
    rows = {r[0]: r for r in journal(owner, contour)}
    restored = deal_state(owner, deal_id)
    revert_images = tuple(
        (op, cols) for op, a, cols in deal_images(owner, contour, deal_id) if a == revert_id
    )

    redo_id = await revert(revert_id)
    rows_after = {r[0]: r for r in journal(owner, contour)}
    redone = deal_state(owner, deal_id)
    redo_images = tuple(
        (op, cols) for op, a, cols in deal_images(owner, contour, deal_id) if a == redo_id
    )

    return (
        rows[revert_id][1],
        rows[revert_id][2],
        rows[move_action_id][3] == revert_id,
        revert_images,
        restored[:2] == before[:2],
        restored[2:] == before[2:],
        rows_after[redo_id][1],
        redo_images,
        redone[0] == target,
        rows_after[revert_id][3] == redo_id,
    )


async def test_reverting_a_stage_move_goes_the_same_way_as_a_human_action(
    client: AsyncClient,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Звено 8 — узел, а не построение: ДВА переноса, ОДИН путь отката, СРАВНЕНИЕ путей.

    Две сделки одной воронки: одну переносит человек по HTTP, другую — агент
    через шину с продуктовым набором прав. Каждый перенос откатывается
    существующим ``action.revert``, откат откатывается им же, и путь каждого
    (команда, актор, ``undone_by``, образы аудита с ``changed_cols``,
    восстановленные колонки) собирается в кортеж :data:`ONE_PATH`. Утверждается
    РАВЕНСТВО кортежей — а не два независимых «откатилось».

    Проба срывом плана (``span_id`` необязателен) обязана оставить этот узел
    ЗЕЛЁНЫМ: откат тут ни при чём, и это третий факт пробы.
    """
    client_id, deal_h, stages = await a_deal(client, owner, pipelines)
    deal_a = uuid.uuid4()
    created = await create_deal(client, client_id, "Вторая очередь", deal_id=deal_a)
    assert created.status_code == 200, created.text
    span = a_span_of(owner, pipelines, client_id)
    shadow_off(monkeypatch)
    let_the_agent_move_deals(owner, pipelines)

    before_h = deal_state(owner, deal_h)
    human = await move_deal(client, client_id, deal_h, stages["Переговоры"], span_id=span)
    assert human.status_code == 200, human.text
    human_move = int(human.json()["action_id"])

    before_a = deal_state(owner, deal_a)
    await agent_moves(database, pipelines, agent_user, client_id, deal_a, stages["Договор"], span)
    agent_rows = [r for r in journal(owner, pipelines) if r[1] == MOVE and r[2] == "agent"]
    assert len(agent_rows) == 1, agent_rows
    agent_move = agent_rows[0][0]
    # Два переноса РАЗНОГО вида — иначе «путь один» доказан на одном виде.
    kinds = {r[2] for r in journal(owner, pipelines) if r[1] == MOVE}
    assert kinds == {"human", "agent"}, kinds

    human_path = await revert_path(
        client, owner, pipelines, client_id, deal_h, human_move, before_h, stages["Переговоры"]
    )
    agent_path = await revert_path(
        client, owner, pipelines, client_id, deal_a, agent_move, before_a, stages["Договор"]
    )

    assert human_path == ONE_PATH, human_path
    assert agent_path == ONE_PATH, agent_path
    assert human_path == agent_path, (
        f"откат агентского переноса пошёл ДРУГИМ путём, чем откат человеческого: "
        f"{human_path} против {agent_path}"
    )


async def test_reverting_a_factless_human_move_goes_the_very_same_way(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Перенос человека БЕЗ ссылки откатывается ТЕМ ЖЕ путём — тем же кортежем.

    Третий вид переноса рядом с двумя прежними, и узел отдельный намеренно:
    ``D-10-12`` требует доказать, что послабление на человеческой поверхности
    не завело второго механизма отката. Сравнение идёт с той же
    :data:`ONE_PATH`, что у переноса со ссылкой и у переноса агента, — то есть
    утверждается не «откатилось», а «путь ТОТ ЖЕ».

    **Узел не вакуумен и не дублирует соседа:** рядом с бесфактовым переносом
    здесь делается перенос СО ссылкой, и оба пути сравниваются друг с другом.
    Продукт, у которого откат бесфактового переноса пошёл бы своей веткой
    (скажем, спотыкаясь об ``span_id`` в ``params``), покраснел бы именно здесь.

    Проба срывом ``span_id``-как-типа оставляет этот узел КРАСНЫМ на первом же
    переносе (``422``), и это правильно: он про поверхность, а не про откат.
    """
    client_id, deal_h, stages = await a_deal(client, owner, pipelines)
    deal_f = uuid.uuid4()
    created = await create_deal(client, client_id, "Без основания", deal_id=deal_f)
    assert created.status_code == 200, created.text
    span = a_span_of(owner, pipelines, client_id)

    before_h = deal_state(owner, deal_h)
    with_fact = await move_deal(client, client_id, deal_h, stages["Переговоры"], span_id=span)
    assert with_fact.status_code == 200, with_fact.text

    before_f = deal_state(owner, deal_f)
    factless = await move_deal(client, client_id, deal_f, stages["Договор"], span_id=None)
    assert factless.status_code == 200, factless.text

    # Оба переноса — ЧЕЛОВЕЧЕСКИЕ, и различает их ровно наличие ссылки в params:
    # без этой строки узел не знал бы, что мерит два РАЗНЫХ случая.
    params = {r[0]: r[4] for r in journal(owner, pipelines) if r[1] == MOVE}
    assert params[int(with_fact.json()["action_id"])]["span_id"] == str(span)
    assert params[int(factless.json()["action_id"])]["span_id"] is None

    path_with = await revert_path(
        client,
        owner,
        pipelines,
        client_id,
        deal_h,
        int(with_fact.json()["action_id"]),
        before_h,
        stages["Переговоры"],
    )
    path_without = await revert_path(
        client,
        owner,
        pipelines,
        client_id,
        deal_f,
        int(factless.json()["action_id"]),
        before_f,
        stages["Договор"],
    )

    assert path_with == ONE_PATH, path_with
    assert path_without == ONE_PATH, path_without
    assert path_with == path_without, (
        f"откат переноса БЕЗ ссылки пошёл другим путём, чем откат переноса со ссылкой: "
        f"{path_without} против {path_with}"
    )


def _another_card(
    owner: psycopg.Connection[TupleRow], contour: Contour, inn: str, name: str
) -> uuid.UUID:
    """Вторая карточка ТОГО ЖЕ тенанта: у ``seed_client`` ИНН фиксирован.

    ``client_tenant_inn_uq`` — per-tenant уникальность (правило фазы 1), поэтому
    соседняя карточка обязана иметь свой ИНН. Форма — та же, что у
    ``test_agent_feed.a_neighbour_client``.
    """
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, inn, contour.admin.user_id),
    )
    return client_id


async def test_a_move_by_a_fact_of_an_absorbed_card_goes_through(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``CR-02``: скоуп ссылки — ЦЕПОЧКА объединений, а не одна карточка (``D-10-25``).

    ``client.merge`` ``public.content_span`` не переводит: ``subject_id``
    фрагмента поглощённой карточки остаётся ЕЁ идентификатором. До правки
    перенос по такому факту отвечал ``SPAN_NOT_OF_THIS_CLIENT`` — при том, что
    цепочка сделала этот факт ВИДИМЫМ на сохранённой карточке, и ссылка
    обязательна агенту (``Meta.agent_required``).

    Узел утверждает ОБЕ половины: фрагмент цепочки проходит, фрагмент
    ПОСТОРОННЕЙ карточки того же тенанта отвергается прежним текстом. Без второй
    половины правка была бы неотличима от снятия проверки.

    Проба срывом: вернуть ``subject_id = %s`` — узел краснеет
    ``SPAN_NOT_OF_THIS_CLIENT`` на законном переносе.
    """
    keep, deal_id, stages = await a_deal(client, owner, pipelines)
    absorbed = _another_card(owner, pipelines, "7736050003", "Южный Стандарт")
    span_of_absorbed = a_span_of(owner, pipelines, absorbed)

    refused = await move_deal(client, keep, deal_id, stages["Переговоры"], span_id=span_of_absorbed)
    assert refused.status_code == 400, (
        "фрагмент ещё не объединённой карточки принят — узел зелен по построению"
    )
    assert refused.json()["detail"] == SPAN_NOT_OF_THIS_CLIENT

    merged = await send(
        client,
        "client.merge",
        {"keep_id": str(keep), "absorb_id": str(absorbed)},
        key=f"merge-{uuid.uuid4()}",
    )
    assert merged.status_code == 200, merged.text

    moved = await move_deal(client, keep, deal_id, stages["Переговоры"], span_id=span_of_absorbed)
    assert moved.status_code == 200, (
        f"перенос по факту ПОГЛОЩЁННОЙ карточки отклонён: {moved.text}. Цепочка сделала "
        f"факт видимым, а команда осталась на одиночном subject_id"
    )
    assert deal_state(owner, deal_id)[0] == stages["Переговоры"]

    stranger = _another_card(owner, pipelines, "7736050004", "Ветропарк")
    span_of_stranger = a_span_of(owner, pipelines, stranger)
    outside = await move_deal(client, keep, deal_id, stages["Договор"], span_id=span_of_stranger)
    assert outside.status_code == 400, (
        "фрагмент посторонней карточки прошёл: предикат расширили до «любой клиент»"
    )
    assert outside.json()["detail"] == SPAN_NOT_OF_THIS_CLIENT
