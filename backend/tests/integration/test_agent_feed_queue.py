"""AUDIT-08/09: очередь действий агента по ВСЕМ клиентам, и разбор, который держится.

Предмет этой полосы — **новая поверхность чтения**, а не переделка ленты клиента.
Разница названа числами, а не словами: лента клиента отвечает на «что было с ЭТОЙ
карточкой», очередь — на «что агент сделал по ВСЕМ карточкам, которые я вижу, и
что из этого ещё не разобрано». Предметы разные, значит и проекции разные;
``history_feed`` фаза 6 не трогает ни строкой.

**Единица ленты — ДЕЙСТВИЕ агента, и это локед-решение координатора.** Довод
проверяем: откат адресует ДЕЙСТВИЕ, значит строка обязана нести ровно то, что
откатится, — иначе кнопка «Откатить» и строка под ней говорят о разном. Узел
``test_a_row_of_the_feed_carries_exactly_what_would_be_reverted`` проходит этот
путь целиком: для каждой строки с непустым ``action_id`` сухой прогон обязан
ответить непустым ``will_revert``.

**Отступление объявлено ЗАМКНУТЫМ СПИСКОМ ИМЁН, а не предикатом.** Сверх действий
агента лента показывает действия человека НАД его работой — откат, пометку
разбора и смену политики. Предикат «все действия человека» втянул бы в очередь
обычную правку карточки руками и превратил бы её в общий лог; список замкнут и
проверяется узлом с ОБЕИМИ половинами.

**Разбор адресует ХОД, а не действие** (P6-10) и живёт ОТДЕЛЬНОЙ таблицей
(ревизия ``0024``): расширять разрешённый набор append-only-триггера
``app.action_log`` ради состояния интерфейса — размывание рубежа, который сейчас
узкий и проверяемый. Что набор не вырос, утверждается запросом к телу функции, а
не чтением файла миграции.
"""

from __future__ import annotations

import ast
import json
import re
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.api import agent_feed as api_agent_feed
from corecrm.api.agent_feed import NEW_ACTIONS_POLL_SECONDS
from corecrm.app.bus import CommandBus, CommandRejected, SubjectNotFound
from corecrm.app.commands.agent_feed_triage import (
    RUN_UNKNOWN,
    TRIAGE_CAPABILITY,
    MarkRunTriaged,
)
from corecrm.app.commands.base import Reversibility
from corecrm.app.defaults import capabilities_of
from corecrm.app.queries import agent_feed, revert_scope
from corecrm.app.queries.agent_feed import (
    HUMAN_OVER_AGENT,
    AgentFeedPage,
    AgentFeedRow,
    AgentFeedRun,
    agent_feed_page,
)
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.access import HUMAN_ROLES, Role
from corecrm.domain.ids import ClientId
from corecrm.domain.records import RecordClass
from tests.integration import test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

#: Заголовок ``Origin`` пишущих ручек — тот же, что у всех полос: ``require_same_site``
#: общее правило, и второй литерал в этом файле разошёлся бы с первым молча.
ORIGIN = test_auth.ORIGIN

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право ЧЕЛОВЕКА пометить ход разобранным. Не ``agent_run:record`` — то право
#: АГЕНТА записать свой ход, и выдать его человеку значило бы смешать двух
#: акторов в одном имени.
TRIAGE = TRIAGE_CAPABILITY

#: Ровно три колонки ``app.action_log``, которые разрешено менять после вставки
#: (BEFORE-триггер ревизии ``0004``). Список объявлен здесь, потому что предмет
#: узла — что он НЕ ВЫРОС: ревизия ``0024`` кладёт состояние разбора отдельной
#: таблицей ровно затем, чтобы четвёртой изменяемой колонки не появилось.
APPEND_ONLY_MUTABLE = ("outcome", "finished_at", "undone_by")

#: Сколько имён видит модель в tool-блоке. ``agent.feed_triage`` в него не
#: попадает: команда объявлена только на поверхности ``api``. Число записано,
#: потому что рост блока — перестройка стабильного префикса, оплачиваемая
#: холодным prefill'ом хода (``CLAUDE.md`` § 1).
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
#: (запас ~26 команд), и имя встаёт ВНУТРЬ блока — между `task.create` и
#: `triage.attach`, сдвигая четыре `triage.*`. Предел слоя заказчика 13 → 12
#: (`layer.LAYER_TOOL_LIMIT`, узел `test_layer_tool_budget.py`). Правка руками,
#: решение в диффе.
TOOL_BLOCK_NAMES = 14

#: Вывод модели в строке ``agent.propose``. Живёт константой, потому что узел
#: заголовка сверяет его ДОСЛОВНО: «обоснование приехало» и «приехало то самое
#: обоснование» — разные утверждения.
INFERENCE = "Клиент просит сдвинуть приёмку; нужна ваша оценка сроков."


def triage_rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    """Строки разбора тенанта — ДОМЕННАЯ таблица, а не журнал о ней.

    Колонки перечислены поимённо: узел, читающий ``select *``, зеленел бы при
    переименовании колонки, ради которой таблица и заведена.
    """
    rows = conn.execute(
        "select run_id, triaged_at, triaged_by from app.agent_feed_triage"
        " where tenant_id = %s order by triaged_at, run_id",
        (tenant_id,),
    ).fetchall()
    return [
        dict(zip(("run_id", "triaged_at", "triaged_by"), tuple(row), strict=True)) for row in rows
    ]


