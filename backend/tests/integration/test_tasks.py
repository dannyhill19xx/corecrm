"""TASK-01/02/03: задача — обычный домен, и ничего агент-специфичного в ней нет.

Полоса держит ТРИ утверждения, и каждое куплено отдельно:

* задача ставится и закрывается КОМАНДАМИ, обе обратимы generic-механизмом;
* задача агента обязана назвать факт, из которого выросла, а задача человека —
  нет: человек и есть источник;
* «на сегодня» и «просроченные» отдаются ОДНИМ запросом под видимостью
  спрашивающего, а не фильтром в Python.

**Развилка субъекта решена доводом, и узел ниже её сторожит.**
``Subject("client", "client_id")`` даёт строку ленты (``bus._run`` пишет её
только субъектам-клиентам) и generic-откат (``revert_conflict._TARGET_SQL``
знает ровно два вида субъекта — ``client`` и ``user``) БЕСПЛАТНО. Субъект-задача
потребовал бы третьего вида в откатчике, снятия его ограничения и новой ветки
записи ленты — то есть правки механики фазы 1 ради формы, которая ничего не
добавляет.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm import cli as cli_module
from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.task_close import ALREADY_CLOSED, CloseTask
from corecrm.app.commands.task_create import (
    AGENT_TASK_WITHOUT_A_FACT,
    DUE_AT_NAIVE,
    EMPTY_TITLE,
    SPAN_UNKNOWN,
    CreateTask,
)
from corecrm.app.defaults import capabilities_of
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.access import Role
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass
from corecrm.settings import get_settings
from tests.integration import test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
agent_actor_with_caps = test_agent_shadow.agent_actor_with_caps
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право поставить задачу. Есть и у людей, и у агента: поручение — это обычная
#: работа с записями, а не разрушающая операция и не управление людьми.
TASK_CREATE = "task:create"

#: Право закрыть задачу. ТОЛЬКО у людей. Агент чужие задачи не закрывает: он их
#: ставит, а «сделано» говорит тот, кто делал.
TASK_CLOSE = "task:close"

#: Право завести заметку — нужно ради СПАНА: фрагмент первоисточника берётся у
#: настоящей записи истории, а не вставляется в обход.
NOTE_CREATE = "note:create"

#: Право откатить действие. Откатывает ЧЕЛОВЕК, и агенту оно не выдаётся никогда.
ACTION_REVERT = "action:revert"

#: Сколько имён видит модель в tool-блоке ПОСЛЕ появления ``task.create``.
#:
#: Число записано, а не подразумевается: блок tool-схем обязан быть стабильным
#: префиксом, и рост его — ПЕРЕСТРОЙКА префикса, оплачиваемая холодным prefill'ом
#: (замер — план ``06-21``). Цепочка: восемь имён держала фаза 5, девятым стал
#: ``email.draft`` (``06-07``), десятым — ``client.set_brief`` (``06-09``),
#: одиннадцатым — ``task.create``. Порядок блока — по имени, и новое имя встаёт
#: МЕЖДУ ``email.send`` и ``triage.attach`` — то есть ВНУТРЬ блока, сдвигая
#: ЧЕТЫРЕ имени ``triage.*``. Это перестройка стабильного префикса, а не
#: дописывание в хвост, и цена её измеряется планом ``06-21``.
#: **ДВЕНАДЦАТОЕ имя приехало планом `08-08` (`document.set_field`).** Рост блока
#: — решение, а не следствие: он оплачивается ТОКЕНАМИ стабильного префикса, и
#: цена измерена планом `06-21` (+476 токенов дали −0.2 с, что неотличимо от
#: разброса между соседними прогонами; запас `n_ctx` — около 26 команд при 159
#: токенах на команду). Число правится РУКАМИ ровно затем, чтобы решение было
#: видно в диффе.
#: **ТРИНАДЦАТОЕ имя приехало планом `10-10` (`deal.move_stage`, DEAL-05).** Та
#: же цена и тот же довод: блок планируется ПО ТОКЕНАМ (запас ~26 команд), и
#: имя встаёт ВНУТРЬ блока — между `client.update_fields` и
#: `document.set_field`, сдвигая всё, что после. Правка руками, решение в диффе.
#: **ЧЕТЫРНАДЦАТОЕ имя приехало планом `12.2-07` — блок вырос на `task.move_stage`**
#: (критерий 4 § Phase 12.2). Та же цена и тот же довод: блок планируется ПО ТОКЕНАМ
#: (запас ~26 команд), и имя встаёт ВНУТРЬ блока — сразу за `task.create`, перед
#: `triage.attach`, сдвигая четыре `triage.*`. Агенту — только рабочие этапы, без
#: выбора места (C4). Предел слоя заказчика 13 → 12 (`layer.LAYER_TOOL_LIMIT`, узел
#: `test_layer_tool_budget.py`). Правка руками, решение в диффе.
TOOL_BLOCK_NAMES = 14

TITLE = "Позвонить по срокам приёмки этапа 2"


@pytest.fixture(autouse=True)
def _settings_cache_is_clean() -> Any:
    """Умолчание полосы — shadow ВКЛЮЧЁН, как в контуре без настройки."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def shadow_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Снять shadow — переключатель ПРОЦЕССА, умолчание которого «включён».

    Снимается ЯВНО и каждым узлом себе: право записи выдаётся в контуре, где
    shadow остаётся рубежом, и узел, молча пользующийся снятым, не сказал бы,
    что мерит.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()


def tasks_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Задачи тенанта — ДОМЕННАЯ таблица, а не журнал о ней."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, client_id, title, due_at, assignee_user_id, span_id, closed_at"
            "  from app.task where tenant_id = %s order by due_at, id",
            (tenant_id,),
        )
    ]


