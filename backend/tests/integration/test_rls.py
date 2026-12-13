"""TENANT-04, механизмы 3 и 4: соединение без актора и запрос без тенанта.

Четыре механизма TENANT-04 независимы, и по отдельности каждый обходится:

1. ``Actor.tenant`` без умолчания — ``tests/unit/test_actor.py``;
2. ``current_actor()`` бросает — ``tests/unit/test_context.py``;
3. пул приватен, наружу торчит только ``unit_of_work(actor)`` — **здесь**;
4. RLS fail-closed: без ``app.tenant_id`` строк ноль, а не все — **здесь**.

Все проверки идут **ролью приложения** ``corecrm_app``, а не владельцем схемы.
Это принципиально: в режиме testcontainers владелец является суперпользователем,
а суперпользователь обходит RLS целиком, поэтому проверка «владелец не видит
чужого» была бы вакуумной в одну сторону и ложно-красной в другую. Данные тоже
заводятся ролью приложения — через ``unit_of_work``, то есть по тому же пути,
которым ходит продукт. Тест поэтому одинаково осмыслен в обоих режимах фикстуры
БД (внешний кластер и контейнер).
"""

from __future__ import annotations

import inspect
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from pathlib import Path

import psycopg
import pytest

from corecrm.adapters.db.uow import Database, typed_cursor
from corecrm.app.bus import CommandBus
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, set_role_password

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "corecrm"


@dataclass(frozen=True)
class UserRow:
    """Строка ``app.app_user`` для :func:`typed_cursor` — читаем по имени, не по индексу."""

    id: uuid.UUID
    email: str


def make_actor(kind: str = "human") -> Actor:
    """Актор в собственном свежем тенанте."""
    return Actor(
        kind=kind,  # type: ignore[arg-type]
        id=UserId(uuid.uuid4()),
        tenant=TenantId(uuid.uuid4()),
        capabilities=frozenset({"client:update"}),
    )


def with_credentials(url: str, user: str, password: str) -> str:
    """Подменить учётные данные в DSN, сохранив хост, порт и базу."""
    scheme, _, rest = url.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    return f"{scheme}://{user}:{password}@{host_and_db}"