def a_client_of(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    responsible: uuid.UUID,
    *,
    short_name: str,
) -> uuid.UUID:
    """Ещё одна карточка контура, с НАЗВАННЫМ ответственным.

    ``test_bus.seed_client`` ставит ответственным администратора и несёт
    фиксированный ИНН, поэтому второй вызов в том же тенанте падает уникальным
    индексом ``client_tenant_inn_uq``. Здесь ответственный — аргумент (весь смысл
    узлов про скоуп: карточка менеджера и карточка админа видны РАЗНЫМ людям), а
    ИНН пуст: реквизит к предмету этих узлов отношения не имеет, а ``NULL`` в
    уникальном индексе PostgreSQL не конфликтует сам с собой.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{short_name}»", short_name, responsible),
    )
    return client_id


async def mark_triaged(
    database: Database,
    domain: Contour,
    client_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    person: Any = None,
) -> Any:
    """Пометить ход разобранным ЧЕРЕЗ ШИНУ — журналом, лентой и откатом."""
    who = person if person is not None else domain.admin
    actor = human_actor_with_caps(who.user_id, domain.tenant_id, TRIAGE)
    return await CommandBus(database).execute(
        MarkRunTriaged(client_id=ClientId(client_id), run_id=run_id),
        actor,
        idempotency_key=f"triage-{uuid.uuid4()}",
    )


# ---------------------------------------------------------------------------
# Декларация: право ЧЕЛОВЕКА, субъект-клиент, обратимость
# ---------------------------------------------------------------------------


def test_the_declaration_of_the_triaged_mark_names_a_human_surface_and_a_client_subject() -> None:
    """Шесть утверждений декларации, и каждое куплено отдельно.

    ``surfaces = {"api"}`` — агент себя не разбирает: очередь существует затем,
    чтобы её разбирал ЧЕЛОВЕК, и второй актор в этой таблице сделал бы AUDIT-09
    самоотчётом модели.

    ``Subject("client", "client_id")`` — у хода ровно один субъект (бюджет 3
    фазы 5), и он клиент. Значит строка ленты КЛИЕНТА «Разобрано» появится сама,
    бесплатно и в нужном месте; вид субъекта ``agent_run`` потребовал бы правки
    механики отката фазы 1 ради формы, которая ничего не добавляет.

    ``REVERSIBLE`` — снятие пометки есть обратное к её простановке, и применяет
    его generic-механизм: обработчик делает один upsert, обратное к нему —
    ``DELETE`` или возврат прежнего образа.
    """
    meta = MarkRunTriaged.Meta
    assert meta.name == "agent.feed_triage"
    assert meta.surfaces == frozenset({"api"})
    assert meta.capability == TRIAGE
    assert meta.authorize is None
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id")
    assert meta.feed.record_class is RecordClass.OBSERVED, (
        "пометка — наблюдение о суждении ЧЕЛОВЕКА: класс различает наблюдённое и "
        "выведенное, а не человека и машину"
    )


def test_the_tool_block_did_not_grow_for_the_triaged_mark() -> None:
    """Цена в стабильном префиксе — НОЛЬ, и это проверяется числом."""
    names = [name for name, _ in model_facing_commands()]
    assert len(names) == TOOL_BLOCK_NAMES, f"состав tool-блока: {names}"
    assert "agent.feed_triage" not in names, "разбор очереди показан модели"


def test_a_triaged_mark_without_a_run_does_not_assemble() -> None:
    """Пометка адресует ХОД (P6-10), и без него команда не собирается вовсе."""
    with pytest.raises(ValidationError):
        MarkRunTriaged(client_id=ClientId(uuid.uuid4()))  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Права ОБЕИМИ половинами. Первая — объявление; вторая — в test_migrations.py
# ---------------------------------------------------------------------------


def test_every_human_role_carries_the_triaged_right_in_the_code() -> None:
    """Половина ПЕРВАЯ: ``DEFAULT_ROLES`` — источник прав НОВОГО тенанта.

    Отсюда права берут онбординг, сид (``seed/generator.py``) и актор ПРОЦЕССА
    агента (``cli.py``, ``loop.py``), который строит набор В КОДЕ и в базу за ним
    не ходит. Без этой половины кнопка «Разобрано» на свежем контуре отвечает
    403 — то есть очередь AUDIT-09 не разбирается вовсе, при зелёных
    интеграционных узлах: они строят актора руками.
    """
    for role in sorted(HUMAN_ROLES):
        assert TRIAGE in capabilities_of(role), (
            f"роль {role.value} не умеет помечать ход разобранным"
        )


def test_the_agent_does_not_carry_the_triaged_right() -> None:
    """Агент себя не разбирает, и множество сравнивается ТОЧНОЕ.

    Декоративное право хуже отсутствующего: выданное «за компанию», оно
    выглядело бы рубежом, ничего не ограничивая, — а здесь оно было бы ещё и
    вредным, потому что очередь перестала бы быть очередью ЧЕЛОВЕКА.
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