def a_moment(days: int = 0) -> datetime:
    """Момент со смещением в сутках от сейчас — всегда с зоной.

    Наивный момент команда отвергает (``DUE_AT_NAIVE``), и это правило фазы 1
    (``access.grant``): смещение, приехавшее из браузера, обязано быть названо, а
    не додумано часовым поясом сервера.
    """
    return datetime.now(UTC) + timedelta(days=days)


def a_span_of(
    owner_conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
) -> uuid.UUID:
    """Фрагмент первоисточника этого клиента — письмо, его строка ленты и нарезка.

    Форма ровно та, которую кладёт ingest: ``public.interaction`` +
    ``public.history_event`` с заполненным ``source_id`` + ``public.content_span``
    с тем же ``source_id``. Три строки, а не одна, потому что провенанс
    (``history_feed.span_provenance``) разрешает фрагмент ЧЕРЕЗ ленту: пара
    ``(source_kind, source_id)`` и есть связь.

    **Заметка на эту роль НЕ годится, и это замер, а не вкус.** Строку ленты
    заметки пишет шина, и ``source_id`` в ней остаётся пустым — но НЕ потому,
    что шина не умеет: с плана ``08-07`` умеет и у ``document.attach`` пишет
    (``bus._FEED_SQL``, четырнадцать колонок). У заметки адрес не подаётся
    ОСОЗНАННО: ``"note"`` объявлен членом
    ``FEED_SOURCE_KINDS_AWAITING_AN_ADDRESS``, потому что обе выборки провенанса
    на вид источника не ключуются, и подача адреса заметке включила бы
    разрешение её фрагментов по ``?span=`` побочным эффектом — ровно то, что
    этот помощник объявляет невозможным. Запись — ``D-08-13``.

    **Условие возврата названо там же:** в день, когда заметка получит адрес,
    этот помощник можно будет строить из неё, а не из письма, — и переписать его
    придётся вместе с объявлением.
    """
    interaction_id = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(days=30)
    subject = "Сроки приёмки этапа 2"
    quote = "…готовы сдвинуть приёмку на две недели…"
    owner_conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (
            interaction_id,
            contour.tenant_id,
            client_id,
            occurred_at,
            subject,
            "Готовы сдвинуть приёмку на две недели и подписать допсоглашение.",
        ),
    )
    owner_conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', null, 'observed', %s, %s)",
        (uuid.uuid4(), contour.tenant_id, client_id, occurred_at, interaction_id, subject, quote),
    )
    span_id = uuid.uuid4()
    owner_conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version,"
        "  subject_id, record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'interaction', %s, 1, '2', %s, 'observed', 0, %s, %s, %s)",
        (span_id, contour.tenant_id, interaction_id, client_id, len(quote), quote, quote),
    )
    return span_id


def let_the_agent_put_tasks(
    conn: psycopg.Connection[TupleRow], contour: Contour, mode: str = "auto"
) -> None:
    """Ревизия политики, разрешающая агенту ставить задачи.

    **Нужна потому, что ``task.create`` приезжает в дефолтном наборе порогов с
    самым узким порогом** (``policy.DEFAULT_POLICY_RULES``, строка названа планом
    ``06-15``; до него команда брала то же значение умолчанием). Это не пробел
    плана, а прецедент ``client.set_brief``: новая agent-команда приезжает
    запрещённой, и открывает её администратор — то есть рубеж держит СТРОКА
    политики, а не её отсутствие.

    Кладёт ревизию ВЛАДЕЛЕЦ, а не продуктовая команда, и это та же обстановка,
    в которую добор ``06-07`` увёл опасные пробы: ``agent.policy_set`` проверяет
    ДЕЙСТВУЮЩИЙ вердикт, и ставить политику ею значило бы мерить валидатор, а не
    предмет узла. Для ``REVERSIBLE``-команды ``auto`` валидатор и так принимает —
    путь выбран ради независимости узла от чужого рубежа, а не ради обхода.
    """
    conn.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, false, %s::jsonb, 'deny'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), contour.tenant_id, f'{{"task.create": "{mode}"}}', contour.tenant_id),
    )


def _task(client_id: uuid.UUID, assignee: uuid.UUID, **overrides: Any) -> CreateTask:
    """Минимальная валидная задача человека: что, кому и к какому сроку."""
    payload: dict[str, Any] = {
        "client_id": ClientId(client_id),
        "title": TITLE,
        "due_at": a_moment(),
        "assignee_user_id": assignee,
    }
    payload.update(overrides)
    return CreateTask(**payload)


# ---------------------------------------------------------------------------
# Декларации: развилка субъекта и состав поверхностей
# ---------------------------------------------------------------------------


def test_the_declaration_of_task_create_says_client_subject_reversible_and_derived() -> None:
    """Пять утверждений декларации, и каждое куплено отдельно.

    ``Subject("client", "client_id")`` — не эстетика: шина пишет строку ленты
    только субъектам-клиентам, а generic-откат требует того же вида субъекта.
    Субъект-задача потребовал бы третьего вида в ``_TARGET_SQL``, снятия
    ограничения откатчика и новой ветки записи ленты.

    ``record_class = DERIVED`` объявлен ЯВНО: задача, поставленная агентом, —
    вывод, а не наблюдение (``06-UI-SPEC`` § Класс записи), и умолчание
    ``FeedSpec`` (``observed``) сделало бы вывод модели фактом о мире.
    """
    meta = CreateTask.Meta
    assert meta.name == "task.create"
    assert meta.surfaces == frozenset({"api", "agent"})
    assert meta.capability == TASK_CREATE
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id")
    assert meta.idempotency == "required"
    assert meta.feed.record_class is RecordClass.DERIVED
    assert meta.feed.source_kind == "action", (
        "пятое значение закрытого словаря public.history_event.source_kind "
        "не заводится: откат у него односторонний (решения 06-07 и 06-09)"
    )


