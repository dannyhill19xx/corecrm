"""Поверхность наблюдаемости агента: Экран 17 и строка ожидания Экрана 16.

Три ручки одного предмета — «что агент делает и чем он это делает»:

1. ``GET /api/agent/status`` — кто ходит, в каком режиме, чем думает. Секции
   «Кто», «Режим» и «Чем думает» Экрана 17 получают отсюда все свои значения.
2. ``GET /api/agent/runs`` — журнал ходов и сводка за сутки, скоупленные
   ВИДИМОСТЬЮ спрашивающего (P5-17, D-18).
3. ``GET /api/clients/{client_id}/agent-pending`` — идёт ли ход по этому
   клиенту прямо сейчас. Состояние, которое клиент СПРАШИВАЕТ, а не строка,
   которую кто-то пишет в ленту (решение координатора K-5).

**Почему «идёт ход» проверяется здесь узлом про ЛЕНТУ.** K-5 может незаметно
превратиться в запись: строку «агент разбирает письмо» естественно захотеть
показать тем же механизмом, каким показывается всё остальное в ленте, — то есть
записью. Такая запись в append-only ленте либо потребовала бы правки (нельзя),
либо осталась бы второй строкой об одном ходе (ложь). Поэтому узел
``test_the_feed_gets_no_row_about_a_started_turn`` утверждает не форму ответа, а
ОТСУТСТВИЕ строки: он краснеет ровно в тот день, когда решение «упростят».

**Скоуп журнала даётся JOIN'ом к ``public.client`` под транзакцией
спрашивающего, а не фильтром в Python.** Полоса проверяет это двумя
пользователями с РАЗНОЙ видимостью (администратор — корень дерева, менеджер —
его подчинённый), и обе стороны утверждаются: администратор ход видит, менеджер
не видит ни строкой, ни единицей в сводке. Второй фильтр «по видимости» в коде
разошёлся бы с политикой на первой правке — а сводка, посчитанная по невидимым
записям, есть оракул существования (D-18).

Права: узлы ходят МЕНЕДЖЕРОМ там, где проверяется доступность поверхности, —
самой слабой ролью. Вкладка «Агент» закрыта тем же ``client:read``, что и
соседние настройки (дефолт контракта UI-SPEC Q4), и зелёный узел менеджером
фиксирует этот выбор наблюдаемо.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Json
from pydantic import ValidationError

from corecrm.app.agent import budget as budget_module
from corecrm.app.agent.budget import BUDGET_BLOCKERS
from corecrm.app.agent.prompt import AGENT_PROMPT_VERSION, prompt_sha256
from corecrm.app.commands.agent_policy_set import NO_WAY_BACK, SetAgentPolicy
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.access import Role
from corecrm.settings import get_settings
from tests.integration import test_agent_policy, test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Переменная окружения переключателя shadow. Та же, что в
#: ``test_agent_shadow.py``: второго имени у одного переключателя не бывает.
SHADOW_ENV = "CORECRM_AGENT_SHADOW"

#: Соответствие «ключ причины остановки → поле бюджета в ответе». Шесть пар,
#: и это ТРЕТЬЕ место, где число шесть утверждается (первые два — ``BUDGET_
#: BLOCKERS`` и CHECK ревизии 0014). Шестой бюджет, ``cooldown``, был потерян
#: молча однажды — ``05-CONTEXT`` и критерий 3 роадмапа перечислили пять, — и
#: узел ниже существует затем, чтобы вторая потеря стала красной, а не тихой.
BUDGET_BY_BLOCKER = {
    "budget_model": "model_calls",
    "budget_commands": "commands",
    "budget_time": "seconds",
    "cooldown": "cooldown_seconds",
    "depth": "depth",
    "out_of_scope": "subjects",
}


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им полоса ЗАВОДИТ обстановку и СМОТРИТ в ленту."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture(autouse=True)
def _shadow_is_on_unless_the_node_says_otherwise() -> Iterator[None]:
    """Умолчание полосы — режим ВКЛЮЧЁН, как в контуре без настройки."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _domain_is_wiped_after_the_node(contour: Contour, migrated_db: str) -> Iterator[None]:
    """Уборка доменных строк ПЕРЕД разбором контура — и лента в их числе.

    Лента append-only: удалить её строки нельзя даже владельцу, пока стоит
    триггер, — поэтому уборка идёт продуктовым приёмом (``test_bus.wipe_domain``),
    который гасит триггер на время своей работы и возвращает его. Без этой
    фикстуры узел, положивший строку ленты, ронял бы РАЗБОР соседнего узла —
    то есть выглядел бы как чужой дефект.

    Autouse, а не запрошенная фикстура: полоса растёт узлами, и «забыл
    запросить уборку» — это не отказ, а красный сосед через неделю.
    """
    yield
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        test_bus.wipe_domain(conn, contour.tenant_id)


def seed_agent(conn: psycopg.Connection[TupleRow], contour: Contour) -> uuid.UUID:
    """Учётка агента в контуре — такая же, какую заводит сид: без пароля, неактивная."""
    row = conn.execute(
        "select id from app.role where tenant_id = %s and code = %s",
        (contour.tenant_id, Role.AGENT.value),
    ).fetchone()
    assert row is not None, "в контуре нет роли agent — ревизия 0014 не применена"

    agent_id = uuid.uuid4()
    conn.execute(
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, role_id, password_hash, manager_id, is_active)"
        " values (%s, %s, %s, %s, %s, null, null, false)",
        (
            agent_id,
            contour.tenant_id,
            f"agent-{contour.tenant_id.hex[:8]}@example.test",
            "Автономный агент",
            row[0],
        ),
    )
    return agent_id