def test_a_fresh_contour_carries_the_triaged_right_in_the_database(
    contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Половина ПЕРВАЯ, доехавшая до БАЗЫ: свежий контур несёт право в СТРОКАХ.

    Узел читает ``app.role_capability``, а не ``DEFAULT_ROLES``, и это условие
    его существования: проба «только код без миграции» на узле, который читает
    объявление, зелена по построению (четвёртый случай каталога холостых проб,
    план ``06-06``).

    Свежий контур миграцией НЕ покрыт и покрыт быть не может: ревизия ``0024``
    отрабатывает ДО того, как контур появится, и её ``insert … select`` проходит
    по пустому множеству. Значит красным этот узел делает снятие правки
    ``defaults.py``. Вторая половина (снятие миграции данных) краснит узел в
    ``test_migrations.py``.
    """
    for code, expected in (("agent", False), ("manager", True), ("head", True), ("admin", True)):
        rows = {
            str(row[0])
            for row in owner.execute(
                "select rc.capability from app.role_capability as rc"
                "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
                " where rc.tenant_id = %s and r.code = %s",
                (contour.tenant_id, code),
            )
        }
        assert (TRIAGE in rows) is expected, (
            f"в свежем контуре у роли {code} право {TRIAGE} "
            f"{'отсутствует' if expected else 'появилось'}"
        )


# ---------------------------------------------------------------------------
# Отметка разбора: строка, а не состояние компонента
# ---------------------------------------------------------------------------


async def test_a_triaged_run_survives_a_reload_because_the_mark_is_a_row(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Проверяется ДОМЕННАЯ таблица, а не исход шины.

    «Команда прошла» и «пометка существует» — разные утверждения, и первое
    зелено у обработчика, который не написал ничего. Перезагрузка страницы
    моделируется честно: строка читается ДРУГИМ соединением, владельцем.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user)

    outcome = await mark_triaged(database, domain, client_id, run_id)
    assert outcome.outcome == "ok", f"пометка не прошла шину: {outcome}"

    rows = triage_rows(owner, domain.tenant_id)
    assert len(rows) == 1, f"строк разбора в таблице: {len(rows)}"
    assert rows[0]["run_id"] == run_id
    assert rows[0]["triaged_by"] == domain.admin.user_id
    assert rows[0]["triaged_at"] is not None


async def test_marking_the_same_run_triaged_twice_leaves_one_row_and_does_not_fail(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Повтор — не ошибка и не вторая строка.

    Ключ ``(tenant_id, run_id)`` делает вторую пометку ОБНОВЛЕНИЕМ, а не
    вставкой. Проверяется это ДВУМЯ разными людьми, и карточка потому заведена
    на МЕНЕДЖЕРА: он видит только своё поддерево, а администратор стоит над ним и
    видит обоих. Двое нужны, чтобы утверждение «автор переписан» вообще было
    наблюдаемо: один и тот же человек оставил бы ту же строку и при вставке, и
    при обновлении.

    Ключ идемпотентности у обоих проходов свой: одинаковый вернул бы прошлый
    исход шиной и ничего не сказал бы про ограничение таблицы.
    """
    client_id = a_client_of(owner, domain, domain.manager.user_id, short_name="Ветропарк")
    run_id = a_run(owner, domain, client_id, agent_user)

    await mark_triaged(database, domain, client_id, run_id)
    second = await mark_triaged(database, domain, client_id, run_id, person=domain.manager)

    assert second.outcome == "ok", f"повторная пометка упала: {second}"
    rows = triage_rows(owner, domain.tenant_id)
    assert len(rows) == 1, f"повтор создал вторую строку разбора: {rows}"
    assert rows[0]["triaged_by"] == domain.manager.user_id, (
        "повторная пометка не обновила автора: последнее решение о ходе принял он"
    )


async def test_marking_a_run_of_another_client_as_triaged_is_refused(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Пара «ход + карточка» проверяется ВМЕСТЕ, а не по отдельности.

    Ход по чужой карточке, названный со своим ``client_id``, иначе дал бы
    пометку о ходе, к этой карточке отношения не имеющем, — и строку ленты
    «Разобрано» в чужой истории. Форма и довод — ``agent.feedback`` дословно.
    """
    mine = seed_client(owner, domain)
    theirs = a_client_of(owner, domain, domain.admin.user_id, short_name="Ветропарк")
    run_id = a_run(owner, domain, theirs, agent_user)

    with pytest.raises(CommandRejected) as refused:
        await mark_triaged(database, domain, mine, run_id)

    assert str(refused.value) == RUN_UNKNOWN, str(refused.value)
    assert triage_rows(owner, domain.tenant_id) == []


async def test_marking_a_run_of_a_missing_client_as_triaged_answers_like_a_missing_subject(
    database: Database, domain: Contour
) -> None:
    """Несуществующая карточка отвечает тем же, чем отвечает чтение карточки."""
    with pytest.raises(SubjectNotFound):
        await mark_triaged(database, domain, uuid.uuid4(), uuid.uuid4())


# ---------------------------------------------------------------------------
# Рубеж, который ревизия 0024 НЕ трогает
# ---------------------------------------------------------------------------


def test_the_append_only_set_of_the_journal_did_not_grow_for_the_triaged_state(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Разрешённый набор изменяемых колонок ``app.action_log`` остался тем же.

    Предмет узла — ЦЕНА решения «отдельная таблица». Колонка
    ``action_log.triaged_at`` потребовала бы расширить набор ради состояния
    интерфейса, а рубеж «журнал append-only» тем и силён, что узок: каждая новая
    изменяемая колонка делает доказательство слабее.

    Читается ТЕЛО ДЕЙСТВУЮЩЕЙ функции из каталога, а не текст файла миграции:
    гейт, ищущий подстроку в файле, остался бы зелёным на ревизии, заменившей
    функцию.
    """
    row = owner.execute(
        "select pg_get_functiondef('app.action_log_is_append_only()'::regprocedure)"
    ).fetchone()
    assert row is not None, "функции append-only-рубежа нет — рубеж исчез вместе с ней"
    body = str(row[0])
    for column in APPEND_ONLY_MUTABLE:
        assert column in body, f"колонка {column} исчезла из разрешённого набора: {body}"
    assert "triaged" not in body, (
        "состояние разбора протекло в append-only-триггер журнала: рубеж расширен "
        "ради состояния интерфейса"
    )


# ---------------------------------------------------------------------------
# Инструменты проекции: журнал строится РУКАМИ, потому что предмет — запрос
# ---------------------------------------------------------------------------


def a_run(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    actor_id: uuid.UUID,
    *,
    blocker: str | None = None,
    trigger_action_id: int | None = None,
) -> uuid.UUID:
    """Ход агента с ПРИЧИНОЙ ОСТАНОВКИ. Форма — ``test_revert_scope.seed_run``.

    Своя копия нужна ровно ради ``blocker``: полоса «ждут решения» отличает
    ``pending`` от ``rejected`` именно им (``gated`` против ``policy_denied``), и
    без него узел про полосу был бы недостижим. Чужую фикстуру ради этого не
    расширяем: у неё десяток читателей в трёх файлах, а лишний аргумент по
    умолчанию читался бы как «иногда причина есть», хотя предмет тех узлов —
    цепочка, а не причина.
    """
    run_id = uuid.uuid4()
    conn.execute(
        "insert into app.agent_run"
        " (id, tenant_id, trigger_event_id, client_id, actor_id, outcome, blocker,"
        "  trigger_action_id)"
        " values (%s, %s, %s, %s, %s, 'proposed', %s, %s)",
        (
            run_id,
            contour.tenant_id,
            uuid.uuid4(),
            client_id,
            actor_id,
            blocker,
            trigger_action_id,
        ),
    )
    return run_id


def an_action(
    writer: psycopg.Connection[TupleRow],
    contour: Contour,
    actor_id: uuid.UUID,
    subject_id: uuid.UUID,
    *,
    command: str = "client.update_fields",
    actor_kind: str = "human",
    run_id: uuid.UUID | None = None,
    outcome: str = "ok",
    subject_kind: str = "client",
) -> int:
    """Строка журнала так, как её пишет шина: через ``app.begin_action``.

    Форма и пять слотов контекста — ``test_revert_scope.act`` дословно; своя
    копия существует ради ДВУХ аргументов, которых у неё нет и не должно быть:
    ``outcome='failed'`` (отказ политики оставляет ровно такую строку, и полоса
    ожидания без неё недостижима) и ``subject_kind='agent_policy'`` (смена
    политики — единственный член объявленного отступления без карточки).

    Соединение обязано быть НЕ autocommit: ``set_config(..., true)`` живёт до
    конца транзакции, а в autocommit транзакция кончается на том же запросе.
    """
    writer.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.run_id', %s, true)",
        (
            str(contour.tenant_id),
            actor_kind,
            str(actor_id),
            "" if run_id is None else str(run_id),
        ),
    )
    row = writer.execute(
        "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)",
        (command, "{}", subject_kind, str(subject_id), "reversible", None),
    ).fetchone()
    assert row is not None
    action_id = int(row[0])
    writer.execute(
        "update app.action_log set outcome = %s, finished_at = now() where id = %s",
        (outcome, action_id),
    )
    return action_id


def a_proposal(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    run_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> None:
    """Строка ``agent.propose`` в ленте — ВТОРОЙ источник заголовка хода.

    Кладётся владельцем, а не петлёй: предмет узла — проекция, а не ход, и
    поднимать ради него модель значило бы мерить чужое. Форма payload — ровно
    та, которую пишет ``app/commands/agent_propose.py``; связь с ходом идёт
    через ``payload->>'run_id'``, а НЕ через ``group_id`` (колонка занята
    JWZ-тредом письма, CHAN-04).
    """
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, actor_kind, actor_id,"
        "  record_class, title, body, tool, payload)"
        " values (%s, %s, %s, now(), 'agent_run', 'agent', %s, 'derived', %s, %s,"
        "         'agent.propose', %s::jsonb)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            client_id,
            actor_id,
            "escalated · Сроки приёмки",
            INFERENCE,
            json.dumps(
                {
                    "run_id": str(run_id),
                    "outcome": "escalated",
                    "trigger_subject": "Сроки приёмки",
                    "facts": [{"span_id": str(uuid.uuid4()), "claim": "Приёмка сдвигается"}],
                    "inference": INFERENCE,
                    "action": {"command": "client.add_note", "args": []},
                    "blocker": "gated",
                    "escalation_kind": "review",
                },
                ensure_ascii=False,
            ),
        ),
    )


