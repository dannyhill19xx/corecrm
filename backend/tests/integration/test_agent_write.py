"""Право записи: агент САМ меняет карточку, и человек откатывает это в один клик.

Самый ответственный файл фазы: за ним стоит первое право агента писать в домен.
Поэтому здесь настоящее всё, кроме модели и индекса, — Postgres с RLS, шина со
всеми восемью шагами и тремя предикатами актора-агента, политика тенанта
строкой в таблице, бессрочный журнал, лента и продуктовый путь отката через
HTTP. Двойники ровно два, и оба про сеть: индекс и решение модели.

**Права берутся ПРОДУКТОВЫЕ, и это отличает этот файл от соседних.**
``test_agent_run.py`` дописывает capability в зависимости хода явно — там
предмет ПРЕДИКАТ петли, и узел, зависящий от данных прав, краснел бы не о том.
Здесь предмет ровно обратный: что права ДОЕХАЛИ — и в код (``DEFAULT_ROLES``),
и в данные (ревизия ``0019``). Поэтому набор не дописывается ни разу.

**Три замка сняты порознь, и снят из них этим планом ровно ОДИН.**

* *capability* — выдаётся здесь, ревизией ``0019`` и правкой ``app/defaults.py``;
* *shadow* — переключатель ПРОЦЕССА, умолчание «включён». Узлы снимают его
  явно, каждый себе: право записи выдаётся В КОНТУРЕ, где shadow остаётся
  рубежом, и снятие его — это отдельное решение поставки, а не следствие прав;
* *политика тенанта* — данные. Её каждый узел ставит себе САМ и продуктовой
  командой ``agent.policy_set``, а не вставкой в таблицу: узел, подкрутивший
  фикстуру мимо команды, проверял бы состояние БД, которого продукт не умеет
  создавать.

**Порядок узлов в файле — часть гейта.** ``T-06-06-03`` стоит первым: если
перехват отказов (задача 2 плана ``06-06``) не исполнен, ход с неприменимой
командой выходит из ``run_agent_turn`` наружу и оставляет ``outcome is null`` —
и права выдавать нельзя. Красный первый узел означает «не выдавайте», а не
«поправьте узел».
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.agent.budget import RunBudget
from corecrm.app.agent.loop import AgentDeps, Outcome, Trigger, run_agent_turn
from corecrm.app.bus import CommandBus
from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import Role
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME
from tests.integration import test_agent_run, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
domain = test_bus.domain
owner = test_bus.owner

StubDecision = test_agent_run.StubDecision
StubRetrieval = test_agent_run.StubRetrieval
PLACEHOLDER_CLIENT_ID = test_agent_run.PLACEHOLDER_CLIENT_ID

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Новое значение короткого имени. Литерал полосы: предмет — то, что доменная
#: таблица РАЗЛИЧАЕТСЯ до и после, а не совпадение с какой-то константой.
NEW_SHORT_NAME = "Северный Стандарт (проверено агентом)"


@pytest.fixture(autouse=True)
def _settings_cache_is_clean() -> Any:
    """Умолчание полосы — shadow ВКЛЮЧЁН, как в контуре без настройки."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _card(conn: psycopg.Connection[TupleRow], client_id: uuid.UUID) -> tuple[Any, ...]:
    """Шесть ключей ядра карточки — ДОМЕННОЕ состояние, а не лог о нём."""
    return test_agent_run._card_of(conn, client_id)


