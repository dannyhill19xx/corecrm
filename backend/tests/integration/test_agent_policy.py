"""AGENT-06, AGENT-16: политика тенанта как ДАННЫЕ, а не как файл и не как флаг.

Три предмета, приезжающие одним планом и проверяемые порознь:

1. **ревизия ``0017``** — таблица ``app.agent_policy``: append-only строки,
   изоляция тенанта, per-tenant уникальность номера;
2. **``app/policy.py``** — вердикт ``auto | gate | deny`` чистой функцией, без
   шины и без агента;
3. **``agent.policy_set``** — смена политики командой, то есть в аудите по
   построению.

**Почему узлы таблицы смотрят соединением ВЛАДЕЛЬЦА, то есть суперпользователя.**
Механизм, который держится на отозванных грантах, обходится одним ``psql -U
postgres``; триггер — нет. Рубежей здесь два (грант и триггер) ровно потому, что
грант правится ролью, а триггер — миграцией, и терять надо оба сразу. Тот же
приём и тот же довод, что у ``test_the_action_log_is_append_only_by_construction``
в ``tests/boundary/test_db_guards.py``.

**Почему соединение не ``autocommit``.** Каждый узел заводит свой тенант и свои
строки и откатывает их целиком: ``app.agent_policy`` ссылается на ``app.tenant``,
а DELETE на ней запрещён триггером — то есть узел, оставивший строку, уронил бы
уборку СОСЕДНЕГО контура, и отказ пришёл бы из чужого файла.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.api.clients import NOT_FOUND_DETAIL
from corecrm.app.agent.budget import MAX_ACTIONS_PER_HOUR
from corecrm.app.bus import (
    CommandBus,
    CommandRejected,
    ShadowRejected,
    registered_commands,
)
from corecrm.app.commands.agent_policy_set import POLICY_CHANGED_MEANWHILE, SetAgentPolicy
from corecrm.app.commands.client_add_note import AddClientNote
from corecrm.app.commands.email_send import SendEmail
from corecrm.app.defaults import capabilities_of
from corecrm.app.policy import (
    POLICY_MODES,
    RATE_EXHAUSTED,
    PolicyDenied,
    PolicyGated,
    PolicyRefusal,
    policy_verdict,
)
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.access import Role, capability
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME, canary_output_command
from tests.integration import test_auth, test_bus

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Прикладная роль. Имя то же, что в ревизиях и в ``tests/conftest.py``.
APP_ROLE = "corecrm_app"

#: Корень исходников продукта. Нужен гейту, который читает `src` разбором.
BACKEND_SRC = pathlib.Path(__file__).resolve().parents[2] / "src"

#: Имя базы двух отказов политики — из САМОГО класса, а не строкой: переименование
#: базы обязано красить гейт, а не проходить мимо него.
BASE_REFUSAL = PolicyRefusal.__name__


def _names_of(caught: ast.expr | None) -> set[str]:
    """Имена классов в ``except``: одно, кортеж или ничего (голый ``except``)."""
    if caught is None:
        return set()
    listed = caught.elts if isinstance(caught, ast.Tuple) else [caught]
    return {node.id for node in listed if isinstance(node, ast.Name)} | {
        node.attr for node in listed if isinstance(node, ast.Attribute)
    }


#: DSN прикладной роли берётся у ``test_auth``, а не заводится своим сессионным
#: фикстуром: ``set_role_password`` меняет пароль роли на весь кластер, и третий
#: установщик пароля обесценил бы DSN, который к тому моменту уже раздан.
app_role_url = test_auth.app_role_url

#: Поверхности HTTP берутся у тех же фикстур, что и во всей полосе записи:
#: ``client`` поднимает настоящее ASGI-приложение, ``domain`` убирает контур
#: после узла — вместе с ревизиями политики (``wipe_domain``).
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
login = test_auth.login
send = test_bus.send
Contour = test_auth.Contour
ORIGIN = test_auth.ORIGIN


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Владелец схем без ``autocommit``: всё, что узел записал, уносит откат."""
    with psycopg.connect(migrated_db) as conn:
        try:
            yield conn
        finally:
            conn.rollback()


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` прикладной ролью — тем же путём, каким ходит продукт.

    Вердикт политики обязан считаться на транзакции, закрытой RLS: узел, читающий
    политику владельцем, доказывал бы её вычислимость и ничего не говорил бы о
    том, ВИДНА ли она тому, кто спрашивает.
    """
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=1)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


@pytest.fixture
def policy_tenant(migrated_db: str) -> Iterator[uuid.UUID]:
    """Тенант без единой ревизии политики. Убирается вместе со своими ревизиями.

    Уборка гасит append-only-триггер: ``delete`` отказывает и владельцу — тот же
    приём и та же причина, что у ленты в ``wipe_domain``.
    """
    tenant_id = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"pol-{tenant_id.hex[:12]}", "Тенант вердикта"),
        )
    yield tenant_id
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("alter table app.agent_policy disable trigger aa_agent_policy_append_only")
        try:
            conn.execute("delete from app.agent_policy where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table app.agent_policy enable trigger aa_agent_policy_append_only")
        conn.execute("delete from app.tenant where id = %s", (tenant_id,))


def agent_of(tenant_id: uuid.UUID) -> Actor:
    """Актор-агент этого тенанта. Прав домена у него нет — вердикт их не спрашивает."""
    return Actor(
        kind="agent",
        id=UserId(uuid.uuid4()),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(),
    )


def seed_tenant(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Пустой тенант. Живёт до отката транзакции узла."""
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"pol-{tenant_id.hex[:12]}", "Тенант политики"),
    )
    return tenant_id


def add_revision(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    revision: int = 1,
    **columns: Any,
) -> uuid.UUID:
    """Ревизия политики, вставленная МИМО команды — предмет здесь таблица."""
    policy_id = uuid.uuid4()
    names = ["id", "tenant_id", "revision", *columns]
    values: list[Any] = [policy_id, tenant_id, revision, *columns.values()]
    placeholders = ", ".join(["%s"] * len(names))
    conn.execute(
        f"insert into app.agent_policy ({', '.join(names)}) values ({placeholders})",
        tuple(values),
    )
    return policy_id


# ---------------------------------------------------------------------------
# Ревизия 0017: строка политики неизменна, изолирована и нумеруется по тенанту
# ---------------------------------------------------------------------------


def test_a_revision_of_the_policy_cannot_be_edited_or_deleted(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``UPDATE`` и ``DELETE`` падают ПОРОЗНЬ, и оба ``restrict_violation``.

    Ревизия политики — ответ на вопрос «что действовало тогда». Правка задним
    числом делает этот ответ ложью, а удаление — стирает его вовсе, и обе
    операции обязаны отказывать своим отказом: узел, проверивший одну, оставил
    бы вторую открытой (у ``app.action_log`` запреты тоже разные ветки одной
    функции, и потерять можно любую).

    Каждая запрещённая попытка живёт в собственном вложенном savepoint:
    исключение обрывает транзакцию, а откат до внешней точки унёс бы саму
    строку — следующая проверка стала бы вакуумной («удалили ноль строк,
    триггер не сработал»).
    """
    tenant_id = seed_tenant(owner)
    policy_id = add_revision(owner, tenant_id, default_mode="gate")

    for statement, parameters in (
        ("update app.agent_policy set paused = false where id = %s", (policy_id,)),
        ("update app.agent_policy set default_mode = 'auto' where id = %s", (policy_id,)),
        ("update app.agent_policy set rules = '{}'::jsonb where id = %s", (policy_id,)),
        ("delete from app.agent_policy where id = %s", (policy_id,)),
    ):
        owner.execute("savepoint forbidden_write")
        with pytest.raises(psycopg.errors.RestrictViolation):
            owner.execute(statement, parameters)
        owner.execute("rollback to savepoint forbidden_write")

    survived = owner.execute(
        "select default_mode, paused from app.agent_policy where id = %s", (policy_id,)
    ).fetchone()
    assert survived is not None, "строка политики исчезла — запрет на DELETE не сработал"
    assert survived[0] == "gate", "режим переписан — запрет на UPDATE не сработал"
    assert survived[1] is True


def test_the_app_role_may_read_and_add_a_revision_and_nothing_else(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Второй рубеж — гранты, и он независим от первого.

    Грант правится ролью (одна строка ``revoke``), триггер — миграцией. Оба
    рубежа стоят на одном и том же утверждении «прошлую политику переписать
    нельзя», и держаться оно обязано не на одном из них.
    """
    row = owner.execute(
        """
        select has_table_privilege(%(role)s, 'app.agent_policy', 'select'),
               has_table_privilege(%(role)s, 'app.agent_policy', 'insert'),
               has_table_privilege(%(role)s, 'app.agent_policy', 'update'),
               has_table_privilege(%(role)s, 'app.agent_policy', 'delete')
        """,
        {"role": APP_ROLE},
    ).fetchone()
    assert row is not None
    select, insert, update, delete = row

    assert select is True, "без SELECT вердикт политики нечем посчитать"
    assert insert is True, "без INSERT смена политики невозможна командой"
    assert update is False, "приложение может переписать действовавшую политику"
    assert delete is False, "приложение может стереть действовавшую политику"


def test_the_revision_number_is_unique_inside_the_tenant_and_free_across_tenants(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``unique (tenant_id, revision)`` — per-tenant, и это не косметика.

    Глобальный unique был бы каналом утечки: занятый номер сообщал бы о
    существовании записи у чужого тенанта, а RLS ошибки целостности не
    подавляет (``STACK.md`` §6). Проверяются обе половины — иначе «уникально»
    и «уникально не там» неразличимы.
    """
    first, second = seed_tenant(owner), seed_tenant(owner)

    add_revision(owner, first, revision=1)
    add_revision(owner, second, revision=1)

    owner.execute("savepoint duplicate_revision")
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_revision(owner, first, revision=1)
    owner.execute("rollback to savepoint duplicate_revision")


def test_a_revision_inserted_without_a_mode_lands_on_deny_and_on_pause(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Умолчания колонок — ВТОРОЙ рубеж дефолта, а не первый.

    Первый — ОТСУТСТВИЕ строки: тенант без политики получает ``deny`` из того,
    что «последняя ревизия» вернула ничего. Значения по умолчанию защищают от
    другого случая — от строки, вставленной без режима: она обязана приехать
    самой узкой, а не самой широкой.
    """
    tenant_id = seed_tenant(owner)
    policy_id = add_revision(owner, tenant_id)

    row = owner.execute(
        "select default_mode, paused, rules from app.agent_policy where id = %s", (policy_id,)
    ).fetchone()
    assert row is not None
    assert row[0] == "deny", "ревизия без режима приехала не самой узкой"
    assert row[1] is True, "ревизия без явной паузы приехала с работающим агентом"
    assert row[2] == {}, "правила по умолчанию непусты — тенант получил что-то, чего не просил"


def test_the_seed_wipe_survives_a_tenant_that_changed_its_policy(migrated_db: str) -> None:
    """``corecrm seed`` остаётся повторяемым после первой смены политики.

    **Узел измеряет продукт, а не убеждение.** Таблица со ссылкой на
    ``app.tenant`` попадает в :data:`~corecrm.seed.loader.WIPE_ORDER`, иначе
    повторная загрузка упирается в внешний ключ, — это ловит свой узел в
    ``tests/seed``. Но ``app.agent_policy`` вдобавок append-only: ``delete`` на
    ней отказывает и ВЛАДЕЛЬЦУ, а гасятся триггеры только у таблиц из
    ``AUDIT_TRIGGER_TABLES``, где до плана ``06-04`` стоял ровно порядок ЗАПИСИ.
    Сид политику не пишет и никогда не будет — значит попасть в тот список она
    могла только осознанно, и утверждение «без этого уборка падала бы» обязано
    быть замером, а не абзацем в докстроке.

    Соединение здесь своё и autocommit: ``wipe_tenant`` открывает собственную
    транзакцию по DSN, и строка политики обязана быть уже видимой ей.
    """
    from corecrm.seed import loader

    tenant_id = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"pol-{tenant_id.hex[:12]}", "Тенант со сменённой политикой"),
        )
        add_revision(conn, tenant_id, revision=1, default_mode="gate")

    deleted = loader.wipe_tenant(migrated_db, tenant_id=tenant_id)
    assert deleted >= 2, f"уборка сняла подозрительно мало строк: {deleted}"

    with psycopg.connect(migrated_db, autocommit=True) as conn:
        left = conn.execute(
            "select (select count(*) from app.agent_policy where tenant_id = %(t)s),"
            "       (select count(*) from app.tenant where id = %(t)s)",
            {"t": tenant_id},
        ).fetchone()
    assert left is not None
    assert left == (0, 0), f"уборка оставила строки политики или сам тенант: {left}"


def test_a_mode_outside_the_closed_dictionary_is_refused_by_the_check(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Четвёртое значение режима не вставляется вовсе.

    Словарь закрыт в базе, а не только в питоне: строка с чужим режимом
    доехала бы до вердикта, и вердикт вернул бы её как есть — то есть «что-то,
    чего продукт не знает» стало бы политикой тенанта.
    """
    tenant_id = seed_tenant(owner)

    owner.execute("savepoint unknown_mode")
    with pytest.raises(psycopg.errors.CheckViolation):
        add_revision(owner, tenant_id, default_mode="ask_later")
    owner.execute("rollback to savepoint unknown_mode")


# ---------------------------------------------------------------------------
# app/policy.py: вердикт без шины и без агента
# ---------------------------------------------------------------------------


def put_revision(
    migrated_db: str, tenant_id: uuid.UUID, *, revision: int, **columns: Any
) -> uuid.UUID:
    """Ревизия политики, ЗАКОММИЧЕННАЯ мимо команды. Убирает её ``policy_tenant``."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        return add_revision(conn, tenant_id, revision=revision, **columns)


async def test_a_tenant_without_a_revision_gets_deny_on_everything(
    database: Database, policy_tenant: uuid.UUID
) -> None:
    """ПЕРВЫЙ рубеж дефолта: политики нет ⇒ ``deny``, и номера ревизии нет тоже.

    Проверяется узлом, а не умолчанием колонки: колонка защищает от строки,
    вставленной без режима, а этот случай другой — тенант, которому политику не
    настроили ВООБЩЕ. Молча получить пишущего агента он не должен, а `None` в
    номере ревизии — то, что отличит «запретила политика номер 4» от «политики
    нет» в бессрочном журнале.
    """
    async with database.unit_of_work(agent_of(policy_tenant)) as uow:
        verdict = await policy_verdict(uow, agent_of(policy_tenant), AddClientNote.Meta)

    assert verdict.mode == "deny"
    assert verdict.revision is None, (
        "вердикт назвал номер ревизии, которой нет — в журнале это станет ссылкой в пустоту"
    )


async def test_the_verdict_reads_the_last_revision_and_not_the_first(
    database: Database, policy_tenant: uuid.UUID, migrated_db: str
) -> None:
    """Действует ПОСЛЕДНЯЯ ревизия; прошлые остаются и не влияют.

    Узел стоит потому, что append-only-таблица без этого правила отвечала бы
    первой попавшейся строкой: «политика тенанта» и «какая-то из его политик» —
    разные утверждения, и второе зелено при любом порядке чтения.
    """
    put_revision(migrated_db, policy_tenant, revision=1, paused=False, default_mode="deny")
    put_revision(migrated_db, policy_tenant, revision=2, paused=False, default_mode="gate")

    async with database.unit_of_work(agent_of(policy_tenant)) as uow:
        verdict = await policy_verdict(uow, agent_of(policy_tenant), AddClientNote.Meta)

    assert (verdict.mode, verdict.revision) == ("gate", 2)


async def test_a_pause_overrides_the_rules_and_the_default(
    database: Database, policy_tenant: uuid.UUID, migrated_db: str
) -> None:
    """Пауза — ТО ЖЕ поле политики, и она сильнее всего остального.

    Ревизия объявляет самый широкий порог и поимённое разрешение — и при
    ``paused`` оба не действуют. Иначе «пауза» и «политика» были бы двумя
    выключателями, и человек не понимал бы, какой из них держит (``06-CONTEXT``).
    Номер ревизии при этом НАЗЫВАЕТСЯ: пауза — состояние политики, а не её
    отсутствие.
    """
    put_revision(
        migrated_db,
        policy_tenant,
        revision=1,
        paused=True,
        default_mode="auto",
        rules='{"client.add_note": "auto"}',
    )

    async with database.unit_of_work(agent_of(policy_tenant)) as uow:
        verdict = await policy_verdict(uow, agent_of(policy_tenant), AddClientNote.Meta)

    assert (verdict.mode, verdict.revision) == ("deny", 1)


async def test_a_named_command_beats_the_default_and_an_unnamed_one_falls_back(
    database: Database, policy_tenant: uuid.UUID, migrated_db: str
) -> None:
    """Имя команды в ``rules`` побеждает; не названная берёт ``default_mode``."""
    put_revision(
        migrated_db,
        policy_tenant,
        revision=1,
        paused=False,
        default_mode="gate",
        rules='{"client.add_note": "auto"}',
    )

    async with database.unit_of_work(agent_of(policy_tenant)) as uow:
        named = await policy_verdict(uow, agent_of(policy_tenant), AddClientNote.Meta)
        unnamed = await policy_verdict(uow, agent_of(policy_tenant), SendEmail.Meta)

    assert (named.mode, named.revision) == ("auto", 1)
    assert (unnamed.mode, unnamed.revision) == ("gate", 1)


async def test_a_rule_outside_the_closed_dictionary_reads_as_deny(
    database: Database, policy_tenant: uuid.UUID, migrated_db: str
) -> None:
    """Мусор в ``rules`` читается как ``deny``, а не как «что-то другое».

    **CHECK базы этот случай НЕ закрывает, и это названо прямо.** Ограничение
    стоит на колонке ``default_mode``; значения внутри ``jsonb`` не проверяет
    никто, кроме валидатора команды, — а строку в таблицу может положить и
    владелец, и будущая миграция данных. Единственный безопасный разбор
    неизвестного — самый узкий: порог, которого продукт не знает, не может
    означать «делает сам».
    """
    put_revision(
        migrated_db,
        policy_tenant,
        revision=1,
        paused=False,
        default_mode="auto",
        rules='{"client.add_note": "ask_later"}',
    )

    async with database.unit_of_work(agent_of(policy_tenant)) as uow:
        verdict = await policy_verdict(uow, agent_of(policy_tenant), AddClientNote.Meta)

    assert verdict.mode == "deny", "неизвестный порог прочитан не самым узким"
    assert verdict.revision == 1


async def test_the_policy_of_a_neighbour_does_not_leak_into_the_verdict(
    database: Database, policy_tenant: uuid.UUID, migrated_db: str
) -> None:
    """Вердикт считается по СВОЕЙ политике: соседская не видна и не действует.

    Половина этого утверждения держится RLS, вторая — явным предикатом по
    тенанту актора. Обе стоят намеренно: тот же приём, что у ``custom_field.create``,
    где тенант берётся из актора, хотя политика и так отфильтровала бы.
    """
    neighbour = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (neighbour, f"pol-{neighbour.hex[:12]}", "Сосед"),
        )
    try:
        put_revision(migrated_db, neighbour, revision=1, paused=False, default_mode="auto")

        async with database.unit_of_work(agent_of(policy_tenant)) as uow:
            verdict = await policy_verdict(uow, agent_of(policy_tenant), AddClientNote.Meta)

        assert (verdict.mode, verdict.revision) == ("deny", None), (
            "политика соседа доехала до вердикта — тенант читается не оттуда"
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


def test_the_two_refusals_of_the_policy_are_different_classes() -> None:
    """``PolicyDenied`` и ``PolicyGated`` — РАЗНЫЕ классы, и оба ловятся как отказ.

    Один класс с полем «почему» слился бы в один ``except`` и стёр бы разницу
    между «тенант запретил» и «человек должен решить»: первое — конец хода,
    второе — предложение, ждущее нажатия. Различить их обязан тип, а не разбор
    строки, потому что строку сравнивают на глаз, а тип — компилятор.

    Наследование от общей базы проверяется тоже: отказ, не являющийся
    ``CommandRejected``, вышел бы из шины пятисоткой мимо всех маппингов.
    """
    from corecrm.app.bus import CommandRejected

    assert PolicyDenied is not PolicyGated
    assert not issubclass(PolicyDenied, PolicyGated)
    assert not issubclass(PolicyGated, PolicyDenied)
    assert issubclass(PolicyDenied, CommandRejected)
    assert issubclass(PolicyGated, CommandRejected)


def test_the_closed_dictionary_of_the_python_home_is_the_scale_itself() -> None:
    """Порядок ``POLICY_MODES`` — шкала, а не алфавит.

    Значение имеет и состав, и порядок: интерфейс рисует три варианта подряд, и
    «Не делает» первым означало бы другой экран. Сведение четырёх домов — в
    ``tests/boundary/test_agent_policy_dictionary.py``; здесь утверждается сам
    факт, что порядок объявлен, а не получился.
    """
    assert POLICY_MODES == ("auto", "gate", "deny")


# ---------------------------------------------------------------------------
# agent.policy_set: смена политики командой, то есть в аудите по построению
# ---------------------------------------------------------------------------


@pytest.fixture
def journal(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Владелец в ``autocommit`` — им узлы СМОТРЯТ на закоммиченное шиной.

    Отдельная фикстура от :func:`owner` намеренно: тот держит открытую
    транзакцию до конца узла, а уборка контура гасит триггеры через ``alter
    table``, которому нужен ACCESS EXCLUSIVE. Два предмета — два соединения.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


async def set_policy(
    http: AsyncClient,
    *,
    policy_id: uuid.UUID | None = None,
    paused: bool = False,
    rules: dict[str, str] | None = None,
    default_mode: str = "deny",
) -> Any:
    """Смена политики так, как её шлёт пульт: снимок целиком, ключ идемпотентности."""
    return await send(
        http,
        "agent.policy_set",
        {
            "policy_id": str(policy_id or uuid.uuid4()),
            "paused": paused,
            "rules": {} if rules is None else rules,
            "default_mode": default_mode,
        },
        key=f"policy-{uuid.uuid4()}",
    )


def revisions_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[int]:
    """Номера ревизий тенанта по возрастанию."""
    return [
        int(row[0])
        for row in conn.execute(
            "select revision from app.agent_policy where tenant_id = %s order by revision",
            (tenant_id,),
        )
    ]


def journal_rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Строки журнала о смене политики: актор, команда, вид субъекта, исход."""
    return [
        tuple(row)
        for row in conn.execute(
            "select actor_kind, command, subject_kind, outcome from app.action_log"
            " where tenant_id = %s and command = 'agent.policy_set' order by id",
            (tenant_id,),
        )
    ]


async def test_changing_the_policy_leaves_a_row_in_the_journal(
    client: AsyncClient, domain: Contour, journal: psycopg.Connection[TupleRow]
) -> None:
    """SC3 «видно в аудите» исполнен ПО ПОСТРОЕНИЮ — и проверен узлом.

    «По построению» без узла неотличимо от «мы так думали»: ровно этот урок
    фазы 5 стоил ложного ``canRevert``. Смена политики идёт через шину, значит
    строка журнала появляется не потому, что её кто-то написал, а потому, что
    второго пути записи не существует.
    """
    await login(client, domain.admin)
    policy_id = uuid.uuid4()

    changed = await set_policy(client, policy_id=policy_id, default_mode="gate")
    assert changed.status_code == 200, changed.text

    assert journal_rows(journal, domain.tenant_id) == [
        ("human", "agent.policy_set", "agent_policy", "ok")
    ]
    stored = journal.execute(
        "select revision, paused, rules, default_mode, created_by from app.agent_policy"
        " where id = %s",
        (policy_id,),
    ).fetchone()
    assert stored is not None, "ревизия не появилась"
    assert stored[0] == 1
    assert (stored[1], stored[2], stored[3]) == (False, {}, "gate")
    assert stored[4] == domain.admin.user_id, "ревизия не назвала того, кто её поставил"


async def test_the_second_change_gets_the_next_revision_number(
    client: AsyncClient, domain: Contour, journal: psycopg.Connection[TupleRow]
) -> None:
    """Номер монотонен в пределах тенанта; прошлая ревизия остаётся на месте."""
    await login(client, domain.admin)

    assert (await set_policy(client, default_mode="deny")).status_code == 200
    assert (await set_policy(client, default_mode="gate")).status_code == 200

    assert revisions_of(journal, domain.tenant_id) == [1, 2]
    acting = journal.execute(
        "select default_mode from app.agent_policy where tenant_id = %s"
        " order by revision desc limit 1",
        (domain.tenant_id,),
    ).fetchone()
    assert acting is not None and acting[0] == "gate"


async def test_two_admins_racing_leave_one_revision_and_a_named_refusal(
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Гонка даёт ОДНУ ревизию, а не две с одним номером.

    Номер назначается ``max(revision) + 1`` в той же транзакции, что и вставка,
    и под ``READ COMMITTED`` оба администратора вычисляют одно и то же число.
    Спасает не расчёт, а ``unique (tenant_id, revision)``: второй упирается в
    него, ждёт коммита первого и получает НАЗВАННЫЙ отказ, а не пятисотку и не
    вторую строку. Проверяются обе половины — и число ревизий, и текст.
    """
    actor = Actor(
        kind="human",
        id=UserId(domain.admin.user_id),
        tenant=TenantId(domain.tenant_id),
        capabilities=frozenset({capability("agent_policy:update")}),
    )

    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    pool = Database(min_size=2, max_size=2)
    await pool.open()
    try:
        bus = CommandBus(pool)
        outcomes = await asyncio.gather(
            bus.execute(
                SetAgentPolicy(policy_id=uuid.uuid4(), paused=False, rules={}, default_mode="gate"),
                actor,
                idempotency_key=str(uuid.uuid4()),
            ),
            bus.execute(
                SetAgentPolicy(policy_id=uuid.uuid4(), paused=False, rules={}, default_mode="deny"),
                actor,
                idempotency_key=str(uuid.uuid4()),
            ),
            return_exceptions=True,
        )
    finally:
        await pool.close()
        get_settings.cache_clear()

    refused = [item for item in outcomes if isinstance(item, BaseException)]
    assert len(refused) == 1, f"гонка не сериализовалась: {outcomes}"
    assert isinstance(refused[0], CommandRejected), refused[0]
    assert str(refused[0]) == POLICY_CHANGED_MEANWHILE
    assert revisions_of(journal, domain.tenant_id) == [1]


async def test_an_actor_without_the_capability_is_refused_and_leaves_no_revision(
    client: AsyncClient, domain: Contour, journal: psycopg.Connection[TupleRow]
) -> None:
    """Смена политики — админское право; менеджеру отказ и НИ ОДНОЙ строки.

    Проверяется и отказ, и его последствие: отказ, оставивший ревизию, — это
    выданное право с дополнительным шагом.
    """
    await login(client, domain.manager)

    # Тело ОБЯЗАНО быть валидным, иначе узел меряет не то. До добора к `06-07`
    # здесь стояло `default_mode="auto"`, и после расширения валидатора до
    # ВЕРДИКТА такая ревизия отвергается моделью — то есть FastAPI ответил бы
    # 422 при разборе тела, ДО всякой авторизации, и «менеджеру отказано» стало
    # бы зелёным по неверной причине. Предмет узла — ПРАВО, поэтому порог взят
    # любой законный.
    refused = await set_policy(client, default_mode="gate")

    assert refused.status_code == 403, refused.text
    assert revisions_of(journal, domain.tenant_id) == []


async def test_auto_is_refused_for_a_command_that_cannot_be_taken_back(
    client: AsyncClient, domain: Contour, journal: psycopg.Connection[TupleRow]
) -> None:
    """«Делает сам» нельзя поставить команде, которую нечем откатить.

    ``email.send`` объявлена ``COMPENSATABLE``, а компенсации у неё нет — значит
    фактически она необратима, и её откат честно отказывает (``email_send.py``).
    Пульт политики рисует её ТАКОЙ ЖЕ строкой из трёх вариантов, как безобидную
    заметку: два клика администратора дали бы отправку писем клиентам без
    отката. Рубеж стоит в МОДЕЛИ команды, а не на экране — экран забыть можно,
    модель нет.

    Отказ приходит ДО транзакции, поэтому строки журнала нет: отказ из
    обработчика стоил бы строки журнала и её отката.
    """
    await login(client, domain.admin)

    refused = await set_policy(client, rules={"email.send": "auto"}, default_mode="deny")
    assert refused.status_code == 422, refused.text
    assert revisions_of(journal, domain.tenant_id) == []
    assert journal_rows(journal, domain.tenant_id) == []

    # Порог ниже «делает сам» для той же команды проходит: рубеж про автономию,
    # а не про саму команду.
    gated = await set_policy(client, rules={"email.send": "gate"}, default_mode="deny")
    assert gated.status_code == 200, gated.text

    # И «делает сам» для обратимой команды проходит: рубеж не запрещает автономию.
    reversible = await set_policy(client, rules={"client.add_note": "auto"}, default_mode="deny")
    assert reversible.status_code == 200, reversible.text


async def test_a_rule_naming_something_that_is_not_an_agent_tool_is_refused(
    client: AsyncClient, domain: Contour, journal: psycopg.Connection[TupleRow]
) -> None:
    """Ключ ``rules`` обязан быть инструментом агента — и это читается из реестра.

    Три разных промаха дают один отказ: несуществующее имя, команда без
    agent-поверхности (``custom_field.create``) и собственный канал вывода
    агента (``agent.propose``), который инструментом не является по решению K-6.
    Второго списка имён при этом не заводится: источник — тот же
    ``model_facing_commands()``, которым порождается tool-блок.
    """
    await login(client, domain.admin)

    for name in ("client.no_such_command", "custom_field.create", "agent.propose"):
        refused = await set_policy(client, rules={name: "gate"}, default_mode="deny")
        assert refused.status_code == 422, f"{name}: {refused.text}"

    assert revisions_of(journal, domain.tenant_id) == []


def test_the_policy_command_never_reaches_the_tool_block_of_the_agent() -> None:
    """Pattern 13: команда, нужная только человеку, префикса не платит.

    Холодный prefill замерен 118.5 с на 1982 токена (спайк S3, план ``05-15``),
    и каждая схема в стабильном префиксе стоит своей доли. Смена политики —
    действие администратора; отдать её модели значило бы позволить агенту
    выписать себе права.
    """
    assert "agent.policy_set" not in dict(model_facing_commands())
    assert "agent.policy_set" in registered_commands(), (
        "команда не зарегистрирована вовсе — узел выше зелен по неверной причине"
    )


def test_the_new_capability_belongs_to_the_admin_and_to_nobody_else() -> None:
    """``agent_policy:update`` — у админа, и четвёртой роли людей не заводится."""
    needed = capability("agent_policy:update")
    assert needed in capabilities_of(Role.ADMIN)
    assert needed not in capabilities_of(Role.HEAD)
    assert needed not in capabilities_of(Role.MANAGER)
    assert needed not in capabilities_of(Role.AGENT)


async def test_reverting_a_policy_revision_is_refused_by_one_named_text(
    client: AsyncClient, domain: Contour, journal: psycopg.Connection[TupleRow]
) -> None:
    """Откат смены политики отказывает, и отказывает ОДНИМ названным текстом.

    Прецедент ``email_send.py`` записан теми же словами и имеет свой узел
    (``tests/integration/test_revert.py``); докстрока не краснеет никогда —
    поэтому граница измеряется здесь, а не подразумевается.

    **Текст назначен ЗАМЕРОМ, и замер опроверг план.** План ``06-04`` назвал двух
    кандидатов — ``NOT_REVERSIBLE`` («компенсируемая без компенсации») и
    ``NOT_REVERSIBLE_HERE`` («субъект неизвестен ``_TARGET_SQL``») — и оба
    неверны. Приходит ТРЕТИЙ: ``404`` и ``NOT_FOUND_DETAIL``. Причина в порядке
    проверок: и маршрут (``api/actions.py:129``), и обработчик
    (``action_revert.py``, ветка ``SubjectNotFound``) отсеивают
    ``subject_kind != "client"`` ДО того, как посмотрят на класс обратимости и
    на реестр компенсаций. Ответ при этом обязан быть НЕОТЛИЧИМ от ответа на
    несуществующий номер действия (D-18, правило 4) — иначе откат становится
    оракулом существования, — и это сверяется побайтово, вместе с заголовком
    кода.

    **Положительный контроль в том же узле обязателен.** «404 на всё» —
    состояние, в котором этот узел был бы зелёным, ничего не проверяя. Поэтому
    рядом откатывается обычная заметка: она обязана вернуть 200, то есть узел
    умеет различать «нельзя» и «сломано».
    """
    await login(client, domain.admin)
    client_id = test_bus.seed_client(journal, domain)
    changed = await set_policy(client, default_mode="gate")
    assert changed.status_code == 200, changed.text
    action_id = changed.json()["action_id"]

    refused = await client.post(
        f"/api/actions/{action_id}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )
    missing = await client.post(
        "/api/actions/1000000000/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )

    assert refused.status_code == 404, refused.text
    assert refused.json()["detail"] == NOT_FOUND_DETAIL
    assert refused.content == missing.content, (
        "откат политики и откат несуществующего номера отвечают по-разному — "
        "различие само сообщает, что действие существует (D-18, правило 4)"
    )
    assert refused.headers.get("X-Error-Code") == missing.headers.get("X-Error-Code")

    # Ревизия на месте: отказ обязан быть отказом, а не тихим успехом.
    assert revisions_of(journal, domain.tenant_id) == [1]

    # Положительный контроль: механизм отката жив, отказ выше — про предмет.
    written = await send(
        client,
        "client.add_note",
        {"client_id": str(client_id), "body": "Проверка живости отката."},
        key=f"note-{uuid.uuid4()}",
    )
    assert written.status_code == 200, written.text
    undone = await client.post(
        f"/api/actions/{written.json()['action_id']}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )
    assert undone.status_code == 200, undone.text


# ---------------------------------------------------------------------------
# Третий предикат шины: версия в строке журнала и два отказа порознь
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_user(journal: psycopg.Connection[TupleRow], domain: Contour) -> uuid.UUID:
    """Учётка агента, ЗАКОММИЧЕННАЯ до прогона: шина ходит другим соединением.

    Сеет её ``journal`` (autocommit), а не ``owner``: ``owner`` в этом файле —
    соединение с откатом, и вставка в нём осталась бы невидимой пулу шины, то
    есть узел падал бы на внешнем ключе, а не на своём предмете. Форма общая, у
    неё один дом — :func:`tests.integration.test_bus.seed_agent_user`.
    """
    return test_bus.seed_agent_user(journal, domain)


@pytest.fixture
def shadow_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Контурный рубеж снят — иначе он отказал бы РАНЬШЕ политики.

    Порядок предикатов в шине ``IRREVERSIBLE → SHADOW → POLICY``, значит узел
    политики, забывший снять shadow, был бы зелен вакуумно: он получал бы
    ``ShadowRejected`` и не касался предмета вовсе. Снимается ровно тем
    способом, каким его снимет поставка, — конфигурацией контура.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def agent_with(agent_id: uuid.UUID, tenant_id: uuid.UUID, *caps: str) -> Actor:
    """Агент с ДОПИСАННЫМИ правами: иначе отказал бы рубеж прав, а не политика.

    В бою такого актора сегодня нет (у роли ``agent`` write-прав ноль) — он
    существует затем, чтобы рубеж был доказан ДО того, как волна 4 выдаст права.
    Тот же приём и тот же довод, что у ``test_agent_shadow.agent_actor_with_caps``.
    """
    return Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(caps),
    )


def note_command(client_id: uuid.UUID) -> AddClientNote:
    """Обратимая agent-поверхностная команда — та же во всех узлах предиката."""
    return AddClientNote(client_id=ClientId(client_id), body="Позвонить клиенту завтра")


def action_rows(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, command: str
) -> list[tuple[Any, ...]]:
    """Строки журнала по команде: исход, вид актора и версия политики."""
    return [
        tuple(row)
        for row in conn.execute(
            "select outcome, actor_kind, policy_revision from app.action_log"
            " where tenant_id = %s and command = %s order by id",
            (tenant_id, command),
        )
    ]


async def test_the_action_of_the_agent_carries_the_acting_policy_revision(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """SC3 «видно в аудите» со стороны ДЕЙСТВИЯ: строка несёт номер версии.

    Версий у тенанта две, и в строке обязана оказаться ВТОРАЯ. Узел с одной
    ревизией был бы зелен и у реализации, подставляющей первую попавшуюся, — а
    «политика тенанта» и «какая-то из его политик» это разные утверждения.

    Место постановки задано append-only-триггером, а не вкусом: менять после
    вставки разрешено ровно ``outcome``, ``finished_at`` и ``undone_by``, и
    ``policy_revision`` среди них нет. Значит номер обязан быть известен ДО
    ``app.begin_action`` — то есть решение принимается раньше, чем строка
    появляется.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="deny")
    put_revision(migrated_db, domain.tenant_id, revision=2, paused=False, default_mode="auto")
    client_id = test_bus.seed_client(journal, domain)

    outcome = await CommandBus(database).execute(
        note_command(client_id),
        agent_with(agent_user, domain.tenant_id, "note:create"),
        idempotency_key=str(uuid.uuid4()),
    )

    assert outcome.outcome == "ok"
    assert action_rows(journal, domain.tenant_id, "client.add_note") == [("ok", "agent", 2)], (
        "действие агента не назвало версию политики, по которой прошло, — "
        "или назвало не действующую"
    )


async def test_the_action_of_a_human_carries_no_policy_revision(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    migrated_db: str,
    shadow_off: None,
) -> None:
    """Человеку версия НЕ приписывается, хотя политика у тенанта есть.

    Политика — про агента. Строка человека с номером ревизии утверждала бы в
    бессрочном журнале, что действие человека чем-то разрешала политика агента,
    — то есть врала бы ровно в том месте, ради которого журнал существует.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    client_id = test_bus.seed_client(journal, domain)
    human = Actor(
        kind="human",
        id=UserId(domain.admin.user_id),
        tenant=TenantId(domain.tenant_id),
        capabilities=frozenset({"note:create"}),
    )

    outcome = await CommandBus(database).execute(
        note_command(client_id), human, idempotency_key=str(uuid.uuid4())
    )

    assert outcome.outcome == "ok"
    assert action_rows(journal, domain.tenant_id, "client.add_note") == [("ok", "human", None)]


async def test_a_deny_policy_refuses_the_agent_and_leaves_a_failed_row(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """``deny`` — конец хода, и след попытки в журнале остаётся."""
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="deny")
    client_id = test_bus.seed_client(journal, domain)

    with pytest.raises(PolicyDenied) as rejection:
        await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

    assert type(rejection.value) is PolicyDenied
    assert action_rows(journal, domain.tenant_id, "client.add_note") == [("failed", "agent", 1)], (
        "строка отказа не назвала ревизию, которая ОТКАЗАЛА: «почему агенту не "
        "разрешили» — первое, что спросит человек в ленте, и восстанавливать ответ "
        "соединением по времени фаза отвергла прямым решением"
    )


async def test_a_gate_policy_refuses_with_its_own_class(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """``gate`` — предложение, ждущее нажатия, и класс у него СВОЙ.

    Узел парный к предыдущему и отличается от него ровно одним значением в
    таблице политики. Один класс на оба исхода слился бы в один ``except`` и
    стёр бы разницу между «тенант запретил» и «человек должен решить» — там, где
    она наблюдаема человеком в ленте.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="gate")
    client_id = test_bus.seed_client(journal, domain)

    with pytest.raises(PolicyGated) as rejection:
        await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

    assert type(rejection.value) is PolicyGated, (
        "gate и deny отказали одним классом — различие исходов потеряно"
    )
    assert action_rows(journal, domain.tenant_id, "client.add_note") == [("failed", "agent", 1)]


async def test_a_refusal_without_any_revision_names_no_revision(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Парный узел: ревизии нет вовсе — и в строке отказа честно пусто.

    Без него «строка отказа несёт номер» было бы зелено и у реализации,
    подставляющей любое число. `None` тут не потеря, а единственный правдивый
    ответ: тенанта, которому политику не настроили, не запрещала ни одна
    ревизия — ему просто ни одна и не разрешала.
    """
    client_id = test_bus.seed_client(journal, domain)

    with pytest.raises(PolicyDenied):
        await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

    assert action_rows(journal, domain.tenant_id, "client.add_note") == [
        ("failed", "agent", None)
    ], "отказ без политики назвал номер ревизии — это ссылка в пустоту"


async def test_a_refusal_that_is_not_about_the_policy_names_no_revision(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
) -> None:
    """Третий парный узел: отказ ДРУГОГО рубежа ревизии не приписывает.

    Режим shadow включён (умолчание контура), политика разрешает всё — отказывает
    рубеж контура, к политике отношения не имеющий. Номер в его строке был бы
    утверждением, что действие остановила политика, — а её как раз не спрашивали
    в смысле решения.

    Узел стоит потому, что починка «строка отказа несёт ревизию» проходит через
    `_record_failure`, ОБЩИЙ для всех отказов шины: реализация, ставящая GUC
    безусловно, покрасит именно его.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    client_id = test_bus.seed_client(journal, domain)

    with pytest.raises(ShadowRejected):
        await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

    assert action_rows(journal, domain.tenant_id, "client.add_note") == [
        ("failed", "agent", None)
    ], "отказ shadow приписал себе ревизию политики — GUC ставится безусловно"


def test_the_base_of_the_two_refusals_is_never_caught_in_the_product() -> None:
    """`PolicyRefusal` существует ради НОМЕРА, а не ради общего `except`.

    База понадобилась механически: строка отказа пишется ВТОРОЙ транзакцией, а
    единственный носитель, пересекающий эту границу, — само исключение. Но та же
    база даёт возможность поймать оба отказа разом и тем стереть различие между
    «нельзя» (конец хода) и «спроси человека» (предложение, ждущее нажатия) —
    ровно то различие, ради которого классов два.

    Поэтому гейт: ни один модуль `src` не ловит базу. Шина различает случаи
    ЯВНЫМ кортежем классов, и это видно в её исходнике.
    """
    # Читается КОД, а не текст, и это не педантизм: первая редакция этого узла
    # искала подстроку и покраснела на ДОКСТРОКЕ самой базы, где написано, почему
    # ловить её нельзя. Гейт, красный на объяснении самого себя, сначала сужают,
    # а потом выключают (Pitfall 5) — поэтому инструмент здесь AST, тот же, что у
    # `test_no_handler_writes_the_feed_directly`.
    caught = [
        path.name
        for path in (BACKEND_SRC / "corecrm").rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ExceptHandler) and BASE_REFUSAL in _names_of(node.type)
    ]
    assert caught == [], (
        f"база отказов политики перехвачена: {caught}. Один except на оба отказа "
        "стирает разницу между «нельзя» и «спроси человека»"
    )


async def test_the_output_channel_is_not_gated_by_a_deny_policy(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """Канал вывода хода политикой НЕ гейтится (белый список K-6).

    Иначе ``deny``-политика лишила бы человека самой возможности узнать, что
    агент предлагал: предложение — это способ ЗАПИСАТЬ вывод хода, а не действие
    по домену. Тот же белый список и тот же довод, что у предиката shadow.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="deny")
    client_id = test_bus.seed_client(journal, domain)

    async def _record_proposal(command: Any, ctx: Any) -> None:
        await ctx.uow.execute("select 1")
        return None

    with canary_output_command(_record_proposal) as propose:
        outcome = await CommandBus(database).execute(
            propose(client_id=client_id),
            agent_with(agent_user, domain.tenant_id, "agent_run:record"),
        )

    assert outcome.outcome == "ok", (
        f"{PROPOSE_NAME} отклонена политикой: агент лишился канала вывода, то есть "
        "при deny человек не узнает, что агент предлагал"
    )
    assert action_rows(journal, domain.tenant_id, PROPOSE_NAME) == [("ok", "agent", None)], (
        "канал вывода получил версию политики — он политикой не проходил, и "
        "номер в его строке был бы ссылкой на решение, которого не принимали"
    )


# ---------------------------------------------------------------------------
# Композиция shadow × политика логическим И, и пауза без рестарта
# ---------------------------------------------------------------------------


async def test_removing_shadow_alone_grants_the_agent_nothing(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    shadow_off: None,
) -> None:
    """Вторая половина композиции: рубильник снят, а строки политики НЕТ.

    Первая половина (``shadow ON`` поверх разрешающей политики) стоит в
    ``test_agent_shadow.py`` рядом с самим предикатом shadow. Здесь — обратное
    направление, и оно отличается от узла ``deny``-политики тем, чего в контуре
    нет вовсе: ревизии. Fail-closed срабатывает не потому, что кто-то запретил, а
    потому, что никто не разрешал, — и это ровно то состояние, в котором сегодня
    находится КАЖДЫЙ контур продукта.

    Из этого следует главное свойство волны 3: снятие ``CORECRM_AGENT_SHADOW``
    само по себе прав агенту не выдаёт. Право записи выдаёт волна 4, и она
    выдаёт его тремя разными действиями, а не одной переменной окружения.
    """
    client_id = test_bus.seed_client(journal, domain)

    with pytest.raises(PolicyDenied) as rejection:
        await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

    assert type(rejection.value) is PolicyDenied
    assert [row[0] for row in action_rows(journal, domain.tenant_id, "client.add_note")] == [
        "failed"
    ]


async def test_a_pause_stops_the_write_on_the_very_next_command_without_a_restart(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """AGENT-16: пауза действует со СЛЕДУЮЩЕГО действия и без рестарта процесса.

    Оба действия идут ОДНИМ экземпляром шины, одним пулом соединений и без
    единого ``get_settings.cache_clear()`` между ними: пауза — это данные
    тенанта, а не конфигурация процесса, и путь её применения не проходит ни
    через окружение, ни через кэш настроек. Узел, перезапустивший что-нибудь
    между действиями, доказывал бы противоположное утверждение.

    Пауза — ТО ЖЕ поле политики (``06-CONTEXT``), поэтому она приезжает новой
    ревизией: второй выключатель рассинхронизировался бы с первым, и человек не
    понял бы, какой из них держит.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    client_id = test_bus.seed_client(journal, domain)
    bus = CommandBus(database)
    actor = agent_with(agent_user, domain.tenant_id, "note:create")

    before_pause = await bus.execute(
        note_command(client_id), actor, idempotency_key=str(uuid.uuid4())
    )
    assert before_pause.outcome == "ok"

    put_revision(migrated_db, domain.tenant_id, revision=2, paused=True, default_mode="auto")

    with pytest.raises(PolicyDenied) as rejection:
        await bus.execute(note_command(client_id), actor, idempotency_key=str(uuid.uuid4()))

    assert type(rejection.value) is PolicyDenied, (
        "пауза не остановила запись со следующего же действия — либо она читается "
        "не на каждом действии, либо потребовала рестарта"
    )
    assert [
        (row[0], row[2]) for row in action_rows(journal, domain.tenant_id, "client.add_note")
    ] == [
        ("ok", 1),
        ("failed", 2),
    ], (
        "журнал не различает ревизию, ПРИ которой прошло, и ревизию, КОТОРАЯ "
        "остановила: обе половины версионируемой политики обязаны быть в строке"
    )


# ---------------------------------------------------------------------------
# Седьмой потолок: действий агента в час на тенанта (AGENT-16)
# ---------------------------------------------------------------------------


#: Имя команды у ФОНОВЫХ строк, которыми узлы насыщают час.
#:
#: Отличается от команды под проверкой намеренно, и это замер, а не вкус: первая
#: редакция сеяла `client.add_note`, и утверждение о журнале читало сорок фоновых
#: строк вместе с одной проверяемой — узел падал не на своём предмете. Потолок
#: считает ЛЮБЫЕ действия агента, поэтому имя фоновых на счёт не влияет, а на
#: читаемость утверждения влияет решительно.
FILLER_COMMAND = "client.update_fields"


def fill_agent_hour(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    agent_id: uuid.UUID,
    *,
    count: int,
    actor_kind: str = "agent",
    outcome: str = "ok",
    minutes_ago: int = 5,
) -> None:
    """Насыпать в журнал ``count`` действий тенанта — ВЛАДЕЛЬЦЕМ и напрямую.

    Прикладной роли ``INSERT`` на ``app.action_log`` не выдан (иначе журнал
    подделывался бы тривиально), поэтому обстановку сеет владелец. Через шину её
    сеять нельзя: сорок настоящих команд — это сорок доменных записей и минуты
    прогона, а предмет узла — счёт, а не запись.

    ``minutes_ago`` параметризован, потому что окно — ЧАС, и узел про «час
    прошёл» отличается от узла про «час не прошёл» ровно этим числом.
    """
    conn.execute(
        "insert into app.action_log"
        " (tenant_id, actor_kind, actor_id, command, subject_kind, subject_id,"
        "  reversibility, outcome, started_at)"
        " select %s, %s, %s, %s, 'client', %s, 'reversible', %s,"
        "        now() - make_interval(mins => %s)"
        "   from generate_series(1, %s)",
        (
            tenant_id,
            actor_kind,
            agent_id,
            FILLER_COMMAND,
            uuid.uuid4(),
            outcome,
            minutes_ago,
            count,
        ),
    )


async def test_the_rate_ceiling_refuses_when_the_hour_is_full(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """AGENT-16, вторая половина: потолок действий в час отказывает.

    Политика при этом самая широкая — то есть отказывает ИМЕННО потолок, а не
    порог. Повод у отказа свой: класс тот же (``PolicyDenied`` — ход на этом
    кончается), но текст называет исчерпанный потолок, а не запрет тенанта.
    Текст нейтрален и не называет ни владельца записи, ни её содержимого (D-18).
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    fill_agent_hour(journal, domain.tenant_id, agent_user, count=MAX_ACTIONS_PER_HOUR)
    client_id = test_bus.seed_client(journal, domain)

    with pytest.raises(PolicyDenied) as rejection:
        await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

    assert RATE_EXHAUSTED in str(rejection.value), (
        "потолок отказал текстом порога — человек в ленте не отличит «тенант "
        f"запретил» от «слишком часто»: {rejection.value}"
    )
    assert [row[0] for row in action_rows(journal, domain.tenant_id, "client.add_note")] == [
        "failed"
    ], "отказ потолка не оставил следа попытки"


async def test_an_action_passes_one_short_of_the_ceiling(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """Парный узел: под потолком обычное действие проходит.

    Без него отказ выше объяснялся бы чем угодно — сломанным счётом, вечно
    истинным условием, опечаткой в сравнении. Разница между двумя узлами ровно
    одна: на единицу меньше строк в журнале.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    fill_agent_hour(journal, domain.tenant_id, agent_user, count=MAX_ACTIONS_PER_HOUR - 1)
    client_id = test_bus.seed_client(journal, domain)

    outcome = await CommandBus(database).execute(
        note_command(client_id),
        agent_with(agent_user, domain.tenant_id, "note:create"),
        idempotency_key=str(uuid.uuid4()),
    )

    assert outcome.outcome == "ok"


async def test_the_ceiling_counts_this_tenant_this_actor_and_this_hour_only(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """Три вещи, которые в счёт НЕ входят, и каждая — свой канал утечки.

    * **чужой тенант** — иначе сосед исчерпывает наш потолок, то есть получает
      отказ в обслуживании соседнего контура одним трафиком;
    * **действия человека** — иначе активный менеджер останавливает агента, и
      «потолок агента» перестаёт быть потолком агента;
    * **действия старше часа** — иначе окно не окно, а «за всё время», и потолок
      исчерпывается однажды и навсегда.

    Все три налиты В ИЗБЫТКЕ (по величине потолка каждая), и действие обязано
    пройти. Узел один, потому что предмет один: что именно попадает в ``where``.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    neighbour = uuid.uuid4()
    journal.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (neighbour, f"pol-{neighbour.hex[:12]}", "Сосед"),
    )
    try:
        fill_agent_hour(journal, neighbour, agent_user, count=MAX_ACTIONS_PER_HOUR)
        fill_agent_hour(
            journal, domain.tenant_id, agent_user, count=MAX_ACTIONS_PER_HOUR, actor_kind="human"
        )
        fill_agent_hour(
            journal, domain.tenant_id, agent_user, count=MAX_ACTIONS_PER_HOUR, minutes_ago=61
        )
        client_id = test_bus.seed_client(journal, domain)

        outcome = await CommandBus(database).execute(
            note_command(client_id),
            agent_with(agent_user, domain.tenant_id, "note:create"),
            idempotency_key=str(uuid.uuid4()),
        )

        assert outcome.outcome == "ok", (
            "потолок сосчитал чужого тенанта, человека или прошлый час — "
            "каждый из трёх случаев отдельный канал отказа в обслуживании"
        )
    finally:
        # Строки журнала соседа НЕ удаляются, и это не забывчивость: `app.action_log`
        # append-only и на гранте, и на BEFORE-триггере — `delete` отказывает и
        # владельцу (замерено: `RestrictViolation`). Внешнего ключа на `app.tenant`
        # у журнала нет намеренно (D-15: журнал бессрочен и переживает тенанта),
        # поэтому уборка тенанта проходит, а строки остаются — ровно как в поставке.
        journal.execute("delete from app.tenant where id = %s", (neighbour,))


async def test_a_refused_attempt_does_not_eat_the_ceiling(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """Неудачные попытки потолок НЕ едят: считаются только состоявшиеся действия.

    Иначе отказ сам себя воспроизводил бы: каждая отклонённая попытка оставляет
    строку ``failed``, и потолок, считающий их, закрывался бы навсегда после
    первого же всплеска отказов — включая отказы, вызванные им самим.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    fill_agent_hour(
        journal, domain.tenant_id, agent_user, count=MAX_ACTIONS_PER_HOUR, outcome="failed"
    )
    client_id = test_bus.seed_client(journal, domain)

    outcome = await CommandBus(database).execute(
        note_command(client_id),
        agent_with(agent_user, domain.tenant_id, "note:create"),
        idempotency_key=str(uuid.uuid4()),
    )

    assert outcome.outcome == "ok"


async def test_the_output_channel_is_not_stopped_by_the_ceiling(
    database: Database,
    domain: Contour,
    journal: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    migrated_db: str,
    shadow_off: None,
) -> None:
    """Канал вывода потолком не останавливается — тот же довод, что у порога.

    Исчерпанный потолок означает «агент слишком часто ДЕЙСТВУЕТ», а не «агенту
    нечего сказать». Останови канал вывода — и человек перестанет узнавать даже
    то, что агент упёрся в потолок.
    """
    put_revision(migrated_db, domain.tenant_id, revision=1, paused=False, default_mode="auto")
    fill_agent_hour(journal, domain.tenant_id, agent_user, count=MAX_ACTIONS_PER_HOUR)
    client_id = test_bus.seed_client(journal, domain)

    async def _record_proposal(command: Any, ctx: Any) -> None:
        await ctx.uow.execute("select 1")
        return None

    with canary_output_command(_record_proposal) as propose:
        outcome = await CommandBus(database).execute(
            propose(client_id=client_id),
            agent_with(agent_user, domain.tenant_id, "agent_run:record"),
        )

    assert outcome.outcome == "ok"