async def queue(database: Database, domain: Contour, person: Any, **options: Any) -> AgentFeedPage:
    """Страница очереди под ролью приложения и под RLS названного человека.

    Права здесь не выдаются намеренно: скоуп чтения даёт RLS, а не capability
    (тот же довод, что у ленты клиента). Актор с ПУСТЫМ набором прав — условие
    узла, а не упрощение: он доказывает, что очередь скоуплена ВИДИМОСТЬЮ.
    """
    actor = human_actor_with_caps(person.user_id, domain.tenant_id)
    async with database.unit_of_work(actor) as uow:
        return await agent_feed_page(uow, **options)


def commands_of(page: AgentFeedPage) -> list[str]:
    """Имена команд строк страницы, в порядке страницы."""
    return [row.command for row in page.items]


# ---------------------------------------------------------------------------
# Несущее множество и объявленное отступление
# ---------------------------------------------------------------------------


async def test_the_queue_carries_the_actions_of_the_agent_across_every_visible_card(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Несущее множество — действия АГЕНТА, и по ВСЕМ карточкам сразу.

    Две карточки намеренно: очередь по одной карточке неотличима от ленты
    клиента, и узел был бы зелен на проекции, скоупленной одним клиентом.
    """
    first = seed_client(owner, domain)
    second = a_client_of(owner, domain, domain.admin.user_id, short_name="Ветропарк")
    run_one = a_run(owner, domain, first, agent_user)
    run_two = a_run(owner, domain, second, agent_user)

    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, first, actor_kind="agent", run_id=run_one)
        an_action(writer, domain, agent_user, first, actor_kind="agent", run_id=run_one)
        an_action(writer, domain, agent_user, second, actor_kind="agent", run_id=run_two)

    page = await queue(database, domain, domain.admin)

    assert len(page.items) == 3, f"строк очереди: {commands_of(page)}"
    assert {row.run_id for row in page.items} == {run_one, run_two}
    assert {None if row.client is None else row.client.name for row in page.items} == {
        "Северный Стандарт",
        "Ветропарк",
    }
    assert all(row.actor_kind == "agent" for row in page.items)
    assert all(row.state == "done" for row in page.items), [row.state for row in page.items]
    assert {run.run_id for run in page.runs} == {run_one, run_two}


async def test_an_ordinary_action_of_a_human_does_not_reach_the_queue(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """ПЕРВАЯ половина отступления: правка карточки руками — не очередь.

    Без этой половины «отступление» перестало бы им быть: очередь разбора работы
    агента превратилась бы в общий лог, у которого нет предмета.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user)

    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=run_id)
        an_action(writer, domain, domain.admin.user_id, client_id)

    page = await queue(database, domain, domain.admin)

    assert len(page.items) == 1, f"в очередь попало лишнее: {commands_of(page)}"
    assert page.items[0].actor_kind == "agent", (
        "в очередь попало действие человека, которого нет в объявленном списке"
    )