async def _a_turn_with_product_rights(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    decision: StubDecision,
    *,
    client_id: uuid.UUID | None = None,
    budget: Any = RunBudget,
) -> tuple[Trigger, AgentDeps, uuid.UUID]:
    """Ход с ПРОДУКТОВЫМ набором прав роли ``agent``: снят только shadow.

    ``AgentDeps.capabilities`` не передаётся вовсе — набор приезжает из
    ``DEFAULT_ROLES`` фабрикой по умолчанию. Это и есть предмет файла: ход
    обязан быть зелен с тем набором, который получит поставка, а не с
    дописанным.

    ``client_id`` и ``budget`` — две именованные поблажки для узлов, которым
    нужны ДВА хода в одном контуре. Карточка переиспользуется потому, что
    ``seed_client`` называет ИНН литералом, а он уникален на тенанта; бюджет
    подменяется потому, что второй ход по той же карточке иначе отсекает
    cooldown — шестой бюджет ``AGENT-09``, и отсекает верно. Умолчания у обоих
    продуктовые: узел, ничего не передавший, получает то же, что поставка.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = test_bus.seed_client(owner, domain) if client_id is None else client_id
    interaction_id = test_agent_run._letter(owner, domain.tenant_id, client_id)
    span_id = test_agent_run.a_span(owner, domain.tenant_id, client_id)
    deps = AgentDeps(
        bus=CommandBus(database),
        retrieval=StubRetrieval(refs=(str(span_id),)),
        decision=decision,
        actor_id=agent_user,
        budget=budget,
    )
    return test_agent_run.a_trigger(domain, client_id, interaction_id), deps, client_id


async def _set_policy(http: AsyncClient, person: Any, **rules: str) -> int:
    """Поставить ревизию политики ПРОДУКТОВОЙ командой под администратором.

    Не фикстурой и не вставкой в таблицу: предусловие сквозного узла — часть
    узла. Тенант, чья политика не настроена, пишущего агента не получает вовсе
    (fail-closed №1), и узел, подкрутивший это мимо команды, проверял бы
    состояние БД, которого продукт не умеет создавать.

    Заодно это единственная проба того, что ``agent_policy:update`` доехало до
    роли ``admin`` данными: без ревизии ``0019`` команда отказала бы правами.
    """
    await login(http, person)
    response = await test_bus.send(
        http,
        "agent.policy_set",
        {
            "policy_id": str(uuid.uuid4()),
            "paused": False,
            "rules": dict(rules),
            "default_mode": "deny",
        },
        key=f"policy-{uuid.uuid4()}",
    )
    assert response.status_code == 200, response.text
    return int(response.json()["action_id"])


def _agent_actions(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    """Состоявшиеся действия АГЕНТА с их провенансом — то, что читает откат."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, command, actor_kind, run_id, policy_revision, undone_by"
            "  from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and outcome = 'ok'"
            " order by id",
            (tenant_id,),
        )
    ]


def _no_cooldown() -> RunBudget:
    """Бюджет хода без шестого потолка — для узлов с ДВУМЯ ходами по карточке.

    Продуктовый cooldown отсекает второй ход по той же записи, и отсекает
    ВЕРНО (``AGENT-09``, бюджет 6): узел, ждущий его вживую, стоял бы минуты.
    Меняется ровно одна величина, остальные пять остаются продуктовыми.
    """
    return RunBudget(cooldown_seconds=0.0)


def _a_bad_tax_id() -> StubDecision:
    """Решение, которое обработчик отвергнет по инварианту домена.

    Карточку двойник называет ВЫДУМАННУЮ — как живая модель; подставит верную
    петля. Форма взята у ``test_agent_run.StubDecision`` и не копируется.
    """
    return StubDecision(
        name="client.update_fields",
        arguments={"client_id": PLACEHOLDER_CLIENT_ID, "fields": {"inn": "123"}},
    )


def _a_rename(**overrides: Any) -> StubDecision:
    """Решение, которое обработчик ПРИМЕТ: правка короткого имени карточки."""
    return StubDecision(
        name="client.update_fields",
        arguments={
            "client_id": PLACEHOLDER_CLIENT_ID,
            "fields": {"short_name": NEW_SHORT_NAME},
        },
        **overrides,
    )


def _a_letter_to_the_client(**overrides: Any) -> StubDecision:
    """Решение класса ``COMPENSATABLE``: письмо клиенту.

    Единственная такая команда на agent-поверхности сегодня — и именно поэтому
    она здесь: гейт конъюнкции стоит только перед ``COMPENSATABLE``, и проверить
    его больше не на чем. Адрес — контурный: настоящих писем наружу полоса не
    шлёт, а до обработчика ход в этих узлах и не доходит.
    """
    return StubDecision(
        name="email.send",
        arguments={
            "client_id": PLACEHOLDER_CLIENT_ID,
            "to_addr": "client@corecrm.test",
            "subject": "О сроках приёмки",
            "body": "Подтверждаем перенос приёмки на две недели.",
        },
        **overrides,
    )