def test_the_declaration_of_task_close_keeps_the_agent_out() -> None:
    """``task.close`` — только API. Агент чужие задачи не закрывает.

    Право отдельное от ``task:create``: «поручить» и «отчитаться о сделанном» —
    разные действия, и одно право на оба сделало бы постановку задачи
    неотличимой от закрытия чужой.
    """
    meta = CloseTask.Meta
    assert meta.name == "task.close"
    assert meta.surfaces == frozenset({"api"})
    assert meta.capability == TASK_CLOSE
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id")


def test_the_tool_block_grew_to_eleven_names() -> None:
    """Цена в стабильном префиксе — числом, а не словом «выросло».

    ``task.close`` в блок НЕ попадает: она не agent-поверхностная. Одиннадцатым
    именем становится ровно ``task.create``.
    """
    names = [name for name, _ in model_facing_commands()]
    assert len(names) == TOOL_BLOCK_NAMES, f"состав tool-блока: {names}"
    assert "task.create" in names
    assert "task.close" not in names, "агенту показали инструмент закрытия чужих задач"
    assert names == sorted(names), "порядок блока обязан быть по имени — это стабильный префикс"


# ---------------------------------------------------------------------------
# Права: ДАННЫЕ, а не код (Pitfall 8) — половина ПЕРВАЯ, объявление
# ---------------------------------------------------------------------------


def test_the_agent_role_carries_task_create_in_the_code() -> None:
    """Половина ПЕРВАЯ: ``DEFAULT_ROLES`` — источник прав НОВОГО тенанта.

    Отсюда права берут онбординг, сид (``seed/generator.py``) и актор ПРОЦЕССА
    агента (``cli.py``, ``loop.py``), который строит набор В КОДЕ и в базу за ним
    не ходит. Правка только этой половины оставила бы без прав СУЩЕСТВУЮЩИЕ
    контуры; правка только миграции — процесс агента.

    Множество сравнивается ТОЧНОЕ: ``task:close`` у агента был бы правом
    закрывать чужие задачи, и «за компанию» здесь стоит дороже, чем выглядит.
    """
    assert capabilities_of(Role.AGENT) == frozenset(
        {
            "agent_run:record",
            "note:create",
            "client:update",
            "email:draft",
            "email:send",
            "task:create",
            # `digest:send` приехало планом `06-14` (ревизия `0025`) и стоит в
            # точном множестве по тому же правилу, по которому здесь стоят
            # остальные шесть: набор прав агента сравнивается ЦЕЛИКОМ, чтобы
            # седьмое право нельзя было добавить молча.
            "digest:send",
            # `document:update` приехало планом `08-08` (ревизия `0030`) —
            # ВОСЬМОЕ право набора и ВТОРОЕ, которым агент пользуется по выбору
            # модели. Оно НЕ `client:update`: то открывает правку РЕКВИЗИТОВ
            # карточки, а извлечение поля из договора реквизитов не трогает
            # вовсе, и право, покрывающее оба действия, сделало бы «разрешить
            # агенту читать договоры» неотличимым от «разрешить переписывать
            # ИНН». Множество сравнивается ЦЕЛИКОМ ровно затем, чтобы восьмое
            # право нельзя было добавить молча.
            "document:update",
            # `deal:move_stage` приехало планом `10-10` (ревизия `0036`) —
            # ДЕВЯТОЕ право набора и ТРЕТЬЕ, которым агент пользуется по выбору
            # модели. Того же рода, что `document:update`: рубеж держит
            # ПРОВЕНАНС — `deal.move_stage` не принимает переноса без ссылки на
            # наблюдённый фрагмент истории клиента (`span_id` стоит в `required`
            # tool-схемы, DEAL-05). Выдано затем, чтобы строка
            # `deal.move_stage: deny` дефолтной политики была доказуема срывом:
            # без права отказ приходил бы от `require_capability`, а не от
            # политики. `deal:create` и `deal:update` агенту НЕ выданы — у обеих
            # команд нет поверхности `agent` (P10-12), право было бы
            # декоративным. Множество сравнивается ЦЕЛИКОМ ровно затем, чтобы
            # девятое право нельзя было добавить молча.
            "deal:move_stage",
            # `task:move` приехало планом `12.2-01` (ревизия `0055`) — перенос
            # задачи по этапам доски, тем же доводом, что `deal:move_stage`: право
            # даёт ЧЕМ, политика решает, действовать ли; рубеж «только между
            # рабочими этапами» держит команда (решение C4 фазы 12.2).
            "task:move",
        }
    )


def test_every_human_role_carries_both_task_rights_in_the_code() -> None:
    """Люди ставят и закрывают. Ролей людей три (D-16), и проверяются все три."""
    for role in (Role.MANAGER, Role.HEAD, Role.ADMIN):
        capabilities = capabilities_of(role)
        assert TASK_CREATE in capabilities, f"роль {role.value} не умеет ставить задачи"
        assert TASK_CLOSE in capabilities, f"роль {role.value} не умеет закрывать задачи"