async def test_the_declared_departure_is_a_closed_list_of_names(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """ВТОРАЯ половина: откат, пометка разбора и смена политики — попадают.

    Проверяется КАЖДОЕ имя списка, а не «хотя бы одно»: узел на одном примере
    зелен и у проекции, которая знает про откат и забыла про политику, — а
    именно политику SC3 требует показывать немедленно.

    Смена политики приходит строкой БЕЗ карточки: её субъект — ревизия политики
    тенанта. Это ровно тот случай, который UI-контракт называет «действие без
    клиента сегмента не имеет», и он обязан быть достижим, иначе ветка
    интерфейса мертва.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user)

    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=run_id)
        for name in ("action.revert", "action.revert_run", "action.revert_chain"):
            an_action(writer, domain, domain.admin.user_id, client_id, command=name)
        an_action(writer, domain, domain.admin.user_id, client_id, command="agent.feed_triage")
        an_action(
            writer,
            domain,
            domain.admin.user_id,
            uuid.uuid4(),
            command="agent.policy_set",
            subject_kind="agent_policy",
        )

    page = await queue(database, domain, domain.admin)
    seen = set(commands_of(page))

    assert set(HUMAN_OVER_AGENT) <= seen, (
        f"объявленное отступление доехало не целиком: не хватает "
        f"{sorted(set(HUMAN_OVER_AGENT) - seen)}"
    )
    policy_rows = [row for row in page.items if row.command == "agent.policy_set"]
    assert len(policy_rows) == 1, policy_rows
    assert policy_rows[0].client is None, (
        "смена политики приехала с карточкой: её субъект — ревизия политики тенанта"
    )
    assert policy_rows[0].run_id is None, "у действия человека появился заголовок хода"


# ---------------------------------------------------------------------------
# Скоуп: политика, а не фильтр в коде
# ---------------------------------------------------------------------------


async def test_an_action_over_an_invisible_card_does_not_reach_the_queue(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """T-06-13-01: скоуп даёт ПОЛИТИКА, и утверждаются ОБЕ стороны.

    Два человека с разной видимостью и одна очередь: администратор видит обе
    карточки (он корень дерева контура), менеджер — только свою. Узел на одном
    человеке зелен и у проекции без скоупа вовсе.

    **Проба срывом:** замена ``join public.client`` на ``left join`` в
    ``_CLIENT_BRANCH`` немедленно показывает менеджеру действие по чужой
    карточке, и краснеет именно этот узел.
    """
    theirs = seed_client(owner, domain)
    mine = a_client_of(owner, domain, domain.manager.user_id, short_name="Ветропарк")
    their_run = a_run(owner, domain, theirs, agent_user)
    my_run = a_run(owner, domain, mine, agent_user)

    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, theirs, actor_kind="agent", run_id=their_run)
        an_action(writer, domain, agent_user, mine, actor_kind="agent", run_id=my_run)

    boss = await queue(database, domain, domain.admin)
    hand = await queue(database, domain, domain.manager)

    assert {row.run_id for row in boss.items} == {their_run, my_run}, (
        "администратор не видит обе карточки — сломана фикстура контура, а не скоуп"
    )
    assert {row.run_id for row in hand.items} == {my_run}, (
        f"менеджеру видно действие по чужой карточке: {commands_of(hand)}. Скоуп даёт "
        f"join public.client под RLS, а не фильтр в коде"
    )
    assert {run.run_id for run in hand.runs} == {my_run}, (
        "заголовок чужого хода приехал вместе со страницей — второй канал утечки"
    )


# ---------------------------------------------------------------------------
# Причинность: число приезжает со строкой и согласно с сухим прогоном
# ---------------------------------------------------------------------------


def test_the_shape_of_the_causal_link_is_owned_by_the_chain_selector() -> None:
    """Форма связи «действие → порождённые» объявлена в ОДНОМ месте.

    Владелец — ``queries/revert_scope`` (план ``06-03``); здесь она повторена
    текстом, и это сказано вслух в докстроке ``_CAUSED_COUNT``. Узел читает ОБА
    исходника: два разных объезда одного графа разошлись бы на первой правке и
    разошлись бы молча — оба остались бы синтаксически верными SQL.
    """
    owner_source = Path(str(revert_scope.__file__)).read_text("utf-8")
    ours = Path(str(agent_feed.__file__)).read_text("utf-8")

    assert "trigger_action_id" in owner_source, (
        "владелец формы связи перестал называть trigger_action_id — форма переехала"
    )
    assert "trigger_action_id = a.id" in ours, (
        "проекция очереди объезжает граф причинности НЕ по паре "
        "(action_log.run_id, agent_run.trigger_action_id) — то есть вторым способом"
    )
    assert "revert_scope" in ours, (
        "проекция очереди не называет владельца формы связи: повтор без указания "
        "владельца и есть тот способ, которым два объезда расходятся"
    )


async def test_the_caused_count_arrives_with_the_row_and_agrees_with_the_dry_run(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """``caused_count`` приезжает СО СТРОКОЙ и говорит то же, что диалог.

    Число открывает диалог отката (P6-07), значит «число > 0» обязано совпадать
    с «сухой прогон покажет цепочку». Проверяются обе половины: у корня цепочки
    число ненулевое и прогон отдаёт больше одной строки, у порождённого — ноль.
    """
    client_id = seed_client(owner, domain)
    with psycopg.connect(migrated_db) as writer:
        root = an_action(writer, domain, agent_user, client_id, actor_kind="agent")
    caused_run = a_run(owner, domain, client_id, agent_user, trigger_action_id=root)
    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=caused_run)

    page = await queue(database, domain, domain.admin)
    by_action = {row.action_id: row for row in page.items}

    assert by_action[root].caused_count == 1, (
        f"корень цепочки приехал с caused_count={by_action[root].caused_count}: кнопка "
        f"«Откатить» не откроет диалог там, где цепочка есть"
    )
    assert all(
        row.caused_count == 0 for action_id, row in by_action.items() if action_id != root
    ), "порождённое действие объявило себя причиной"

    await login(client, domain.admin)
    body = (
        await client.post(f"/api/actions/{root}/revert/preview", headers={"Origin": ORIGIN})
    ).json()
    assert len(body["will_revert"]) == 2, f"сухой прогон не согласен со строкой: {body}"


async def test_a_row_of_the_feed_carries_exactly_what_would_be_reverted(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Кнопка «Откатить» и строка под ней говорят об ОДНОМ.

    Локед-решение координатора («единица ленты — ДЕЙСТВИЕ, потому что откат
    адресует действие») проверяется буквально: для КАЖДОЙ строки с непустым
    ``action_id`` сухой прогон обязан ответить непустым ``will_revert``. Строка,
    под которой нечего откатывать, обещала бы кнопку, которая ничего не сделает.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user)
    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=run_id)
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=run_id)

    page = await queue(database, domain, domain.admin)
    assert page.items, "очередь пуста — узел зелен вакуумно"

    await login(client, domain.admin)
    for row in page.items:
        assert row.action_id is not None
        body = (
            await client.post(
                f"/api/actions/{row.action_id}/revert/preview", headers={"Origin": ORIGIN}
            )
        ).json()
        assert body["will_revert"], (
            f"строка {row.command} ({row.action_id}) обещает откат, которому нечего "
            f"откатывать: {body}"
        )


# ---------------------------------------------------------------------------
# Порядок и переключатель
# ---------------------------------------------------------------------------


async def test_a_gated_action_stands_first_and_oldest_on_top(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Полоса «ждут решения» первая, и внутри неё СТАРЫЕ СВЕРХУ (P6-11).

    Ждущий дольше всех важнее — единственное место продукта, где порядок
    обратный обычному, и потому оно проверяется списком, а не множеством.
    """
    client_id = seed_client(owner, domain)
    early = a_run(owner, domain, client_id, agent_user, blocker="gated")
    late = a_run(owner, domain, client_id, agent_user, blocker="gated")
    plain = a_run(owner, domain, client_id, agent_user)

    with psycopg.connect(migrated_db) as writer:
        first_gate = an_action(
            writer,
            domain,
            agent_user,
            client_id,
            actor_kind="agent",
            run_id=early,
            outcome="failed",
        )
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=plain)
        second_gate = an_action(
            writer,
            domain,
            agent_user,
            client_id,
            actor_kind="agent",
            run_id=late,
            outcome="failed",
        )

    page = await queue(database, domain, domain.admin)
    states = [row.state for row in page.items]

    assert states[:2] == ["pending", "pending"], f"полоса «ждут решения» не первая: {states}"
    assert [row.action_id for row in page.items[:2]] == [first_gate, second_gate], (
        "внутри полосы ожидания порядок не «старые сверху»: ждущий дольше всех важнее"
    )
    assert states[2] == "done"