def seed_client(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    responsible: uuid.UUID,
    legal_name: str = "ООО «Ветропарк»",
) -> uuid.UUID:
    """Клиент с НАЗВАННЫМ ответственным: видимость даёт дерево подчинения.

    Ответственный — это и есть переключатель видимости в ревизии ``0005``:
    клиент администратора менеджеру не виден (менеджер — лист дерева), клиент
    менеджера виден обоим. Полоса скоупа стоит ровно на этом.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        # ИНН выводится из идентификатора: он уникален per-tenant
        # (`client_tenant_inn_uq`), и второй клиент с общим литералом упёрся бы
        # в ограничение — то есть узел скоупа падал бы на ЗАВЕДЕНИИ обстановки.
        (
            client_id,
            contour.tenant_id,
            legal_name,
            legal_name,
            f"{client_id.int % 10**10:010d}",
            responsible,
        ),
    )
    return client_id


def seed_interaction(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    *,
    subject: str,
) -> uuid.UUID:
    """Письмо-триггер. Его ``subject`` — та самая тема в строке ожидания."""
    interaction_id = uuid.uuid4()
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', now(), %s, %s, 'observed')",
        (interaction_id, contour.tenant_id, client_id, subject, "Текст письма"),
    )
    return interaction_id


def seed_run(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    actor_id: uuid.UUID,
    trigger_event_id: uuid.UUID | None = None,
    **columns: Any,
) -> uuid.UUID:
    """Строка хода. Шаг 0 вставляет её ДО того, как исход известен."""
    run_id = uuid.uuid4()
    names = ", ".join(columns)
    holders = ", ".join(["%s"] * len(columns))
    head = "insert into app.agent_run (id, tenant_id, client_id, actor_id, trigger_event_id"
    statement = (
        f"{head}, {names}) values (%s, %s, %s, %s, %s, {holders})"
        if columns
        else f"{head}) values (%s, %s, %s, %s, %s)"
    )
    conn.execute(
        statement,
        (
            run_id,
            contour.tenant_id,
            client_id,
            actor_id,
            trigger_event_id or uuid.uuid4(),
            *columns.values(),
        ),
    )
    return run_id


def seed_feed_row(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    client_id: uuid.UUID,
    actor_id: uuid.UUID,
    run_id: uuid.UUID,
    outcome: str,
) -> uuid.UUID:
    """Строка ленты хода — та, на которую ведёт клик по строке журнала.

    Связь с ходом идёт через ``payload->>'run_id'`` (ревизия ``0014``), а не
    через ``group_id``: колонка занята JWZ-тредом письма.
    """
    event_id = uuid.uuid4()
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title, body, tool, payload)"
        " values (%s, %s, %s, now(), 'agent_run', null, 'agent', %s, 'derived', %s,"
        "         null, 'agent.propose', %s)",
        (
            event_id,
            contour.tenant_id,
            client_id,
            actor_id,
            "Предложение по письму",
            Json({"run_id": str(run_id), "outcome": outcome}),
        ),
    )
    return event_id


def seed_neighbour_with_a_fresh_run(
    conn: psycopg.Connection[TupleRow], *, model_file: str
) -> uuid.UUID:
    """Соседний контур с САМЫМ СВЕЖИМ ходом — приманка для запроса без тенанта.

    Ход соседа делается новее нашего намеренно: запрос, забывший про тенанта,
    выбрал бы именно его, и «чем думает наш агент» назвало бы чужую модель.
    Убирать за собой не нужно — у каждого узла свой контур, а сосед в чужой
    ответ попасть не имеет права по построению.
    """
    tenant_id = uuid.uuid4()
    role_id = uuid.uuid4()
    person_id = uuid.uuid4()
    client_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"n-{tenant_id.hex[:12]}", "Соседний контур"),
    )
    conn.execute(
        "insert into app.role (id, tenant_id, code, display_name)"
        " values (%s, %s, 'agent', 'Автономный агент')",
        (role_id, tenant_id),
    )
    conn.execute(
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, role_id, password_hash, manager_id, is_active)"
        " values (%s, %s, %s, %s, %s, null, null, false)",
        (person_id, tenant_id, f"agent-{tenant_id.hex[:8]}@neighbour.test", "Чужой агент", role_id),
    )
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (client_id, tenant_id, "ООО «Сосед»", "Сосед", "7707083893", person_id),
    )
    conn.execute(
        "insert into app.agent_run"
        " (id, tenant_id, client_id, actor_id, trigger_event_id, started_at, finished_at,"
        "  outcome, finished_by, model_file, engine_version)"
        " values (%s, %s, %s, %s, %s, now(), now(), 'proposed', 'loop', %s, '9.9.9')",
        (uuid.uuid4(), tenant_id, client_id, person_id, uuid.uuid4(), model_file),
    )
    return tenant_id


def feed_size(conn: psycopg.Connection[TupleRow], contour: Contour) -> int:
    """Сколько строк в ленте тенанта. Утверждение K-5 считается ИМ."""
    row = conn.execute(
        "select count(*) from public.history_event where tenant_id = %s",
        (contour.tenant_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# GET /api/agent/status — кто ходит, в каком режиме, чем думает
# ---------------------------------------------------------------------------


async def test_the_status_names_who_walks_and_in_which_tenant(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Секция «Кто»: имя, учётка, тенант — ACCESS-04 и TENANT-06 на экране.

    Ходит МЕНЕДЖЕР: вкладка «Агент» доступна тем же ролям, что остальные
    настройки, и это фиксируется зелёным узлом самой слабой роли.
    """
    seed_agent(owner, contour)

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text

    who = answer.json()["who"]
    assert who["display_name"] == "Автономный агент"
    assert who["email"] == f"agent-{contour.tenant_id.hex[:8]}@example.test"
    assert who["tenant_name"] == "Тестовый контур"