# ---------------------------------------------------------------------------
# T-06-06-03 — ГЕЙТ ПОРЯДКА. Стоит первым: красный означает «права не выдавать»
# ---------------------------------------------------------------------------


async def test_a_turn_with_an_inapplicable_command_is_closed_by_an_outcome(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Гейт порядка волны 4: право записи выдаётся ТОЛЬКО поверх перехвата.

    Дефект, который фаза создаёт по построению, закрывается ТЕМ ЖЕ планом, что
    выдаёт право. До выдачи прав доменный отказ не наступал ни разу — shadow
    резал исполнение раньше обработчика; добор ``05-23`` измерил объём
    неизменным набором: **22 из 45 routing-кейсов** называют команду,
    неприменимую под триггером фазы.

    Если задача 2 плана ``06-06`` не исполнена, ``CommandRejected`` от
    обработчика не ловит ни один из шести ``except`` в ``_turn``: исключение
    выходит из ``run_agent_turn``, строка ``app.agent_run`` остаётся с
    ``outcome is null``, и ход «просто заканчивается» — исход, который критерий
    3 роадмапа объявляет невозможным. **Красный этот узел означает «права не
    выдавайте», а не «поправьте узел».**
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "auto"})
    assert revision > 0
    trigger, deps, client_id = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_bad_tax_id()
    )
    before = _card(owner, client_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, f"строк ленты {len(feed)}, а обязана быть одна"
    run = test_agent_run.run_row(owner, feed[0][4]["run_id"])
    assert run is not None, "строка хода исчезла"
    assert run[0] is not None, "ход остался с outcome is null — перехват отказов не поставлен"
    assert run[:2] == ("escalated", "domain_rejected"), f"ход закрыт как {run}"
    assert _card(owner, client_id) == before, "домен сдвинут отказавшей командой"


# ---------------------------------------------------------------------------
# Сквозной узел: агент написал — человек откатил
# ---------------------------------------------------------------------------


async def test_the_agent_changes_the_card_itself_and_a_human_takes_it_back(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Право записи, доказанное ДОМЕННОЙ таблицей, и откат, доказанный ею же.

    Предмет — четыре утверждения, и ни одно не выводится из остальных:

    1. **``public.client`` РАЗЛИЧАЕТСЯ до и после хода.** «Агент изменил
       карточку» и «агент записал, что изменил карточку» — разные утверждения, и
       первое проверяется только чтением доменной таблицы. Лог о действии тут не
       свидетель.
    2. **Строка ``app.action_log`` несёт провенанс целиком:** ``actor_kind =
       'agent'``, ``run_id`` ТОГО хода и ``policy_revision`` ТОЙ ревизии, которую
       узел поставил командой. Версия политики уезжает в бессрочный журнал
       ДО вставки строки (``bus``, шаг 3½): дописать её потом нельзя —
       append-only-триггер разрешает менять три колонки, и её среди них нет.
    3. **Человек откатывает это ПРОДУКТОВЫМ путём** — ``POST
       /api/actions/{id}/revert``, тем же, каким нажимает кнопку, — и поле
       возвращается к прежнему значению.
    4. **Откат стоит своей строкой в журнале** и помечает откатанное действие:
       откат сам обратим и сам попадает в аудит (D-12).

    Живая модель здесь не нужна и не должна быть нужна: вся механика фазы 6
    проверяема подложенным решением, и это условие плана, а не уступка
    обстоятельствам — ход на живой модели стоит ≈76 с и не воспроизводим.
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "auto"})
    assert revision > 0
    trigger, deps, client_id = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_rename()
    )
    before = _card(owner, client_id)

    assert await run_agent_turn(trigger, deps) is Outcome.PROPOSED

    after = _card(owner, client_id)
    assert after != before, (
        "доменная таблица не сдвинулась: агент не получил права записи "
        "(или получил в коде и не получил в данных)"
    )
    assert after[1] == NEW_SHORT_NAME, f"короткое имя {after[1]!r} — правка ушла не туда"

    actions = _agent_actions(owner, domain.tenant_id)
    written = [row for row in actions if row[1] == "client.update_fields"]
    assert len(written) == 1, f"действий агента по карточке {len(written)}, а обязано быть одно"
    action_id, _, actor_kind, run_id, policy_revision, undone_by = written[0]
    assert actor_kind == "agent"
    assert run_id is not None, "действие агента не несёт run_id (AUDIT-06)"
    assert str(run_id) == str(test_agent_run.only_run_of(owner, domain.tenant_id))
    assert policy_revision == 1, (
        f"действие несёт ревизию политики {policy_revision}, а прошло по ревизии 1 — "
        f"той, которую узел поставил командой"
    )
    assert undone_by is None, "действие откачено раньше, чем человек нажал"

    await login(client, domain.admin)
    undone = await client.post(
        f"/api/actions/{action_id}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )
    assert undone.status_code == 200, undone.text
    revert_action_id = int(undone.json()["action_id"])

    assert _card(owner, client_id) == before, "откат не вернул карточку к прежнему значению"

    marked = owner.execute(
        "select undone_by from app.action_log where id = %s", (action_id,)
    ).fetchone()
    assert marked is not None and marked[0] == revert_action_id, (
        "откатанное действие не помечено: откат состоялся, а бессрочный журнал об этом молчит"
    )
    revert_row = owner.execute(
        "select command, actor_kind from app.action_log where id = %s", (revert_action_id,)
    ).fetchone()
    assert revert_row == ("action.revert", "human"), (
        f"откат стоит в журнале как {revert_row}, а обязан — своей строкой действием человека"
    )


async def test_the_same_turn_without_the_policy_change_only_asks(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Зеркало сквозного узла: решает ПОЛИТИКА, а не наличие права.

    Ход тот же, права те же, shadow снят так же — меняется одно: порог
    ``client.update_fields``. При «Спрашивает» домен не трогается вовсе, и ход
    закрывается ШТАТНЫМ исходом ``gated``: команда правомерна, права есть,
    обратимость объявлена — не хватает нажатия человека.

    Без этой половины сквозной узел доказывал бы только «право работает». Вместе
    они доказывают то, что требуется: право — не разрешение, разрешение — это
    политика тенанта, и человек ею управляет.

    **Порог ставится ЯВНО, а не берётся умолчанием**, и разница названа: тенант
    БЕЗ ревизии политики получает ``deny`` первым рубежом fail-closed, то есть
    ``policy_denied`` (этот случай измеряет ``test_agent_run.py``). Умолчание
    ``client.update_fields: gate`` приезжает планом ``06-07``; узел от него не
    зависит и переживёт его появление.
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "gate"})
    assert revision > 0
    trigger, deps, client_id = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_rename()
    )
    before = _card(owner, client_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    run = test_agent_run.run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[:2] == ("escalated", "gated"), f"ход закрыт как {run}"
    assert _card(owner, client_id) == before, "порог «Спрашивает» пропустил правку в домен"

    # Канал вывода (`agent.propose`) из счёта исключён, и это не послабление:
    # он и есть СПОСОБ, которым ход довёл дело до человека, поэтому его строка
    # обязана быть. Предикат политики его тоже не спрашивает — политикой он не
    # проходил (`_agent_domain_action` в шине). Предмет узла — ДОМЕННОЕ действие,
    # и вот его быть не должно.
    written = [row for row in _agent_actions(owner, domain.tenant_id) if row[1] != PROPOSE_NAME]
    assert written == [], (
        f"у хода, отклонённого порогом, появилось СОСТОЯВШЕЕСЯ доменное действие: {written}"
    )


# ---------------------------------------------------------------------------
# AGENT-05: «высокая уверенность» — конъюнкция предикатов, а не балл
# ---------------------------------------------------------------------------


async def test_a_compensatable_action_on_a_thin_justification_is_gated_as_not_confident(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ход не сослался ни на один фрагмент — действие с внешним эффектом не идёт.

    Дыра, которую закрывает предикат 1, живая: ``resolve_facts`` отклоняет ход,
    когда ссылка НЕ РАЗРЕШИЛАСЬ, но пустой перечень фактов возвращает молча —
    модель вправе не сослаться ни на что. До этого гейта такой ход доходил до
    попытки команды, то есть письмо клиенту ушло бы на обосновании, которое не
    проверяется ничем.

    Ключ ``not_confident``, а не ``gated``, и различие несущее: ``gated``
    означает «политика тенанта сказала СПРАШИВАЕТ» — решение администратора;
    ``not_confident`` означает «конъюнкция четырёх предикатов ложна» —
    состояние обоснования. В ленте и в метрике «Нужен человек» человек обязан
    отличать одно от другого; ``out_of_scope`` и ``answer_unusable`` разведены
    ровно за это.
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "auto"})
    assert revision > 0
    trigger, deps, client_id = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_letter_to_the_client(facts=())
    )
    before = _card(owner, client_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    run = test_agent_run.run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[:2] == ("escalated", "not_confident"), f"ход закрыт как {run}"
    assert _card(owner, client_id) == before, "домен сдвинут ходом, не прошедшим конъюнкцию"

    written = [row for row in _agent_actions(owner, domain.tenant_id) if row[1] != PROPOSE_NAME]
    assert written == [], (
        f"у хода, отклонённого конъюнкцией, появилось доменное действие: {written}"
    )


async def test_the_confidence_gate_and_the_policy_gate_close_a_turn_with_different_keys(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``gated`` и ``not_confident`` — разные ключи о разных причинах.

    Узел утверждает РАЗЛИЧИЕ, а не каждый ключ по отдельности: слитый ключ
    сделал бы ленту и метрику «Нужен человек» неразличимыми ровно там, где
    человек обязан различать — «админ поставил порог» против «агент не был
    уверен». Оба хода идут в ОДНОМ контуре и с одной ревизией политики, поэтому
    единственная разница между ними — та, которую узел и называет.
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "gate"})
    assert revision > 0

    gated_trigger, gated_deps, card = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_rename(), budget=_no_cooldown
    )
    assert await run_agent_turn(gated_trigger, gated_deps) is Outcome.ESCALATED

    unsure_trigger, unsure_deps, _ = await _a_turn_with_product_rights(
        domain,
        owner,
        database,
        agent_user,
        monkeypatch,
        _a_letter_to_the_client(facts=()),
        client_id=card,
        budget=_no_cooldown,
    )
    assert await run_agent_turn(unsure_trigger, unsure_deps) is Outcome.ESCALATED

    keys = [
        row[0]
        for row in owner.execute(
            "select blocker from app.agent_run where tenant_id = %s order by started_at",
            (domain.tenant_id,),
        )
    ]
    assert keys == ["gated", "not_confident"], (
        f"два хода закрыты ключами {keys}: причина остановки перестала различаться"
    )