async def test_a_triaged_run_leaves_the_queue_but_comes_back_on_request(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Очередь ПУСТЕЕТ: разобранный ход по умолчанию не показывается.

    Очередь, которая никогда не пустеет, очередью не является (AUDIT-09). Обе
    половины в одном узле: по умолчанию хода нет, с параметром — есть и он помечен
    разобранным.

    Строка самого разбора при этом остаётся, и это ОБЪЯВЛЕННОЕ решение проекции:
    действие человека уже является решением, и требовать разобрать разбор значило
    бы завести бесконечную регрессию (докстрока ``queries/agent_feed``).
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user)
    with psycopg.connect(migrated_db) as writer:
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=run_id)

    assert len((await queue(database, domain, domain.admin)).items) == 1
    await mark_triaged(database, domain, client_id, run_id)

    hidden = await queue(database, domain, domain.admin)
    assert commands_of(hidden) == ["agent.feed_triage"], (
        f"разобранный ход остался в очереди: {commands_of(hidden)}"
    )

    shown = await queue(database, domain, domain.admin, with_triaged=True)
    assert run_id in {row.run_id for row in shown.items}
    assert [run.triage_state for run in shown.runs] == ["triaged"]


async def test_a_gated_run_does_not_obey_the_triage_switch(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Гейт не «разбирается», он блокирует (P6-11).

    Пометка разбора не должна уметь спрятать действие, которое ЖДЁТ решения:
    иначе одно нажатие делает блокировку невидимой, а ход остаётся стоять.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user, blocker="gated")
    with psycopg.connect(migrated_db) as writer:
        an_action(
            writer,
            domain,
            agent_user,
            client_id,
            actor_kind="agent",
            run_id=run_id,
            outcome="failed",
        )

    await mark_triaged(database, domain, client_id, run_id)
    page = await queue(database, domain, domain.admin)

    assert any(row.state == "pending" for row in page.items), (
        f"ждущее решения действие спрятано пометкой разбора: {commands_of(page)}"
    )


# ---------------------------------------------------------------------------
# Заголовок хода: два источника, и оба названы
# ---------------------------------------------------------------------------