async def test_the_six_budgets_come_from_the_constants_and_there_are_six(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Секция «Режим»: ШЕСТЬ бюджетов числами, и все шесть — из одного источника.

    Утверждается ДВА разных свойства, и оба нужны:

    * **число.** Ключей ровно шесть, и они те же шесть, что порождают счётчики
      (``BUDGET_BLOCKERS``). Бюджет, добавленный в код и забытый в API, красит
      этот узел — ровно то, чего не случилось с ``cooldown``, потерянным молча;
    * **источник.** Константа подменяется в модуле бюджетов — ответ обязан
      измениться. Копия числа в API этот узел роняет: она подмену не заметит.
    """
    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text

    budgets = answer.json()["mode"]["budgets"]
    assert set(budgets) == set(BUDGET_BY_BLOCKER.values())
    assert set(BUDGET_BY_BLOCKER) == set(BUDGET_BLOCKERS)
    assert len(budgets) == 6, "бюджетов хода ШЕСТЬ (AGENT-09) — шестой cooldown"

    assert budgets["model_calls"] == budget_module.MAX_MODEL_CALLS
    assert budgets["commands"] == budget_module.MAX_COMMANDS
    assert budgets["subjects"] == budget_module.MAX_SUBJECTS
    assert budgets["seconds"] == budget_module.TIME_SECONDS
    assert budgets["depth"] == budget_module.MAX_DEPTH
    assert budgets["cooldown_seconds"] == budget_module.COOLDOWN_SECONDS

    # Проба срывом: у чисел в ответе ОДИН владелец — модуль бюджетов.
    monkeypatch.setattr(budget_module, "COOLDOWN_SECONDS", 4242.0)
    shifted = await client.get("/api/agent/status")
    assert shifted.status_code == 200
    assert shifted.json()["mode"]["budgets"]["cooldown_seconds"] == 4242.0


async def test_write_is_off_and_the_answer_follows_the_switch(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AGENT-14 наблюдаем: «Запись выключена» — значение, а не обещание.

    Узел стоит на ОБОИХ состояниях переключателя. На одном он был бы зелен и у
    константы ``False``, то есть проверял бы литерал, а не связь с тем же
    переключателем, который держит предикат шины.
    """
    assert (await login(client, contour.manager)).status_code == 204

    monkeypatch.setenv(SHADOW_ENV, "1")
    get_settings.cache_clear()
    shadowed = await client.get("/api/agent/status")
    assert shadowed.status_code == 200
    assert shadowed.json()["mode"]["write_enabled"] is False

    monkeypatch.setenv(SHADOW_ENV, "0")
    get_settings.cache_clear()
    lifted = await client.get("/api/agent/status")
    assert lifted.status_code == 200
    assert lifted.json()["mode"]["write_enabled"] is True


async def test_the_status_names_the_contour_shadow_and_the_tenant_policy_apart(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Экран 17 обязан показывать ОБА режима доверия, а не один.

    С плана ``06-05`` право записи агента держат два независимых рубежа разных
    скоупов: ``write_enabled`` — свойство ПРОЦЕССА (``CORECRM_AGENT_SHADOW``),
    блок ``policy`` — свойство ДАННЫХ тенанта. Экран, показывающий одно,
    сообщает администратору «запись включена» ровно в тот момент, когда политика
    запрещает всё, — и наоборот. Путать эти два скоупа нельзя (Pitfall 10):
    правит их разный человек в разное время и разными действиями.

    Контур узла — БЕЗ единой ревизии политики, то есть в состоянии, в котором
    сегодня находится каждый контур продукта. Ответ обязан назвать это состояние
    отдельным значением ``version = null``, а не изобразить его нулём или
    пустотой: «политики нет» и «запретила ревизия 4» — разные разговоры с
    администратором, и различает их только номер.
    """
    assert (await login(client, contour.manager)).status_code == 204

    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text
    payload = answer.json()

    assert "write_enabled" in payload["mode"], "контурный режим уехал из ответа"
    assert payload["policy"] == {
        "version": None,
        "paused": False,
        "default_mode": "deny",
        "rules": {},
        # Порогов без инструмента нет: ревизии нет вовсе (CR-F01, поле `orphaned`).
        "orphaned": [],
        # Ревизии нет ⇒ автора и момента нет тоже, и это НЕ «неизвестно»: их
        # некому было поставить. Множество необратимых при этом непусто всегда —
        # оно свойство РЕЕСТРА КОМАНД, а не данных тенанта.
        "changed_by": None,
        "changed_at": None,
        "unrecoverable": ["email.send"],
    }, (
        "тенант без ревизии политики получил на экране не тот порог, который "
        "действует на шине: fail-closed — это deny, и он обязан быть виден"
    )


async def test_the_policy_block_follows_the_acting_revision_and_normalises_it(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """Экран показывает ДЕЙСТВУЮЩУЮ ревизию — и то, что действует, а не что лежит.

    Две ревизии: экран обязан взять вторую (правило то же, что у вердикта шины —
    «политика тенанта» и «какая-то из его политик» разные утверждения).

    Порог, которого продукт не знает, показывается как ``deny``: ``CHECK`` базы
    закрывает только колонку ``default_mode``, значения внутри ``rules`` — это
    ``jsonb``, и положить туда мусор может владелец или миграция данных. Экран,
    показавший бы это значение как есть, разошёлся бы с поведением шины ровно
    там, где расхождение дороже всего: администратор увидел бы «Делает сам» и
    получил бы отказ. Правило ``05-14`` в общей форме — у числа на экране и у
    поведения продукта один источник.
    """
    assert (await login(client, contour.manager)).status_code == 204
    test_agent_policy.put_revision(
        migrated_db, contour.tenant_id, revision=1, paused=True, default_mode="auto"
    )
    test_agent_policy.put_revision(
        migrated_db,
        contour.tenant_id,
        revision=2,
        paused=False,
        default_mode="gate",
        rules='{"client.add_note": "auto", "email.send": "ask_later"}',
    )

    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text

    policy = answer.json()["policy"]
    assert policy["changed_at"] is not None, "момент действующей ревизии потерян"
    assert {key: policy[key] for key in ("version", "paused", "default_mode", "rules")} == {
        "version": 2,
        "paused": False,
        "default_mode": "gate",
        "rules": {"client.add_note": "auto", "email.send": "deny"},
    }


async def test_cr_f01_a_threshold_of_a_tool_the_installation_lost_does_not_jam_the_pause(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """CR-F01 (ревью фазы 12): порог, названный инструменту, которого в установке больше нет.

    Так бывает штатно: с ``261109-inm`` первое же сохранение Экрана 20 называет
    в ``rules`` каждое имя ``proposable`` — значит и включённый инструмент слоя.
    Следующий выпуск слоя переименовывает или снимает инструмент, а ревизия
    переживает код. Все три писателя политики (сохранение пульта и ДВА
    переключателя паузы) шлют ``rules`` ровно таким, каким его отдал статус, —
    и валидатор отказывал всему снимку (``NOT_AN_AGENT_TOOL``). Стоп-кран
    администратора не работал вовсе, а агент действовал по прежней политике.

    Узел — путь переключателя паузы по HTTP: ``rules`` из ответа статуса, пауза
    перевёрнута. Ответ обязан быть принят, а имя без инструмента — названо
    ОТДЕЛЬНО (``orphaned``), чтобы экран сказал о нём словами.
    """
    gone = "sample.gone_tool"
    assert gone not in dict(model_facing_commands()), "предпосылка: такого инструмента нет"
    assert (await login(client, contour.admin)).status_code == 204
    test_agent_policy.put_revision(
        migrated_db,
        contour.tenant_id,
        revision=1,
        paused=False,
        default_mode="deny",
        rules=f'{{"client.add_note": "gate", "{gone}": "deny"}}',
    )

    status_answer = await client.get("/api/agent/status")
    assert status_answer.status_code == 200, status_answer.text
    policy = status_answer.json()["policy"]

    paused = await test_agent_policy.set_policy(
        client, paused=True, rules=policy["rules"], default_mode=policy["default_mode"]
    )
    assert paused.status_code == 200, (
        f"пауза со снимком из статуса отклонена — стоп-кран не работает: {paused.text}"
    )

    assert policy["rules"] == {"client.add_note": "gate"}
    assert policy["orphaned"] == [gone], "имя без инструмента экрану не названо"

    after = (await client.get("/api/agent/status")).json()["policy"]
    assert (after["version"], after["paused"]) == (2, True)
    assert after["rules"] == {"client.add_note": "gate"}, "живой порог потерян паузой"
    assert after["orphaned"] == [], "порог без инструмента пережил новую ревизию"


async def test_the_policy_of_a_neighbour_is_invisible_in_the_status(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """Скоуп блока — тенант спрашивающего; чужая политика не видна по RLS.

    Узел парный к предыдущему: без него «экран показывает политику» было бы
    зелено и у реализации, читающей последнюю ревизию по всей таблице.
    """
    assert (await login(client, contour.manager)).status_code == 204
    neighbour = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (neighbour, f"pol-{neighbour.hex[:12]}", "Сосед"),
        )
    try:
        test_agent_policy.put_revision(
            migrated_db, neighbour, revision=1, paused=False, default_mode="auto"
        )

        answer = await client.get("/api/agent/status")
        assert answer.status_code == 200, answer.text
        assert answer.json()["policy"]["version"] is None, (
            "политика соседа доехала до экрана — блок читается не под транзакцией спрашивающего"
        )
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            conn.execute("alter table app.agent_policy disable trigger aa_agent_policy_append_only")
            try:
                conn.execute("delete from app.agent_policy where tenant_id = %s", (neighbour,))
            finally:
                conn.execute(
                    "alter table app.agent_policy enable trigger aa_agent_policy_append_only"
                )
            conn.execute("delete from app.tenant where id = %s", (neighbour,))


async def test_the_policy_block_carries_the_author_and_the_moment_of_its_revision(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """Строка «Версия {12} · {Пётр Ильин} · {дата}» собирается ИЗ ОТВЕТА целиком.

    § Экран 20 требует под заголовком секции политики три величины: номер
    ревизии, ИМЯ поставившего и МОМЕНТ. Блок отвечал только номером — то есть
    две трети строки экрану взять было неоткуда, и единственным способом её
    нарисовать оставалась выдумка на клиенте.

    Та же пара нужна ВТОРОЙ строке того же экрана: «На паузе с {дата}. {Имя}
    поставил.» Пауза — поле ТОЙ ЖЕ ревизии (решение ``06-CONTEXT``), поэтому
    автор и момент у обеих строк одни и те же по построению, а не по совпадению.

    Имя, а не идентификатор: ``created_by`` — ``uuid`` без внешнего ключа
    (ревизия обязана пережить учётку, D-15), и разрешать его в имя на клиенте
    значило бы завести второй способ узнать, как зовут человека.
    """
    assert (await login(client, contour.manager)).status_code == 204
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        row = conn.execute(
            "select display_name from app.app_user where id = %s", (contour.admin.user_id,)
        ).fetchone()
    assert row is not None
    author = str(row[0])

    test_agent_policy.put_revision(
        migrated_db,
        contour.tenant_id,
        revision=1,
        paused=True,
        default_mode="deny",
        created_by=contour.admin.user_id,
    )

    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text
    policy = answer.json()["policy"]

    assert policy["changed_by"] == author, (
        "экран не знает, КТО поставил действующую политику: строка версии и "
        "строка паузы обе называют человека, и взять его больше неоткуда"
    )
    assert policy["changed_at"] is not None, (
        "экран не знает, КОГДА поставлена действующая политика — «На паузе с …» нечем заполнить"
    )


async def test_a_revision_whose_author_is_gone_names_the_moment_and_not_a_name(
    client: AsyncClient, contour: Contour, migrated_db: str
) -> None:
    """Автор уволен ⇒ ``changed_by = null``, а момент на месте.

    ``created_by`` намеренно без внешнего ключа (D-15): ревизия обязана пережить
    учётку. Значит случай «идентификатор есть, человека нет» штатный, и ответ
    обязан его выразить — иначе строка версии либо исчезнет целиком, либо
    покажет сырой ``uuid``, который человек не проверял.
    """
    assert (await login(client, contour.manager)).status_code == 204
    test_agent_policy.put_revision(
        migrated_db,
        contour.tenant_id,
        revision=1,
        paused=False,
        default_mode="deny",
        created_by=uuid.uuid4(),
    )

    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text
    policy = answer.json()["policy"]

    assert policy["changed_by"] is None
    assert policy["changed_at"] is not None, (
        "момент потерян вместе с именем — а он свойство РЕВИЗИИ, а не человека"
    )


async def test_the_screen_is_told_exactly_what_the_model_refuses_to_make_autonomous(
    client: AsyncClient, contour: Contour
) -> None:
    """ОБЕ половины рубежа «нельзя доверить необратимое» — одним узлом.

    Рубеж живёт в МОДЕЛИ команды (план ``06-04``, правила 2 и 3): ``auto`` для
    ``COMPENSATABLE`` без зарегистрированной компенсации отклоняется валидатором
    ``agent.policy_set``. Экран обязан показать этот отказ ЗАРАНЕЕ — вариантом,
    который нельзя выбрать, — иначе администратор кликает и получает 422 без
    объяснения.

    **Но «показать» не значит «завести второй список».** Имя ``email.send``,
    набранное во фронтенде, было бы вторым домом факта модели и разошлось бы с
    ней в день, когда у почты появится компенсация. Поэтому множество приезжает
    ТЕМ ЖЕ ответом, из которого экран берёт пороги, и считается ТОЙ ЖЕ функцией,
    которой пользуется валидатор.

    Узел утверждает обе половины и ОБЕ СТОРОНЫ сужения:

    1. ручка называет множество, и оно непусто (пустое множество сделало бы
       экранную половину зелёной без единого гашения);
    2. на КАЖДОМ имени из него модель отклоняет ``auto``;
    3. на КАЖДОЙ остальной agent-команде ``auto`` проходит — иначе «вариант
       неактивен» было бы зелено и у экрана, погасившего его везде.
    """
    assert (await login(client, contour.manager)).status_code == 204

    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text
    named = answer.json()["policy"]["unrecoverable"]

    assert named, (
        "ручка не назвала ни одной необратимой команды — экран нечего гасить, "
        "и его половина рубежа стала бы зелёной ничего не проверяя"
    )
    assert named == sorted(named), "порядок множества недетерминирован — экран будет прыгать"

    for name in named:
        with pytest.raises(ValidationError) as denial:
            SetAgentPolicy(
                policy_id=uuid.uuid4(), paused=False, rules={name: "auto"}, default_mode="deny"
            )
        assert NO_WAY_BACK.format(name=name) in str(denial.value), (
            f"экран гасит «{name}», а модель это же значение принимает — "
            f"рубеж стоит только на экране, а его забыть можно"
        )

    for name, _ in model_facing_commands():
        if name in named:
            continue
        SetAgentPolicy(
            policy_id=uuid.uuid4(), paused=False, rules={name: "auto"}, default_mode="deny"
        )


async def test_the_seventh_ceiling_reaches_the_screen_and_stays_out_of_the_six(
    client: AsyncClient, contour: Contour, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Экран 20 показывает СЕМЬ потолков, и седьмой приезжает отдельным полем.

    Утверждаются два свойства, и второе не следует из первого:

    * **число доезжает и у него ОДИН владелец** — константа подменяется в модуле
      бюджетов, ответ обязан измениться. Литерал в API этот узел роняет: подмену
      он не заметит, а экран, взявший число из разметки, разойдётся с шиной
      молча (правило ``05-14``);
    * **шесть остаются шестью** — потолок стоит РЯДОМ с блоком бюджетов, а не
      внутри него. Внутри он сломал бы соответствие «ключ причины остановки ↔
      поле бюджета», на котором держится узел выше: причины ``actions_per_hour``
      в закрытом словаре нет и не будет, потому что это не бюджет ХОДА.
    """
    assert (await login(client, contour.manager)).status_code == 204

    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200, answer.text
    mode = answer.json()["mode"]

    assert len(mode["budgets"]) == 6, "седьмой потолок переехал внутрь шести бюджетов хода"
    assert mode["actions_per_hour"] == budget_module.MAX_ACTIONS_PER_HOUR

    monkeypatch.setattr(budget_module, "MAX_ACTIONS_PER_HOUR", 4242)
    shifted = await client.get("/api/agent/status")
    assert shifted.status_code == 200
    assert shifted.json()["mode"]["actions_per_hour"] == 4242, (
        "число потолка в ответе не связано с модулем бюджетов — значит на экране "
        "оно второе место жительства величины"
    )


async def test_the_output_channel_is_not_a_proposable_action(
    client: AsyncClient, contour: Contour
) -> None:
    """«Что вправе предложить» — контракт инструментов, без канала вывода (K-6).

    ``agent.propose`` объявлена agent-поверхностной, но действием не является:
    это способ записать вывод хода. Список сверяется с тем же объявлением,
    из которого собирается tool-блок промпта, — второго списка команд агента в
    продукте нет.
    """
    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200

    proposable = answer.json()["who"]["proposable"]
    assert proposable == [name for name, _ in model_facing_commands()]
    assert "agent.propose" not in proposable
    assert proposable, "пустой список сделал бы узел вечно зелёным"


async def test_thinking_answers_the_versions_by_query_not_by_log(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """AUDIT-03: «чем агент думает сейчас» — запрос, а не чтение логов.

    Промпт живой (его владелец — бэкенд), модель и движок приезжают из
    ПОСЛЕДНЕГО закрытого хода вместе с ``as_of`` — моментом этого хода. Узел
    утверждает и метку: без неё строка «то, чем агент думает сейчас» оказалась
    бы сильнее данных, которые под ней лежат.
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    seed_neighbour_with_a_fresh_run(owner, model_file="чужая-модель.gguf")
    earlier = datetime.now(UTC) - timedelta(hours=3)
    latest = datetime.now(UTC) - timedelta(hours=1)
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        started_at=earlier,
        finished_at=earlier,
        outcome="proposed",
        finished_by="loop",
        model_file="старая-модель.gguf",
        engine_version="0.2.0",
    )
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        started_at=latest,
        finished_at=latest,
        outcome="nothing_to_do",
        finished_by="loop",
        model_file="GigaChat3.1-10B-A1.8B-q4_K_M.gguf",
        engine_version="0.2.1",
    )

    # Ход НОВЕЕ обоих, но модели он не знал: эскалация до первого ответа
    # модели. Версии обязаны прийти из хода, который их ЗНАЛ, — иначе экран
    # показал бы метку времени под пустым значением.
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        outcome="escalated",
        blocker="model_down",
        finished_by="loop",
    )

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200

    thinking = answer.json()["thinking"]
    assert thinking["prompt_version"] == AGENT_PROMPT_VERSION
    assert thinking["prompt_sha256"] == prompt_sha256()
    assert thinking["model_file"] == "GigaChat3.1-10B-A1.8B-q4_K_M.gguf"
    assert thinking["engine_version"] == "0.2.1"
    assert datetime.fromisoformat(thinking["as_of"]) == latest
    assert answer.json()["who"]["tenant_name"] == "Тестовый контур"


async def test_without_a_single_turn_the_versions_of_the_model_are_null(
    client: AsyncClient, contour: Contour
) -> None:
    """Ходов нет — модель и движок ``null``, и это не ошибка.

    Промпт при этом известен всегда: его владелец не ход, а модуль промпта.
    Выдуманное значение здесь было бы хуже пустого — оно называло бы модель,
    которая в этом контуре ни разу не отвечала.
    """
    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/status")
    assert answer.status_code == 200

    thinking = answer.json()["thinking"]
    assert thinking["model_file"] is None
    assert thinking["engine_version"] is None
    assert thinking["as_of"] is None
    assert thinking["prompt_sha256"] == prompt_sha256()


async def test_the_status_says_nothing_without_a_session(client: AsyncClient) -> None:
    """Ручка настроек без сессии — 401 (T-05-10-05)."""
    answer = await client.get("/api/agent/status")
    assert answer.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/agent/runs — журнал и сводка, скоупленные видимостью спрашивающего
# ---------------------------------------------------------------------------


async def test_a_turn_on_an_invisible_client_is_absent_from_the_list_and_the_count(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P5-17 и D-18: скоуп журнала и сводки — видимость СПРАШИВАЮЩЕГО.

    Узел стоит на ДВУХ пользователях с разной видимостью, и обе стороны
    утверждаются. Одной стороны мало: «менеджер видит один ход» зелено и у
    контура, в котором второго хода просто нет, — поэтому администратор обязан
    увидеть оба, а менеджер ровно один, и сводка обязана сойтись с ним же.
    Сводка по невидимым записям — оракул существования: строка «Ходов 128» при
    трёх видимых клиентах называет объём контура.
    """
    agent_id = seed_agent(owner, contour)
    theirs = seed_client(
        owner, contour, responsible=contour.admin.user_id, legal_name="ООО «Невидимка»"
    )
    ours = seed_client(
        owner, contour, responsible=contour.manager.user_id, legal_name="ООО «Ветропарк»"
    )
    moment = datetime.now(UTC) - timedelta(minutes=30)
    for client_id in (theirs, ours):
        seed_run(
            owner,
            contour,
            client_id=client_id,
            actor_id=agent_id,
            started_at=moment,
            finished_at=moment + timedelta(seconds=78),
            outcome="proposed",
            finished_by="loop",
        )

    assert (await login(client, contour.admin)).status_code == 204
    wide = await client.get("/api/agent/runs")
    assert wide.status_code == 200, wide.text
    assert {row["client_name"] for row in wide.json()["items"]} == {
        "ООО «Невидимка»",
        "ООО «Ветропарк»",
    }
    assert wide.json()["summary"]["runs"] == 2

    client.cookies.clear()
    assert (await login(client, contour.manager)).status_code == 204
    narrow = await client.get("/api/agent/runs")
    assert narrow.status_code == 200, narrow.text
    body = narrow.json()
    assert [row["client_name"] for row in body["items"]] == ["ООО «Ветропарк»"]
    assert str(theirs) not in narrow.text
    assert body["summary"]["runs"] == 1
    assert body["summary"]["proposed"] == 1


async def test_the_four_numbers_of_the_summary_add_up_and_cover_the_last_day(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сводка считает ЗАКРЫТЫЕ ходы за сутки; журнал — двадцать последних.

    Четыре числа обязаны сходиться сложением: человек имеет право проверить
    «Ходов 128 = 34 + 2 + 92» на экране. Поэтому идущий ход в сводку не входит
    (исхода у него ещё нет) и строкой журнала не становится: про него
    спрашивают отдельно (K-5).
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    now = datetime.now(UTC)
    outcomes = ("proposed", "escalated", "nothing_to_do", "nothing_to_do")
    for index, outcome in enumerate(outcomes):
        started = now - timedelta(minutes=10 + index)
        seed_run(
            owner,
            contour,
            client_id=client_id,
            actor_id=agent_id,
            started_at=started,
            finished_at=started + timedelta(seconds=60),
            outcome=outcome,
            blocker="budget_time" if outcome == "escalated" else None,
            finished_by="loop",
        )
    # Позавчерашний ход: в журнале он есть, в сводке за сутки — нет.
    older = now - timedelta(days=2)
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        started_at=older,
        finished_at=older + timedelta(seconds=60),
        outcome="proposed",
        finished_by="loop",
    )
    # Идущий ход: ни строкой журнала, ни единицей сводки.
    seed_run(owner, contour, client_id=client_id, actor_id=agent_id, started_at=now)

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/runs")
    assert answer.status_code == 200, answer.text
    body = answer.json()

    summary = body["summary"]
    assert summary["runs"] == 4
    assert summary["proposed"] == 1
    assert summary["escalated"] == 1
    assert summary["nothing_to_do"] == 2
    assert summary["runs"] == summary["proposed"] + summary["escalated"] + summary["nothing_to_do"]
    assert datetime.fromisoformat(summary["since"]) < now

    assert len(body["items"]) == 5, "журнал — двадцать последних независимо от суток"
    moments = [datetime.fromisoformat(row["started_at"]) for row in body["items"]]
    assert moments == sorted(moments, reverse=True), "сверху — самый свежий ход"
    assert all(row["outcome"] is not None for row in body["items"])


async def test_the_duration_is_a_number_and_the_link_exists_only_where_the_record_does(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Длительность считает сервер; ``event_id`` есть у записи и ``null`` без неё.

    У исхода «предложений нет» строки ленты не существует по построению
    (P5-08), и это НЕ «не нашли»: клик по такой строке ведёт на карточку, а не
    на запись. Различие утверждается узлом, чтобы его не приняли за дефект.
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    now = datetime.now(UTC)
    spoken_started = now - timedelta(minutes=5)
    silent_started = now - timedelta(minutes=6)
    spoken = seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        started_at=spoken_started,
        finished_at=spoken_started + timedelta(milliseconds=78_500),
        outcome="proposed",
        finished_by="loop",
    )
    silent = seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        started_at=silent_started,
        finished_at=silent_started + timedelta(seconds=12),
        outcome="nothing_to_do",
        finished_by="loop",
    )
    event_id = seed_feed_row(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        run_id=spoken,
        outcome="proposed",
    )

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/runs")
    assert answer.status_code == 200, answer.text

    rows = {row["run_id"]: row for row in answer.json()["items"]}
    assert rows[str(spoken)]["duration_ms"] == 78_500
    assert rows[str(spoken)]["event_id"] == str(event_id)
    assert rows[str(silent)]["duration_ms"] == 12_000
    assert rows[str(silent)]["event_id"] is None
    assert rows[str(spoken)]["client_id"] == str(client_id)


async def test_the_empty_state_answers_two_hundred_with_zeros(
    client: AsyncClient, contour: Contour
) -> None:
    """Ходов нет — пустой список и нули, а не 404.

    Пустое состояние Экрана 17 («Ходы появятся здесь после первого входящего
    письма») — это ответ, а не ошибка: 404 заставил бы браузер отличать «агент
    не ходил» от «страницы нет».
    """
    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get("/api/agent/runs")
    assert answer.status_code == 200, answer.text

    body = answer.json()
    assert body["items"] == []
    assert body["summary"]["runs"] == 0
    assert body["summary"]["proposed"] == 0
    assert body["summary"]["escalated"] == 0
    assert body["summary"]["nothing_to_do"] == 0


async def test_the_journal_says_nothing_without_a_session(client: AsyncClient) -> None:
    """Журнал ходов без сессии — 401 (T-05-10-05)."""
    answer = await client.get("/api/agent/runs")
    assert answer.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/clients/{client_id}/agent-pending — «идёт ход» как СОСТОЯНИЕ (K-5)
# ---------------------------------------------------------------------------


async def test_a_running_turn_is_a_state_the_client_asks_for(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Идущий ход отвечается парой «с какого момента» и «по какому письму».

    Из этой пары клиент рисует строку ожидания: «Агент разбирает письмо
    „{тема}“». Тема берётся у письма-триггера, а не сочиняется ручкой.
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    letter = seed_interaction(owner, contour, client_id, subject="Счёт за август")
    started = datetime.now(UTC) - timedelta(seconds=40)
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        trigger_event_id=letter,
        started_at=started,
    )

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get(f"/api/clients/{client_id}/agent-pending")
    assert answer.status_code == 200, answer.text

    body = answer.json()
    assert body is not None
    assert datetime.fromisoformat(body["since"]) == started
    assert body["subject"] == "Счёт за август"


async def test_a_closed_turn_gives_no_pending_state(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ход, закрытый петлёй ИЛИ watchdog'ом, идущим не считается.

    Оба случая проверяются вместе: закрытие watchdog'ом отличается от закрытия
    петлёй колонкой ``finished_by``, и реализация, смотрящая на неё вместо
    исхода, была бы зелена ровно на одной из двух ветвей.
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    assert (await login(client, contour.manager)).status_code == 204

    for finished_by, outcome in (("loop", "proposed"), ("watchdog", "escalated")):
        # Своё письмо на каждую ветвь: дедуп хода живёт в БД
        # (``agent_run_trigger_uq``), и второй ход по тому же триггеру упёрся бы
        # в него — то есть узел падал бы на ЗАВЕДЕНИИ обстановки, а не на
        # предмете.
        letter = seed_interaction(owner, contour, client_id, subject=f"Счёт {finished_by}")
        moment = datetime.now(UTC) - timedelta(seconds=30)
        seed_run(
            owner,
            contour,
            client_id=client_id,
            actor_id=agent_id,
            trigger_event_id=letter,
            started_at=moment,
            finished_at=moment + timedelta(seconds=20),
            outcome=outcome,
            blocker="budget_time" if outcome == "escalated" else None,
            finished_by=finished_by,
        )
        answer = await client.get(f"/api/clients/{client_id}/agent-pending")
        assert answer.status_code == 200, answer.text
        assert answer.json() is None, f"ход, закрытый {finished_by}, не идёт"


async def test_a_turn_older_than_the_time_budget_is_not_pending(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """P5-07: строка ожидания не висит дольше бюджета, и гарантирует это СЕРВЕР.

    Ход старше пяти минут считается завершающимся — его подберёт watchdog, и
    человек увидит исход, а не вечную заглушку. Второй таймер в браузере
    разошёлся бы с серверным на первой же правке бюджета.
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    letter = seed_interaction(owner, contour, client_id, subject="Счёт за август")
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        trigger_event_id=letter,
        started_at=datetime.now(UTC) - timedelta(minutes=6),
    )

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get(f"/api/clients/{client_id}/agent-pending")
    assert answer.status_code == 200, answer.text
    assert answer.json() is None


async def test_an_invisible_client_answers_null_and_so_does_a_missing_one(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """D-18: «хода нет», «клиента не видно» и «клиента нет» отвечаются одинаково.

    Ни 403, ни 404: код и тело обязаны совпадать, иначе ручка становится
    оракулом существования — по разнице ответов узнаётся, что карточка с таким
    идентификатором в контуре есть.
    """
    agent_id = seed_agent(owner, contour)
    theirs = seed_client(owner, contour, responsible=contour.admin.user_id)
    letter = seed_interaction(owner, contour, theirs, subject="Чужое письмо")
    seed_run(
        owner,
        contour,
        client_id=theirs,
        actor_id=agent_id,
        trigger_event_id=letter,
        started_at=datetime.now(UTC),
    )

    assert (await login(client, contour.manager)).status_code == 204
    hidden = await client.get(f"/api/clients/{theirs}/agent-pending")
    absent = await client.get(f"/api/clients/{uuid.uuid4()}/agent-pending")

    assert hidden.status_code == 200, hidden.text
    assert hidden.json() is None
    assert (absent.status_code, absent.json()) == (hidden.status_code, hidden.json())

    # А владельцу карточки тот же ход виден: узел выше зелен не потому, что
    # хода нет вовсе.
    client.cookies.clear()
    assert (await login(client, contour.admin)).status_code == 204
    visible = await client.get(f"/api/clients/{theirs}/agent-pending")
    assert visible.status_code == 200
    assert visible.json() is not None


async def test_the_feed_gets_no_row_about_a_started_turn(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """K-5 буквально: состояние СПРАШИВАЮТ, а лента остаётся неизменной.

    Узел утверждает не форму ответа, а ОТСУТСТВИЕ строки. Строку «агент
    разбирает письмо» естественно захотеть показать тем же механизмом, каким
    показывается всё остальное в ленте, — то есть записью; в append-only ленте
    такая запись либо потребовала бы правки (нельзя), либо осталась бы второй
    строкой об одном ходе (ложь). Поэтому лента считается до и после.
    """
    agent_id = seed_agent(owner, contour)
    client_id = seed_client(owner, contour, responsible=contour.manager.user_id)
    letter = seed_interaction(owner, contour, client_id, subject="Счёт за август")
    before = feed_size(owner, contour)
    seed_run(
        owner,
        contour,
        client_id=client_id,
        actor_id=agent_id,
        trigger_event_id=letter,
        started_at=datetime.now(UTC),
    )

    assert (await login(client, contour.manager)).status_code == 204
    answer = await client.get(f"/api/clients/{client_id}/agent-pending")
    assert answer.status_code == 200, answer.text
    assert answer.json() is not None, "ход идёт — иначе узел ниже вечно зелёный"

    assert feed_size(owner, contour) == before, "начатый ход не пишет в ленту НИ ОДНОЙ строки"


async def test_the_pending_state_says_nothing_without_a_session(client: AsyncClient) -> None:
    """Состояние хода без сессии — 401 (T-05-10-05)."""
    answer = await client.get(f"/api/clients/{uuid.uuid4()}/agent-pending")
    assert answer.status_code == 401