def test_a_fresh_contour_carries_the_task_rights_in_the_database(
    contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Половина ПЕРВАЯ, доехавшая до БАЗЫ: свежий контур несёт права в строках.

    **Узел читает ``app.role_capability``, а не ``DEFAULT_ROLES``, и это условие
    его существования.** Проба «только код без миграции» на узле, который читает
    объявление, зелена по построению — так уже случилось в фазе (четвёртый
    случай каталога холостых проб, план ``06-06``). Здесь предмет другой: права
    доехали до СТРОК свежего контура, потому что онбординг читает объявление.

    Свежий контур миграцией НЕ покрыт и покрыт быть не может: ревизия ``0022``
    отрабатывает ДО того, как контур появится, и её ``insert … select`` проходит
    по пустому множеству. Значит красным этот узел делает снятие правки
    ``defaults.py`` — то есть вторая половина пробы срывом.
    """
    for code, expected in (
        ("agent", {TASK_CREATE}),
        ("manager", {TASK_CREATE, TASK_CLOSE}),
        ("head", {TASK_CREATE, TASK_CLOSE}),
        ("admin", {TASK_CREATE, TASK_CLOSE}),
    ):
        rows = {
            str(row[0])
            for row in owner.execute(
                "select rc.capability from app.role_capability as rc"
                "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
                " where rc.tenant_id = %s and r.code = %s",
                (contour.tenant_id, code),
            )
        }
        assert rows & {TASK_CREATE, TASK_CLOSE} == expected, (
            f"в свежем контуре у роли {code} права задач: "
            f"{sorted(rows & {TASK_CREATE, TASK_CLOSE})}, ожидались {sorted(expected)}"
        )


# ---------------------------------------------------------------------------
# Постановка и закрытие
# ---------------------------------------------------------------------------


async def test_a_task_lands_in_the_domain_table(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Проверяется ДОМЕННАЯ таблица, а не исход шины.

    «Команда прошла» и «задача существует» — разные утверждения, и первое зелено
    у обработчика, который не написал ничего.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CREATE)
    due = a_moment(1)

    outcome = await CommandBus(database).execute(
        _task(client_id, domain.manager.user_id, due_at=due),
        actor,
        idempotency_key=f"task-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"задача не прошла шину: {outcome}"

    rows = tasks_of(owner, domain.tenant_id)
    assert len(rows) == 1, f"задач в таблице: {len(rows)}"
    assert rows[0][1] == client_id
    assert rows[0][2] == TITLE
    assert rows[0][4] == domain.manager.user_id
    assert rows[0][5] is None, "у задачи человека появился факт, которого он не называл"
    assert rows[0][6] is None, "новая задача пришла закрытой"


async def test_the_feed_row_of_a_task_is_derived_and_names_the_task(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Субъект-клиент дал строку ленты БЕЗ единой правки шины.

    ``payload.task_id`` — единственная ниточка от бессрочной строки ленты к
    доменной записи: по ней экран «На сегодня» узнаёт, КТО поставил задачу, не
    заводя ни одной новой колонки (TASK-03).
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CREATE)

    outcome = await CommandBus(database).execute(
        _task(client_id, domain.admin.user_id), actor, idempotency_key=f"task-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"

    row = owner.execute(
        "select record_class, source_kind, tool, actor_kind, payload"
        "  from public.history_event where tenant_id = %s and action_id = %s",
        (domain.tenant_id, int(outcome.action_id)),
    ).fetchone()
    assert row is not None, "строки ленты у задачи нет — субъект-клиент не сработал"
    assert row[0] == RecordClass.DERIVED.value
    assert row[1] == "action"
    assert row[2] == "task.create"
    assert row[3] == "human"

    stored = tasks_of(owner, domain.tenant_id)[0]
    assert row[4].get("task_id") == str(stored[0]), (
        "строка ленты не называет задачу — связать её с доменной записью нечем"
    )


async def test_a_task_is_closed_by_its_command_and_twice_is_refused(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Закрытие ставит ``closed_at``; второе закрытие отвергается по имени.

    Повтор без отказа переписал бы ``closed_at`` новым моментом, и откат первого
    закрытия вернул бы задачу к ЧУЖОМУ значению — то есть «отменить закрытие»
    стало бы «вернуть к прошлому закрытию».
    """
    client_id = seed_client(owner, domain)
    bus = CommandBus(database)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CREATE, TASK_CLOSE)
    await bus.execute(
        _task(client_id, domain.admin.user_id), actor, idempotency_key=f"task-{uuid.uuid4()}"
    )
    task_id = tasks_of(owner, domain.tenant_id)[0][0]

    outcome = await bus.execute(
        CloseTask(client_id=ClientId(client_id), task_id=task_id),
        actor,
        idempotency_key=f"close-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok"
    assert tasks_of(owner, domain.tenant_id)[0][6] is not None, "закрытие не проставило момент"

    with pytest.raises(CommandRejected, match=ALREADY_CLOSED):
        await bus.execute(
            CloseTask(client_id=ClientId(client_id), task_id=task_id),
            actor,
            idempotency_key=f"close-{uuid.uuid4()}",
        )


# ---------------------------------------------------------------------------
# Откат обеих команд — generic-механизмом, без единой строки в откатчике
# ---------------------------------------------------------------------------


async def test_reverting_the_creation_removes_the_task(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат постановки удаляет строку обратным диффом. Компенсации нет и не нужно."""
    from corecrm.app.commands.action_revert import RevertAction

    client_id = seed_client(owner, domain)
    bus = CommandBus(database)
    actor = human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, TASK_CREATE, ACTION_REVERT
    )
    created = await bus.execute(
        _task(client_id, domain.admin.user_id), actor, idempotency_key=f"task-{uuid.uuid4()}"
    )
    assert tasks_of(owner, domain.tenant_id), "задачи нет — откатывать нечего"

    outcome = await bus.execute(
        RevertAction(action_id=int(created.action_id), subject_id=ClientId(client_id)),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"откат не прошёл: {outcome}"
    assert tasks_of(owner, domain.tenant_id) == [], "откат постановки оставил задачу"


async def test_reverting_the_close_reopens_the_task(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат закрытия снимает ``closed_at`` — «тот же флажок» экрана 21."""
    from corecrm.app.commands.action_revert import RevertAction

    client_id = seed_client(owner, domain)
    bus = CommandBus(database)
    actor = human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, TASK_CREATE, TASK_CLOSE, ACTION_REVERT
    )
    await bus.execute(
        _task(client_id, domain.admin.user_id), actor, idempotency_key=f"task-{uuid.uuid4()}"
    )
    task_id = tasks_of(owner, domain.tenant_id)[0][0]
    closed = await bus.execute(
        CloseTask(client_id=ClientId(client_id), task_id=task_id),
        actor,
        idempotency_key=f"close-{uuid.uuid4()}",
    )

    outcome = await bus.execute(
        RevertAction(action_id=int(closed.action_id), subject_id=ClientId(client_id)),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"откат не прошёл: {outcome}"
    assert tasks_of(owner, domain.tenant_id)[0][6] is None, "откат закрытия оставил задачу закрытой"


# ---------------------------------------------------------------------------
# Рубеж факта: задача агента без ссылки не создаётся
# ---------------------------------------------------------------------------


async def test_an_agents_task_without_the_fact_it_grew_from_is_refused(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Задача без ссылки на факт — это шум, выдающий себя за поручение.

    Рубеж АКТОР-ЗАВИСИМ, поэтому и стоит он в объявленном ПРАВЕ команды
    (``Meta.authorize``), а не в валидаторе модели: модель команды актора не
    видит вовсе, а команда двухповерхностная — та же схема уезжает и человеку, и
    агенту. Стоит он ДО обработчика, значит ни одной доменной строки за отказом
    не остаётся.
    """
    client_id = seed_client(owner, domain)
    shadow_off(monkeypatch)
    let_the_agent_put_tasks(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, TASK_CREATE)

    with pytest.raises(CommandRejected, match=AGENT_TASK_WITHOUT_A_FACT):
        await CommandBus(database).execute(
            _task(client_id, domain.admin.user_id),
            actor,
            idempotency_key=f"task-{uuid.uuid4()}",
        )

    assert tasks_of(owner, domain.tenant_id) == [], "отказ оставил задачу в домене"


async def test_an_agents_task_with_its_fact_goes_through(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая половина рубежа: со ссылкой задача агента проходит.

    Без этой половины «агент задач не ставит» и «агент ставит задачи только со
    ссылкой» выглядели бы одинаково зелёными.
    """
    client_id = seed_client(owner, domain)
    span_id = a_span_of(owner, domain, client_id)
    shadow_off(monkeypatch)
    let_the_agent_put_tasks(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, TASK_CREATE)

    outcome = await CommandBus(database).execute(
        _task(client_id, domain.admin.user_id, span_id=span_id),
        actor,
        idempotency_key=f"task-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"задача агента со ссылкой не прошла: {outcome}"
    assert tasks_of(owner, domain.tenant_id)[0][5] == span_id


async def test_a_humans_task_needs_no_fact(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Задача человека фактом не обосновывается — он и есть источник.

    Узел стоит рядом с предыдущим намеренно: без него рубеж «нужна ссылка»
    прошёл бы и став безусловным, а безусловным он быть не может — в Sheet
    «Новая задача» (``06-UI-SPEC`` § Экран 21) поля источника нет вовсе.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CREATE)

    outcome = await CommandBus(database).execute(
        _task(client_id, domain.admin.user_id), actor, idempotency_key=f"task-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok", f"задача человека без ссылки не прошла: {outcome}"


async def test_a_span_that_leads_nowhere_is_refused_by_the_handler(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ссылка НАЗВАНА — этого мало: она обязана вести в историю ЭТОГО клиента.

    Модель проверяет, что ссылка названа; обработчик — что она разрешается.
    Без второй половины «у задачи есть дно» остаётся обещанием: агент кладёт в
    список поручений кнопку, открывающую пустоту (P6-21).
    """
    client_id = seed_client(owner, domain)
    shadow_off(monkeypatch)
    let_the_agent_put_tasks(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, TASK_CREATE)

    with pytest.raises(CommandRejected, match=SPAN_UNKNOWN):
        await CommandBus(database).execute(
            _task(client_id, domain.admin.user_id, span_id=uuid.uuid4()),
            actor,
            idempotency_key=f"task-{uuid.uuid4()}",
        )


def test_the_model_refuses_an_empty_title_and_a_naive_moment() -> None:
    """Две проверки, которые модель ДЕЛАЕТ, — и обе до транзакции.

    Пустой заголовок проходит ``min_length`` пробелами, а наивный момент
    договаривался бы часовым поясом сервера: и то и другое приезжает в
    бессрочную запись молча.
    """
    with pytest.raises(ValidationError, match=EMPTY_TITLE):
        CreateTask(
            client_id=ClientId(uuid.uuid4()),
            title="   ",
            due_at=a_moment(),
            assignee_user_id=uuid.uuid4(),
        )
    with pytest.raises(ValidationError, match=DUE_AT_NAIVE):
        CreateTask(
            client_id=ClientId(uuid.uuid4()),
            title=TITLE,
            due_at=datetime(2026, 8, 5, 9, 0),
            assignee_user_id=uuid.uuid4(),
        )


# ---------------------------------------------------------------------------
# Тенант-изоляция
# ---------------------------------------------------------------------------


async def test_another_tenant_sees_no_task(
    database: Database, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """RLS с первой строки: чужой тенант не видит ни одной задачи.

    Проверяется ЧТЕНИЕМ под ролью приложения с чужим тенантом в GUC, а не
    отсутствием ошибки: политика, которую забыли включить, ошибки не даёт.
    """
    from corecrm.domain.actor import Actor
    from corecrm.domain.ids import TenantId, UserId

    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CREATE)
    await CommandBus(database).execute(
        _task(client_id, domain.admin.user_id), actor, idempotency_key=f"task-{uuid.uuid4()}"
    )
    assert len(tasks_of(owner, domain.tenant_id)) == 1

    stranger = Actor(
        kind="human",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset(),
    )
    async with database.unit_of_work(stranger) as uow:
        cursor = await uow.execute("select count(*) from app.task")
        row = await cursor.fetchone()
    assert row is not None and int(row[0]) == 0, "чужой тенант увидел задачу"


# ---------------------------------------------------------------------------
# Задача 2: «На сегодня» и просроченные — ОДНИМ запросом, под видимостью
# ---------------------------------------------------------------------------


async def a_task(
    database: Database,
    contour: Contour,
    client_id: uuid.UUID,
    *,
    due_at: datetime,
    assignee: uuid.UUID | None = None,
    title: str = TITLE,
    span_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> Any:
    """Задача, поставленная ПРОДУКТОВЫМ путём — командой через шину.

    ``agent_id`` переводит постановку на актора-агента: без него узел про
    ``actor_kind`` проверял бы форму, которой в продукте не бывает.
    """
    if agent_id is None:
        actor = human_actor_with_caps(contour.admin.user_id, contour.tenant_id, TASK_CREATE)
    else:
        assert monkeypatch is not None, "ход агента требует снятого shadow"
        shadow_off(monkeypatch)
        actor = agent_actor_with_caps(agent_id, contour.tenant_id, TASK_CREATE)
    return await CommandBus(database).execute(
        CreateTask(
            client_id=ClientId(client_id),
            title=title,
            due_at=due_at,
            assignee_user_id=contour.admin.user_id if assignee is None else assignee,
            span_id=span_id,
        ),
        actor,
        idempotency_key=f"task-{uuid.uuid4()}",
    )


def a_client_of(
    conn: psycopg.Connection[TupleRow], contour: Contour, responsible: uuid.UUID, name: str
) -> uuid.UUID:
    """Карточка с НАЗВАННЫМ ответственным — носителем видимости (ревизия 0005).

    ИНН пуст: ``seed_client`` ставит его литералом, и второй такой клиент упёрся
    бы в ``client_tenant_inn_uq`` — тот самый индекс, который ревизия ``0003``
    завела намеренно.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, null, %s)",
        (client_id, contour.tenant_id, f"ООО «{name}»", name, responsible),
    )
    return client_id


async def _today(http: AsyncClient) -> dict[str, Any]:
    response = await http.get("/api/tasks/today")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_two_bands_come_in_one_answer(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Просроченные и сегодняшние — ДВЕ группы одного ответа, а не два запроса.

    Два запроса дали бы две транзакции и два разных момента «сегодня», а полночь
    между ними — ровно тот дефект, который потом ищут неделю.

    Задача со сроком ЗАВТРА не попадает ни в одну группу: экран называется «На
    сегодня», и «всё, что впереди» — это другой экран, которого продукт не
    обещал.
    """
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-2), title="Отправить акт сверки")
    await a_task(database, domain, client_id, due_at=a_moment(0), title=TITLE)
    await a_task(database, domain, client_id, due_at=a_moment(5), title="Позже")

    await login(client, domain.admin)
    body = await _today(client)

    assert [item["text"] for item in body["overdue"]] == ["Отправить акт сверки"]
    assert [item["text"] for item in body["today"]] == [TITLE]
    assert all(item["closed_at"] is None for item in body["overdue"] + body["today"])


async def test_the_bands_are_ordered_by_the_deadline(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Внутри группы — по сроку возрастанию: сверху то, что горит раньше."""
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-1), title="Вчера")
    await a_task(database, domain, client_id, due_at=a_moment(-9), title="Девять дней назад")
    await a_task(database, domain, client_id, due_at=a_moment(-4), title="Четыре дня назад")

    await login(client, domain.admin)
    body = await _today(client)

    assert [item["text"] for item in body["overdue"]] == [
        "Девять дней назад",
        "Четыре дня назад",
        "Вчера",
    ]


async def test_a_closed_task_leaves_both_bands(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Закрытая задача уходит из обоих списков — «при следующей загрузке»."""
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-1))
    task_id = tasks_of(owner, domain.tenant_id)[0][0]

    await login(client, domain.admin)
    assert len((await _today(client))["overdue"]) == 1

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, TASK_CLOSE)
    await CommandBus(database).execute(
        CloseTask(client_id=ClientId(client_id), task_id=task_id),
        actor,
        idempotency_key=f"close-{uuid.uuid4()}",
    )
    body = await _today(client)
    assert body["overdue"] == [] and body["today"] == []


async def test_a_task_on_an_invisible_card_is_in_neither_band(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """ОБЕ стороны видимости утверждаются одним узлом, на ДВУХ людях.

    Скоуп даёт ``join public.client`` под транзакцией спрашивающего, а не фильтр
    в Python (D-18): RESTRICTIVE-политика ревизии ``0005`` отсекает невидимого
    клиента ДО того, как строка задачи попадёт в результат.

    Менеджер стоит в дереве ПОД админом, поэтому карточка админа ему не видна, а
    его собственная видна обоим. Утверждаются обе половины: узел, проверяющий
    только «чужого не видно», был бы зелен и у запроса, который не отдаёт ничего.
    """
    mine = a_client_of(owner, domain, domain.manager.user_id, "Своя")
    alien = a_client_of(owner, domain, domain.admin.user_id, "Чужая")
    await a_task(
        database,
        domain,
        mine,
        due_at=a_moment(-1),
        assignee=domain.manager.user_id,
        title="Своя задача",
    )
    await a_task(database, domain, alien, due_at=a_moment(-1), title="Чужая задача")

    await login(client, domain.manager)
    seen = await _today(client)
    assert [item["text"] for item in seen["overdue"]] == ["Своя задача"], (
        "менеджер увидел задачу по карточке, которой не видит"
    )

    client.cookies.clear()
    await login(client, domain.admin)
    both = await _today(client)
    assert sorted(item["text"] for item in both["overdue"]) == ["Своя задача", "Чужая задача"], (
        "админ не увидел обе задачи — скоуп режет и видимое"
    )


async def test_an_agent_task_carries_its_actor_and_its_fact(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-03 целиком: видна как агентская И связана с фактом.

    ``actor_kind`` берётся у ``app.action_log`` через ``audit.change_log`` — ни
    одной новой колонки. Факт — разрешённый ``span_id``: форма та же, что у
    обоснования фазы 5 (``AgentFact``), второго формата не заводится.
    """
    client_id = seed_client(owner, domain)
    span_id = a_span_of(owner, domain, client_id)
    let_the_agent_put_tasks(owner, domain)
    await a_task(
        database,
        domain,
        client_id,
        due_at=a_moment(-1),
        span_id=span_id,
        agent_id=agent_user,
        monkeypatch=monkeypatch,
    )

    await login(client, domain.admin)
    body = await _today(client)
    item = body["overdue"][0]

    assert item["actor_kind"] == "agent", f"задача агента приехала как {item['actor_kind']!r}"
    assert item["fact"] is not None, "у агентской задачи нет факта — P6-21 нарушен"
    assert item["fact"]["span_id"] == str(span_id)
    assert item["fact"]["quote"], "ссылка названа, но никуда не ведёт — дна нет"


async def test_a_human_task_is_human_and_factless(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Вторая половина TASK-03: у задачи человека ``fact`` пуст законно.

    Без неё «видна как агентская» было бы зелено и у запроса, который всем
    подряд приписывает агента.
    """
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-1))

    await login(client, domain.admin)
    item = (await _today(client))["overdue"][0]
    assert item["actor_kind"] == "human"
    assert item["fact"] is None
    assert item["assignee"], "исполнитель не назван — строка меты пуста"


# ---------------------------------------------------------------------------
# Задача 3: напоминание — в ТОМ ЖЕ цикле, где reconcile_stale_runs
# ---------------------------------------------------------------------------


def reminders_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Отметки «этой задаче за этот день напомнили»."""
    return [
        tuple(row)
        for row in conn.execute(
            "select task_id, reminded_on from app.task_reminder where tenant_id = %s"
            " order by reminded_on, task_id",
            (tenant_id,),
        )
    ]


def outbox_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, subject: str
) -> list[dict[str, Any]]:
    """Сообщения очереди публикации по теме — то, чем напоминание доезжает наружу."""
    return [
        dict(row[0])
        for row in conn.execute(
            "select payload from app.outbox where tenant_id = %s and subject = %s order by id",
            (tenant_id, subject),
        )
    ]


def actions_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    """Сколько строк в бессрочном журнале действий у тенанта."""
    row = conn.execute(
        "select count(*) from app.action_log where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


async def _remind(database: Database, contour: Contour, agent_id: uuid.UUID) -> int:
    """Один проход напоминаний — той же транзакцией, что открывает цикл процесса.

    Транзакция берётся у ШИНЫ (``unit_of_work_for``), а не своя: правило
    видимости у напоминания обязано быть тем же, что у хода, — тот же довод,
    которым фаза 5 обосновала транзакцию сверки зависших ходов.
    """
    from corecrm.cli import remind_about_overdue_tasks

    actor = agent_actor_with_caps(agent_id, contour.tenant_id)
    async with CommandBus(database).unit_of_work_for(actor) as uow:
        return await remind_about_overdue_tasks(uow)


def test_the_reminder_lives_in_the_same_loop_as_the_watchdog() -> None:
    """Второго планировщика фаза НЕ заводит — и это проверяется РАЗБОРОМ исходника.

    Предмет — не наличие строки в тексте (докстрока, объясняющая правило,
    сделала бы гейт зелёным на объяснении: этот класс отказа фаза ловила дважды,
    ``06-05`` и ``06-07``), а вызов внутри ТОЙ ЖЕ функции ``reconcile``, которая
    зовёт ``reconcile_stale_runs``. Отдельный сервис под один SELECT пришлось бы
    отдельно поставлять, отдельно объяснять и отдельно чинить.
    """
    import ast
    from pathlib import Path

    source = Path(cli_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "reconcile":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name):
                    called.add(inner.func.id)
    assert "reconcile_stale_runs" in called, (
        "функции reconcile в цикле процесса агента больше нет — узел смотрит не туда"
    )
    assert "remind_about_overdue_tasks" in called, (
        "напоминание о просроченных не зовётся из цикла процесса агента: "
        "либо его нет, либо под него завели второй планировщик"
    )


async def test_the_reminder_marks_the_overdue_and_publishes_it(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Просроченная получает отметку и сообщение очереди; сегодняшняя — нет.

    Сообщение уходит ТРАНЗАКЦИОННЫМ outbox'ом, а не прямой публикацией: строка
    очереди и отметка «напомнили» лежат в одной транзакции, значит состояния
    «пометили, но не сообщили» не существует.
    """
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-3), title="Просроченная")
    await a_task(database, domain, client_id, due_at=a_moment(0), title="Сегодняшняя")

    sent = await _remind(database, domain, agent_user)
    assert sent == 1, f"напоминаний отправлено {sent}, ожидалось одно"

    marks = reminders_of(owner, domain.tenant_id)
    assert len(marks) == 1, f"отметок: {marks}"
    messages = outbox_of(owner, domain.tenant_id, "task.overdue")
    assert len(messages) == 1, f"сообщений очереди: {messages}"
    assert messages[0]["title"] == "Просроченная"
    assert messages[0]["task_id"] == str(marks[0][0])


async def test_a_restart_does_not_double_the_reminder_of_the_same_day(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Идемпотентность по паре «задача + сутки» — ключом таблицы, а не проверкой.

    Второй проход — это и есть перезапуск процесса: цикл начинается заново и
    видит ту же просроченную задачу. Форма идемпотентности выбрана первичным
    ключом ``(tenant_id, task_id, reminded_on)``: ``on conflict do nothing``
    гасит повтор в базе, а не в питоне, поэтому её не обходит и гонка двух
    процессов.
    """
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-3))

    first = await _remind(database, domain, agent_user)
    second = await _remind(database, domain, agent_user)

    assert (first, second) == (1, 0), f"проходы дали {first} и {second}"
    assert len(reminders_of(owner, domain.tenant_id)) == 1
    assert len(outbox_of(owner, domain.tenant_id, "task.overdue")) == 1, (
        "перезапуск удвоил напоминание — идемпотентность по суткам не держит"
    )


async def test_the_reminder_is_not_an_action_of_the_agent(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Напоминание НЕ действие по домену: журнал не растёт ни на строку.

    Утверждается ЧИСЛОМ строк до и после, а не отсутствием исключения. Строка
    ``action_log`` с ``actor_kind='agent'`` означала бы, что агент что-то
    СДЕЛАЛ, — и попала бы в сводку его ходов, в ленту и в откат. Напоминание о
    сроке человека ничем из этого не является.
    """
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-3))
    before = actions_of(owner, domain.tenant_id)

    await _remind(database, domain, agent_user)

    assert actions_of(owner, domain.tenant_id) == before, (
        "напоминание оставило строку в бессрочном журнале действий"
    )


async def test_a_paused_agent_still_reminds(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Пауза — про право ЗАПИСИ агента; напоминание — про сроки ЧЕЛОВЕКА.

    Связать их «для единообразия» — значит тихо выключить напоминания в тот
    день, когда администратор нажал паузу из-за одного неудачного хода
    (Assumption A7 исследования). Узел стоит затем, чтобы такая правка краснела.
    """
    client_id = seed_client(owner, domain)
    await a_task(database, domain, client_id, due_at=a_moment(-3))
    owner.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, true, '{}'::jsonb, 'deny'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), domain.tenant_id, domain.tenant_id),
    )

    sent = await _remind(database, domain, agent_user)

    assert sent == 1, "пауза агента выключила напоминание о сроке человека"


async def test_a_task_by_a_fact_of_an_absorbed_card_goes_through(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``CR-02``, тот же класс в соседнем файле: скоуп ссылки — ЦЕПОЧКА (``D-10-25``).

    ``task.create`` старше цепочки, и после её разрешения одиночный предикат
    ``subject_id = %s`` стал неверен: задача, поставленная по факту из
    поглощённой истории, отвергалась ``SPAN_UNKNOWN`` при том, что сам факт
    карточке ВИДЕН.

    Объединение собирается ЗАПИСЬЮ в ``merged_into_id``, а не командой, и это
    сознательно: предмет узла — предикат ``_SPAN_SQL``, а построение цепочки
    командами продукта измерено своим узлом
    (``test_client_merge_history.test_a_chain_two_hops_deep_reads_from_the_root``).
    Второй прогон команды здесь удлинил бы узел, не добавив утверждения.

    Проба срывом: вернуть ``subject_id = %s`` — узел краснеет ``SPAN_UNKNOWN``
    на законной задаче.
    """
    keep = seed_client(owner, domain)
    absorbed = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            absorbed,
            domain.tenant_id,
            "ООО «Южный Стандарт»",
            "Южный Стандарт",
            "7736050003",
            domain.admin.user_id,
        ),
    )
    span_id = a_span_of(owner, domain, absorbed)
    shadow_off(monkeypatch)
    let_the_agent_put_tasks(owner, domain)
    actor = agent_actor_with_caps(agent_user, domain.tenant_id, TASK_CREATE)

    # Канарейка предпосылки: ДО объединения ссылка не ведёт в историю keep.
    with pytest.raises(CommandRejected, match=SPAN_UNKNOWN):
        await CommandBus(database).execute(
            _task(keep, domain.admin.user_id, span_id=span_id),
            actor,
            idempotency_key=f"task-{uuid.uuid4()}",
        )

    owner.execute(
        "update public.client set merged_into_id = %s, merged_at = now() where id = %s",
        (keep, absorbed),
    )

    outcome = await CommandBus(database).execute(
        _task(keep, domain.admin.user_id, span_id=span_id),
        actor,
        idempotency_key=f"task-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", (
        f"задача по факту ПОГЛОЩЁННОЙ карточки отклонена: {outcome}. Цепочка сделала "
        f"факт видимым, а команда осталась на одиночном subject_id"
    )