async def test_the_header_of_a_run_names_its_two_sources(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Заголовок собран из ``app.agent_run`` И из строки ``agent.propose``.

    Обе половины в одном узле, потому что порознь каждая зелена у проекции,
    которая знает один источник и молчит про второй: версии без обоснования —
    это поповер «Модель и промпт» без причины остановки, а обоснование без
    версий — строка, по которой нечем ответить AUDIT-03.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user, blocker="gated")
    owner.execute(
        "update app.agent_run set outcome = 'escalated', model_file = %s,"
        " prompt_sha256 = %s, engine_version = %s, finished_at = started_at + interval '2 s'"
        " where id = %s",
        ("GigaChat3.1-10B.gguf", "a" * 64, "0.2.1", run_id),
    )
    a_proposal(owner, domain, client_id, run_id, agent_user)
    with psycopg.connect(migrated_db) as writer:
        an_action(
            writer,
            domain,
            agent_user,
            client_id,
            actor_kind="agent",
            run_id=run_id,
            outcome="failed",
        )

    page = await queue(database, domain, domain.admin)
    assert len(page.runs) == 1, page.runs
    header = page.runs[0]

    assert header.outcome == "escalated"
    assert header.model_file == "GigaChat3.1-10B.gguf"
    assert header.engine_version == "0.2.1"
    assert header.duration_ms == 2000
    assert header.blocker == "gated"
    assert header.escalation_kind == "review", (
        "форма эскалации приехала не из строки agent.propose — а её дом там"
    )
    assert header.inference == INFERENCE
    assert [fact.claim for fact in header.facts] == ["Приёмка сдвигается"]
    assert header.triage_state == "pending"
    assert header.actions_count == 1
    assert header.client is not None and header.client.name == "Северный Стандарт"


def test_the_queue_names_no_forbidden_counter() -> None:
    """Ни ``total``, ни ``count``, ни ``results_count`` — D-18 через агрегат.

    Проверяется СХЕМА, а не тело ответа: пустая очередь не содержит ни одного
    имени, и узел на теле был бы зелен всегда.
    """
    forbidden = {"total", "count", "total_count", "results_count"}
    for model in (AgentFeedPage, AgentFeedRow, AgentFeedRun):
        named = set(model.model_fields) & forbidden
        assert named == set(), f"{model.__name__} несёт запрещённое имя: {sorted(named)}"


# ---------------------------------------------------------------------------
# Поверхность: страница очереди и ДВА числа одной ручкой
# ---------------------------------------------------------------------------


async def a_queue_of_three(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> tuple[uuid.UUID, uuid.UUID, int]:
    """Контур с одним ждущим решения ходом и одним обычным.

    Возвращает ``(client_id, обычный ход, номер первого действия)``. Обстановка
    общая у трёх узлов поверхности, потому что предмет у них один — ЧИСЛА, — и
    три разные обстановки давали бы три несравнимых показания.
    """
    client_id = seed_client(owner, domain)
    gated = a_run(owner, domain, client_id, agent_user, blocker="gated")
    plain = a_run(owner, domain, client_id, agent_user)
    with psycopg.connect(migrated_db) as writer:
        first = an_action(
            writer,
            domain,
            agent_user,
            client_id,
            actor_kind="agent",
            run_id=gated,
            outcome="failed",
        )
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=plain)
        an_action(writer, domain, agent_user, client_id, actor_kind="agent", run_id=plain)
    return client_id, plain, first