@pytest.fixture(scope="session")
def app_role_url(migrated_db: str) -> str:
    """DSN роли приложения ``corecrm_app``.

    Пароль задаётся здесь, потому что миграция роль создаёт, но пароль ей ставит
    только при наличии ``CORECRM_APP_PASSWORD`` — в поставке это делает
    ``initdb``, в тестах некому.

    **Прежняя оговорка «значение — hex uuid, поэтому подстановка в DDL
    безопасна по построению» снята вместе с подстановкой (WR-16).** Верна в ней
    была только скобка: ``alter role`` действительно не принимает
    плейсхолдеров — это utility statement. Но из этого не следует, что текст
    надо клеить: ``psycopg.sql.Literal`` цитирует значение по правилам сервера
    без всякого плейсхолдера. Рассуждение «сегодня значение безопасное»
    перестаёт быть верным в день, когда пароль возьмут из окружения.
    """
    password = f"rls{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    return with_credentials(migrated_db, APP_ROLE, password)


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """``Database`` ролью приложения, с пулом ровно в одно соединение.

    ``max_size=1`` — не оптимизация, а условие теста на утечку: все транзакции
    обязаны попасть на один и тот же физический бэкенд, иначе «контекст не
    протёк» доказывалось бы тем, что соединения просто разные.

    DSN приходит через окружение, а не аргументом: ``Database`` намеренно не
    принимает строку подключения, и тест ходит тем же путём, что и поставка.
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
async def two_tenants(database: Database, migrated_db: str) -> AsyncIterator[tuple[Actor, Actor]]:
    """Два тенанта, у каждого по пользователю. Заводятся ролью приложения.

    Убираются ею же — кроме строки реестра: с ревизии ``0047`` у роли приложения нет
    ``delete`` на ``app.tenant`` (снятие контура — операция владельца), и строку реестра
    снимает владелец.
    """
    first, second = make_actor(), make_actor()
    for actor, label in ((first, "A"), (second, "B")):
        async with database.unit_of_work(actor) as connection:
            await connection.execute(
                "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
                (str(actor.tenant), f"t-{actor.tenant.hex[:12]}", f"Тенант {label}"),
            )
            await connection.execute(
                "insert into app.app_user (id, tenant_id, email, display_name)"
                " values (%s, %s, %s, %s)",
                (
                    str(actor.id),
                    str(actor.tenant),
                    f"user-{actor.id.hex[:12]}@example.test",
                    f"Пользователь тенанта {label}",
                ),
            )
    try:
        yield first, second
    finally:
        for actor in (first, second):
            async with database.unit_of_work(actor) as connection:
                await connection.execute(
                    "delete from app.app_user where tenant_id = %s", (str(actor.tenant),)
                )
            with psycopg.connect(migrated_db, autocommit=True) as registry:
                registry.execute("delete from app.tenant where id = %s", (str(actor.tenant),))


# ---------------------------------------------------------------------------
# Механизм 4: политика fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_missing_guc_yields_no_rows(
    database: Database, two_tenants: tuple[Actor, Actor], app_role_url: str
) -> None:
    """Строка TENANT-04: запрос без ``app.tenant_id`` возвращает ноль строк.

    Непустота таблицы доказывается **той же ролью и тем же запросом**, только с
    поставленным контекстом. Разница между двумя половинами теста ровно одна —
    GUC, поэтому «ноль» не может объясняться пустой таблицей или отсутствием
    прав.

    Это и есть fail-closed: предикат политики получает NULL (спасибо
    ``nullif(current_setting(...), '')``), не совпадает ни с одной строкой и
    отдаёт ноль — вместо «всех» при fail-open и вместо ошибки, которой политика
    падала бы без ``nullif``.
    """
    actor, _ = two_tenants

    async with database.unit_of_work(actor) as connection:
        cursor = await connection.execute("select count(*) from app.app_user")
        row = await cursor.fetchone()
    assert row is not None
    visible_with_context = row[0]
    assert visible_with_context >= 1, "таблица пуста — тест ниже был бы вакуумным"

    with psycopg.connect(app_role_url) as bare:
        without_context = bare.execute("select count(*) from app.app_user").fetchone()
        predicate = bare.execute(
            "select nullif(current_setting('app.tenant_id', true), '') is null"
        ).fetchone()

    assert without_context is not None
    assert without_context[0] == 0, (
        "без app.tenant_id роль приложения увидела строки — политика fail-open"
    )
    assert predicate is not None
    assert predicate[0] is True, "предикат тенанта не NULL — fail-closed держится на случайности"


@pytest.mark.slow
@pytest.mark.db
async def test_tenant_isolation_blocks_cross_tenant_read(
    database: Database, two_tenants: tuple[Actor, Actor]
) -> None:
    """Актор тенанта A не видит запись тенанта B — ни списком, ни по прямому идентификатору.

    Вторая половина важнее первой: «нет в списке» обходится прямой ссылкой, и
    именно так утечки и выглядят на практике.
    """
    first, second = two_tenants

    async with database.unit_of_work(first) as connection:
        async with typed_cursor(connection, UserRow) as cursor:
            await cursor.execute("select id, email from app.app_user order by email")
            visible = await cursor.fetchall()

        cursor_by_id = await connection.execute(
            "select count(*) from app.app_user where id = %s", (str(second.id),)
        )
        direct = await cursor_by_id.fetchone()

    assert [row.id for row in visible] == [first.id]
    assert direct is not None
    assert direct[0] == 0, "чужая запись достижима по прямому идентификатору"


@pytest.mark.slow
@pytest.mark.db
async def test_tenant_isolation_blocks_cross_tenant_write(
    database: Database, two_tenants: tuple[Actor, Actor]
) -> None:
    """``USING`` без ``WITH CHECK`` фильтрует чтение и пропускает запись — здесь есть оба.

    Проверка добавлена сверх плана: политика с одним лишь ``USING`` выглядит
    рабочей на всех тестах чтения и при этом позволяет записать строку с чужим
    ``tenant_id``.
    """
    first, second = two_tenants

    async with database.unit_of_work(first) as connection:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await connection.execute(
                "insert into app.app_user (id, tenant_id, email, display_name)"
                " values (%s, %s, %s, %s)",
                (
                    str(uuid.uuid4()),
                    str(second.tenant),
                    f"smuggled-{uuid.uuid4().hex[:8]}@example.test",
                    "Подложенный пользователь",
                ),
            )


@pytest.mark.slow
@pytest.mark.db
async def test_the_policy_of_another_tenant_is_invisible_and_unwritable(
    database: Database, two_tenants: tuple[Actor, Actor], migrated_db: str
) -> None:
    """Ревизия ``0017``: политика чужого тенанта не видна и не пишется.

    Таблица политики попадает внутрь периметра RLS С ПЕРВОЙ СТРОКИ, а не после
    того, как ею начнут пользоваться: политика — единственное данное, которое
    разрешает агенту писать, и её чтение через границу тенанта равно чтению
    чужой модели прав (``T-06-04-03``).

    Обе половины проверяются порознь тем же приёмом, что у ``app.app_user``
    выше: «нет в списке» обходится прямой ссылкой, а ``USING`` без
    ``WITH CHECK`` пропускает запись в чужой тенант при исправном чтении.

    **Уборка здесь, а не в фикстуре, и это не небрежность.** ``DELETE`` на
    ``app.agent_policy`` прикладной роли не выдан, а append-only-триггер
    запрещает его даже владельцу — значит убрать строку может только владелец и
    только с временно погашенным триггером (Pitfall 4, тот же приём, что у
    ``wipe_domain``). Без уборки разбор фикстуры ``two_tenants`` упёрся бы во
    внешний ключ на ``app.tenant``, и красным стал бы соседний узел.
    """
    first, second = two_tenants
    mine, alien = uuid.uuid4(), uuid.uuid4()

    try:
        async with database.unit_of_work(first) as connection:
            await connection.execute(
                "insert into app.agent_policy (id, tenant_id, revision, default_mode)"
                " values (%s, %s, %s, %s)",
                (str(mine), str(first.tenant), 1, "gate"),
            )

        async with database.unit_of_work(second) as connection:
            listed = await (
                await connection.execute("select count(*) from app.agent_policy")
            ).fetchone()
            direct = await (
                await connection.execute(
                    "select count(*) from app.agent_policy where id = %s", (str(mine),)
                )
            ).fetchone()

        assert listed is not None and listed[0] == 0, "политика чужого тенанта видна списком"
        assert direct is not None and direct[0] == 0, (
            "политика чужого тенанта достижима по прямому идентификатору"
        )

        async with database.unit_of_work(second) as connection:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await connection.execute(
                    "insert into app.agent_policy (id, tenant_id, revision, default_mode)"
                    " values (%s, %s, %s, %s)",
                    (str(alien), str(first.tenant), 2, "auto"),
                )
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as owner:
            owner.execute(
                "alter table app.agent_policy disable trigger aa_agent_policy_append_only"
            )
            try:
                owner.execute(
                    "delete from app.agent_policy where tenant_id = any(%s)",
                    ([str(first.tenant), str(second.tenant)],),
                )
            finally:
                owner.execute(
                    "alter table app.agent_policy enable trigger aa_agent_policy_append_only"
                )


# ---------------------------------------------------------------------------
# Механизм 3: контекст не переживает транзакцию
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_guc_does_not_leak_across_uow(
    database: Database, two_tenants: tuple[Actor, Actor], app_role_url: str
) -> None:
    """Строка TENANT-04: контекст не переживает транзакцию и не утекает через пул.

    Три независимых наблюдения в одном тесте, потому что порознь каждое
    неубедительно:

    1. обе транзакции идут на **одном и том же** бэкенде (``pg_backend_pid``
       совпадает) — иначе изоляция объяснялась бы разными соединениями;
    2. вторая транзакция видит **свой** тенант, а не тенант первой;
    3. на отдельном соединении зафиксировано, что после COMMIT значение
       ``set_config(..., true)`` не сохраняется: ``current_setting`` отдаёт
       пустую строку (предпосылка A3), а ``nullif(...)`` — NULL.
    """
    first, second = two_tenants

    async with database.unit_of_work(first) as connection:
        cursor = await connection.execute(
            "select pg_backend_pid(), current_setting('app.tenant_id', true)"
        )
        inside_first = await cursor.fetchone()

    async with database.unit_of_work(second) as connection:
        cursor = await connection.execute(
            "select pg_backend_pid(), current_setting('app.tenant_id', true)"
        )
        inside_second = await cursor.fetchone()

    assert inside_first is not None
    assert inside_second is not None
    assert inside_first[0] == inside_second[0], (
        "транзакции ушли на разные бэкенды — тест не про утечку через пул"
    )
    assert inside_first[1] == str(first.tenant)
    assert inside_second[1] == str(second.tenant)
    assert inside_second[1] != inside_first[1]

    # Что именно остаётся в GUC после COMMIT — предпосылка A3 на пути пула.
    with psycopg.connect(app_role_url) as probe:
        probe.execute("select set_config('app.tenant_id', %s, true)", (str(first.tenant),))
        probe.commit()
        leftover = probe.execute(
            "select current_setting('app.tenant_id', true) is null,"
            "       current_setting('app.tenant_id', true),"
            "       nullif(current_setting('app.tenant_id', true), '') is null"
        ).fetchone()
        probe.commit()

    assert leftover is not None
    assert leftover[0] is False, "GUC стал SQL NULL — предпосылка A3 изменилась"
    assert leftover[1] == "", f"после COMMIT ожидалась пустая строка, получено {leftover[1]!r}"
    assert leftover[2] is True, "nullif(...) перестал давать NULL — предикаты политик надо править"


@pytest.mark.slow
@pytest.mark.db
def test_a_plain_set_would_have_leaked(app_role_url: str) -> None:
    """Канарейка: анти-паттерн, от которого защищаемся, действительно работает.

    Плейн ``SET`` живёт до конца **сессии**, а не транзакции, и после COMMIT
    значение остаётся видимым. Соединение, вернувшееся в пул с таким значением,
    отдало бы чужой тенант следующему клиенту. Тест выше зелёный не потому, что
    PostgreSQL «сам всё забывает», а потому что ``unit_of_work`` пользуется
    ``set_config(..., true)``.
    """
    ghost = uuid.uuid4()
    with psycopg.connect(app_role_url) as probe:
        probe.execute(f"set app.tenant_id = '{ghost}'")
        probe.commit()
        survived = probe.execute("select current_setting('app.tenant_id', true)").fetchone()
        probe.commit()

    assert survived is not None
    assert survived[0] == str(ghost), (
        "плейн SET перестал переживать транзакцию — проверить, не изменилась ли "
        "семантика в этой версии PostgreSQL, и пересмотреть обоснование set_config"
    )


# ---------------------------------------------------------------------------
# Слот видимости: объявлен, но в фазе 1 не расширяется
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
async def test_visibility_scope_defaults_to_user(
    database: Database, two_tenants: tuple[Actor, Actor]
) -> None:
    """Умолчание — ``user``. Расширение до тенанта в фазе 1 не происходит никогда.

    Слот существует уже сейчас, чтобы фаза 2 (D-20) и фаза 5 (D-19) не
    переписывали RLS-политику: политика уже умеет его читать. Но пока агента
    нет, значение ``tenant`` не ставится — а «объявлено и не используется» и
    «объявлено и тихо включено» различаются только тестом.
    """
    actor, _ = two_tenants

    async with database.unit_of_work(actor) as connection:
        cursor = await connection.execute("select current_setting('app.visibility_scope', true)")
        default = await cursor.fetchone()

    assert default is not None
    assert default[0] != "tenant"
    assert default[0] == "user"


@pytest.mark.slow
@pytest.mark.db
async def test_the_bus_opens_the_agent_transaction_in_the_whole_tenant(
    database: Database, two_tenants: tuple[Actor, Actor]
) -> None:
    """Второй носитель D-19: транзакцию агента открывает ШИНА, и в scope ``tenant``.

    Умолчание порта остаётся ``user`` (узел выше), и человек его не теряет —
    здесь проверяются ОБА актора, потому что «агент видит весь тенант» и «все
    видят весь тенант» различаются ровно одним из этих двух утверждений.

    Узел зовёт приватный хелпер шины намеренно: ``CommandBus._uow`` — это и есть
    единственное место, где scope выбирается, и спрашивать у него значит
    спрашивать у правила, а не у его копии. Читается GUC ВНУТРИ транзакции,
    то есть ровно то значение, которое видят RLS-политики.
    """
    human, _ = two_tenants
    agent = replace(human, kind="agent")
    bus = CommandBus(database)
    scope_sql = "select current_setting('app.visibility_scope', true)"

    async with bus._uow(agent) as connection:
        cursor = await connection.execute(scope_sql)
        agent_scope = await cursor.fetchone()

    async with bus._uow(human) as connection:
        cursor = await connection.execute(scope_sql)
        human_scope = await cursor.fetchone()

    assert agent_scope is not None
    assert agent_scope[0] == "tenant", (
        "агент открывает транзакцию в scope user: его учётка без поддерева не "
        "увидит ни одного факта, а `agent.propose` упрётся в RESTRICTIVE-политику "
        "видимости при записи в ленту (D-19, 05-RESEARCH § Pitfall 2)"
    )
    assert human_scope is not None
    assert human_scope[0] == "user", (
        "расширение видимости досталось человеку: D-19 назначен агенту и ingest'у, "
        "а не всякому, кто пришёл через шину"
    )


def test_tenant_visibility_is_widened_only_by_declared_carriers() -> None:
    """``visibility_scope="tenant"`` в ``src/corecrm`` — ровно у объявленных.

    Переобъявление границы фазы 1 (план 03-06): прежняя редакция утверждала
    «фаза 1 не расширяет видимость никогда» и исполнила назначение — первый
    законный носитель D-19 (ingest: входящее разбирается ДО того, как стало
    ясно, чьё оно) пришёл к красному гейту и переписал его письменно, а не
    унаследовал молчание. Носитель ровно один — ``cli._ingest_uow``.

    Второе переобъявление — план 05-04, и абзац выше сохранён как есть: история
    границы — часть её ценности. Носителей теперь два, второй — ``CommandBus._uow``
    (транзакция актора-агента; D-19 называет агента прямым текстом, а в scope
    ``user`` учётка агента без поддерева не увидела бы ни одного факта). Оба
    гейта переписаны в той же правке, которой появился носитель.

    Проверяется исходник, а не поведение: значение может прийти в шину из
    единственного места, и увидеть это место глазами на ревью — ровно та
    проверка, которая перестаёт выполняться на третьем месяце.
    """
    call_site = re.compile(r"""visibility_scope\s*=\s*["']tenant["']""")
    offenders = sorted(
        {
            path.relative_to(SOURCE_ROOT).as_posix()
            for path in sorted(SOURCE_ROOT.rglob("*.py"))
            for line in path.read_text(encoding="utf-8").splitlines()
            if call_site.search(line)
        }
    )
    assert offenders == ["app/bus.py", "cli.py"], (
        f"видимость до тенанта расширяют: {offenders}; объявлены ровно два носителя — "
        "cli.py (_ingest_uow) и app/bus.py (CommandBus._uow). Новый носитель — "
        "письменное переобъявление здесь и в test_layering._TENANT_SCOPE_CALL_SITES, "
        "не молчаливое добавление."
    )


# ---------------------------------------------------------------------------
# Механизм 3, статическая половина: соединения без актора не существует
# ---------------------------------------------------------------------------


def test_database_exposes_no_connection_accessor() -> None:
    """Публичная поверхность — ``open``, ``close``, ``unit_of_work``. И всё.

    Появление здесь чего-нибудь вроде ``connection()`` или ``pool`` означало бы
    второй путь записи: мимо шины команд, мимо ``action_log``, мимо аудита.
    """
    public = sorted(name for name in dir(Database) if not name.startswith("_"))
    assert public == ["close", "open", "unit_of_work"]


def test_there_is_no_transaction_without_an_actor() -> None:
    """``actor`` — обязательный позиционный аргумент, без значения по умолчанию."""
    parameters = inspect.signature(Database.unit_of_work).parameters
    assert list(parameters)[1] == "actor"
    assert parameters["actor"].default is inspect.Parameter.empty

    scope = parameters["visibility_scope"]
    assert scope.kind is inspect.Parameter.KEYWORD_ONLY, (
        "расширение видимости обязано быть видно в месте вызова словом, а не позицией"
    )
    assert scope.default == "user"