async def test_the_confidence_gate_lets_a_full_justification_through_and_policy_stops_it(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Граница AGENT-05, показанная ПОВЕДЕНИЕМ: конъюнкция сходится — и что?

    Тот же ход, что и в узле выше, с полным обоснованием: конъюнкция истинна,
    гейт уверенности пропускает, и ход всё равно не отправляет письма —
    останавливает его ПОЛИТИКА (``email.send`` не названа в ревизии, умолчание
    ``deny``). Это и есть граница требования: механизм «делает сам при высокой
    уверенности» построен, а применять его сегодня не к чему.

    Узел вдобавок доказывает, что гейт не красный всегда: конъюнкция,
    недостижимо-ложная, была бы неотличима от запрета всех ``compensatable``.
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "auto"})
    assert revision > 0
    trigger, deps, client_id = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_letter_to_the_client()
    )

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    run = test_agent_run.run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[:2] == ("escalated", "policy_denied"), (
        f"ход закрыт как {run}: полное обоснование обязано пройти конъюнкцию и "
        f"упереться в политику, а не в уверенность"
    )


async def test_a_reversible_action_is_not_gated_by_the_confidence_conjunction(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AGENT-04: обратимое агент делает САМ, и второго гейта над ним нет.

    Ход тот же, что у ``not_confident`` выше, и обоснование у него такое же
    тощее — ни одного факта, то есть конъюнкция на нём ЛОЖНА. Разница одна:
    команда ``REVERSIBLE``. Добавить сюда конъюнкцию значило бы переписать
    требование: «обратимое агент делает сам» перестало бы быть верным ровно в
    той мере, в какой модель поленилась сослаться.

    **Исход у такого хода ``escalated``, и причина у него ДРУГАЯ — замер, а не
    ожидание.** Ход тронул домен и упёрся в канал вывода: ``agent.propose`` с
    ``outcome='proposed'`` требует хотя бы одного факта (``EMPTY_FACTS``,
    модель команды), поэтому предложение не строится и ход закрывается
    ``answer_unusable``. Механизм этот существует с ревизии ``0015`` и к
    уверенности отношения не имеет — но именно он показывает асимметрию, ради
    которой предикат 1 и стоит: у ``REVERSIBLE`` действие УЖЕ состоялось и
    откатывается кнопкой, у ``COMPENSATABLE`` откатывать было бы нечем.

    Утверждается поэтому ДВА факта: карточка сдвинулась (конъюнкция обратимое не
    остановила) и ключ причины — не ``not_confident``.
    """
    revision = await _set_policy(client, domain.admin, **{"client.update_fields": "auto"})
    assert revision > 0
    trigger, deps, client_id = await _a_turn_with_product_rights(
        domain, owner, database, agent_user, monkeypatch, _a_rename(facts=())
    )
    before = _card(owner, client_id)

    assert await run_agent_turn(trigger, deps) is Outcome.ESCALATED

    after = _card(owner, client_id)
    assert after != before and after[1] == NEW_SHORT_NAME, (
        "обратимое действие не состоялось: конъюнкция уверенности встала не на своём месте"
    )

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    run = test_agent_run.run_row(owner, feed[0][4]["run_id"])
    assert run is not None and run[:2] == ("escalated", "answer_unusable"), (
        f"ход закрыт как {run}: обратимое действие остановлено уверенностью, "
        f"а AGENT-04 требует обратного"
    )


# ---------------------------------------------------------------------------
# Права — ДАННЫЕ, а не код (Pitfall 8): обе половины проверяются порознь
# ---------------------------------------------------------------------------


def test_the_agent_role_carries_its_write_capabilities_in_the_code() -> None:
    """Половина ПЕРВАЯ: ``DEFAULT_ROLES`` — источник прав нового тенанта.

    Отсюда их берут онбординг, сид (``seed/generator.py``) и актор процесса
    агента (``cli.py``, ``loop.py``). Правка только этой половины оставила бы
    существующие контуры без прав; правка только миграции — процесс агента,
    который строит актора из кода.

    Множество сравнивается ТОЧНОЕ: право, добавленное «за компанию», роняет
    узел ИМЕНЕМ. Ни ``triage:resolve``, ни ``client:create`` агент не получает —
    они отклоняются доменом при любом ответе модели, и право на них было бы
    декоративным, то есть создавало бы ложное представление о рубеже.

    **Пара почты приехала волной 5 (план ``06-07``), и ``email:send`` в ней —
    НЕ описка.** Тем планом снят СЛУЧАЙНЫЙ рубеж «процесс агента собран без
    порта почты» и на его место поставлен ОБЪЯВЛЕННЫЙ — ``email.send: deny`` в
    дефолтной политике тенанта. Право выдано затем, чтобы отказ приходил от
    ПОЛИТИКИ: без него снятие ``deny`` не изменило бы ничего, и рубеж был бы
    недоказуем срывом (``tests/integration/test_email_draft.py``).
    """
    assert capabilities_of(Role.AGENT) == frozenset(
        {
            "agent_run:record",
            "note:create",
            "client:update",
            "email:draft",
            "email:send",
            # Волна 9 (план `06-11`). `task:close` рядом НЕТ и быть не должно:
            # агент задачи СТАВИТ, а «сделано» говорит тот, кто делал.
            "task:create",
            # `digest:send` приехало планом `06-14` (ревизия `0025`): дайджест
            # отправляет ПРОЦЕСС между ходами, а не человек кнопкой. Первое и
            # пока единственное право набора, которого НЕТ ни у одной роли людей.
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