async def test_the_api_gives_the_queue_page_and_a_cursor(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """``GET /api/agent/feed`` отдаёт страницу очереди и ключ продолжения.

    Ключ ``next_cursor`` присутствует ВСЕГДА — nullable значение, а не
    необязательное поле: ``body.get("next_cursor")`` у клиента склеил бы
    «страница кончилась» и «мы не знаем» в один ответ.
    """
    await a_queue_of_three(domain, owner, agent_user, migrated_db)
    await login(client, domain.admin)

    answer = await client.get("/api/agent/feed")
    assert answer.status_code == 200, answer.text
    body = answer.json()

    assert len(body["items"]) == 3, body["items"]
    assert body["items"][0]["state"] == "pending", "полоса «ждут решения» не первая"
    assert "next_cursor" in body and body["next_cursor"] is None
    assert len(body["runs"]) == 2, body["runs"]

    page = await client.get("/api/agent/feed", params={"limit": 2})
    assert page.status_code == 200, page.text
    assert len(page.json()["items"]) == 2
    assert page.json()["next_cursor"], "страница усечена, а продолжения нет"

    rest = await client.get(
        "/api/agent/feed", params={"cursor": page.json()["next_cursor"], "limit": 2}
    )
    assert [row["action_id"] for row in rest.json()["items"]] == [body["items"][2]["action_id"]], (
        "курсор привёл не туда: страницы очереди перекрылись или потеряли строку"
    )


async def test_the_api_shows_triaged_only_when_asked(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """``?triaged=1`` возвращает разобранное; без него очередь пустеет."""
    client_id, plain, _ = await a_queue_of_three(domain, owner, agent_user, migrated_db)
    await mark_triaged(database, domain, client_id, plain)
    await login(client, domain.admin)

    default = (await client.get("/api/agent/feed")).json()
    assert str(plain) not in {row["run_id"] for row in default["items"] if row["run_id"]}, (
        "разобранный ход остался в очереди по умолчанию"
    )

    asked = (await client.get("/api/agent/feed", params={"triaged": 1})).json()
    assert str(plain) in {row["run_id"] for row in asked["items"] if row["run_id"]}


async def test_the_api_refuses_a_broken_cursor(client: AsyncClient, domain: Contour) -> None:
    """Битый курсор — 400, а не тихий возврат к началу.

    Тихий возврат выглядел бы как бесконечная лента: клиент листал бы первую
    страницу вечно и не узнал бы об этом.
    """
    await login(client, domain.admin)
    answer = await client.get("/api/agent/feed", params={"cursor": "не-курсор"})
    assert answer.status_code == 400, answer.text


async def test_the_counter_handle_answers_both_numbers_with_one_request(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Два числа — ОДНА ручка и один запрос.

    Лента спрашивает её раз в десять секунд; две ручки означали бы вдвое больше
    обращений ради двух чисел, которые считаются из одного и того же множества.

    ``appeared`` без названного ``since`` равен нулю: «нового относительно
    ничего» не бывает, и выдумывать здесь «всё» значило бы показать человеку
    кнопку «Появилось 128 действий» на первой же загрузке.
    """
    _, _, first = await a_queue_of_three(domain, owner, agent_user, migrated_db)
    await login(client, domain.admin)

    cold = await client.get("/api/agent/feed/new")
    assert cold.status_code == 200, cold.text
    assert cold.json() == {"appeared": 0, "awaiting_decision": 1}

    warm = (await client.get("/api/agent/feed/new", params={"since": first})).json()
    assert warm["appeared"] == 2, (
        f"после действия {first} появилось два, ручка насчитала {warm['appeared']}"
    )
    assert warm["awaiting_decision"] == 1, (
        "счётчик ждущих поехал вслед за курсором: он про блокировку, а не про новизну"
    )


async def test_the_navigation_counter_counts_only_those_awaiting_a_decision(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """P6-24: бейдж навигации считает ЖДУЩИХ, а не всё неразобранное.

    Число в навигации обязано значить одно и то же всегда. Обстановка нарочно
    несимметричная: три неразобранных действия против одного ждущего, и бейдж
    обязан показать один. Узел на симметричной обстановке зелен у счётчика,
    который считает не то.
    """
    client_id, plain, _ = await a_queue_of_three(domain, owner, agent_user, migrated_db)
    await login(client, domain.admin)

    assert (await client.get("/api/agent/feed/new")).json()["awaiting_decision"] == 1

    await mark_triaged(database, domain, client_id, plain)
    after = (await client.get("/api/agent/feed/new")).json()
    assert after["awaiting_decision"] == 1, (
        "разбор обычного хода изменил число ждущих: гейт не «разбирается», он блокирует"
    )


async def test_both_counters_are_scoped_by_the_visibility_of_the_asker(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """P6-26: агрегат по невидимым записям — оракул существования.

    Два человека, одна обстановка, разные числа. Узел на одном человеке зелен у
    счётчика, который считает весь тенант, — а именно так счётчик и пишется, если
    его не проверить вторым спрашивающим.
    """
    theirs = seed_client(owner, domain)
    mine = a_client_of(owner, domain, domain.manager.user_id, short_name="Ветропарк")
    their_gate = a_run(owner, domain, theirs, agent_user, blocker="gated")
    my_gate = a_run(owner, domain, mine, agent_user, blocker="gated")
    with psycopg.connect(migrated_db) as writer:
        an_action(
            writer,
            domain,
            agent_user,
            theirs,
            actor_kind="agent",
            run_id=their_gate,
            outcome="failed",
        )
        an_action(
            writer,
            domain,
            agent_user,
            mine,
            actor_kind="agent",
            run_id=my_gate,
            outcome="failed",
        )

    await login(client, domain.admin)
    boss = (await client.get("/api/agent/feed/new")).json()
    await login(client, domain.manager)
    hand = (await client.get("/api/agent/feed/new")).json()

    assert boss["awaiting_decision"] == 2, boss
    assert hand["awaiting_decision"] == 1, f"менеджер узнал объём невидимого через счётчик: {hand}"


def test_the_polling_interval_of_the_api_is_one_number_in_two_homes_that_agree() -> None:
    """Десять секунд — ОДНО число, и оба его дома обязаны совпадать.

    Довод унаследован у фазы 5 буквально: ход ≈76 с, и секунда дала бы шестьдесят
    запросов ради того же. Второй дом — ``AGENT_PENDING_POLL_MS`` фронтенда, и
    сверяется он ЧТЕНИЕМ исходника (импортировать TypeScript нельзя — приём
    ``05-10``). Литерал на экране, разошедшийся с серверным, читался бы как
    «лента тормозит», а не как расхождение констант.
    """
    assert NEW_ACTIONS_POLL_SECONDS == 10

    # Путь считается от ЭТОГО файла, а не от модуля продукта: ``tests`` и ``src``
    # лежат на одной глубине, и путь через модуль отличался бы на уровень —
    # ошибка, которая читается как «фронтенда нет», а не как «промахнулись».
    repo = Path(__file__).resolve().parents[3]
    text = (repo / "frontend" / "src" / "components" / "HistoryFeed.tsx").read_text("utf-8")
    match = re.search(r"AGENT_PENDING_POLL_MS\s*=\s*([\d_]+)", text)
    assert match is not None, "AGENT_PENDING_POLL_MS не найден — второй дом переименован"
    assert int(match.group(1).replace("_", "")) == NEW_ACTIONS_POLL_SECONDS * 1000, (
        f"интервал опроса разошёлся: сервер {NEW_ACTIONS_POLL_SECONDS} с, "
        f"фронтенд {match.group(1)} мс"
    )


def test_the_api_did_not_introduce_a_second_delivery_mechanism() -> None:
    """Push через NATS→SSE НЕ введён, и это решение, а не пропуск.

    Контракт требует лишь строки «Появилось {N}» и того, чтобы лента не
    переставлялась сама (UI-SPEC § Открытые вопросы, п. 3). Второй механизм
    доставки пришлось бы отдельно поставлять и отдельно чинить, а условие
    возврата к нему названо в докстроке модуля: если опрос раз в десять секунд
    станет заметен в профиле нагрузки.

    Проверка идёт по РАЗОБРАННОМУ коду, а не подстрокой по файлу: гейт, красный
    на собственном объяснении, живёт недолго — его сужают, потом выключают
    (в этой фазе так пало два сторожа).
    """
    tree = ast.parse(Path(str(api_agent_feed.__file__)).read_text("utf-8"))
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    leaked = sorted(name for name in imported if "sse" in name or "nats" in name)
    assert leaked == [], (
        f"в поверхность очереди приехал второй механизм доставки: {leaked}. "
        f"Решение «push не вводится» записано в докстроке модуля вместе с условием "
        f"возврата к нему"
    )
