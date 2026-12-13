"""АТС контура — данные тенанта: ревизия ``0048``, дверь ``app.telephony_list()``, команда
``tenant.set_telephony`` (план ``12.1-12``, критерий 6 § Phase 12.1, ``D-09-28``).

Решение владельца (``12.1-CONTEXT.md`` § «Настройки АТС»): адрес, порт, приложение и
пользователь АТС лежат в строке тенанта, пароль — ссылкой на файл секрета; применяются тем же
``tenant configure --from``; процесс ``ari`` один на все тенанты, по образцу почты (дверь
``app.mailbox_list()``). Решение «после исследования»: копия записи на АТС — настройка тенанта,
по умолчанию удаляется (``keep_copy_on_pbx = false``).

Три предмета, и у каждого свои узлы:

* **дверь** — тенант с АТС назван, без АТС — нет, с надгробием — нет; транзакция нулевого
  тенанта, в которой процесс её зовёт, ничего другого не читает;
* **команда** — кладёт строку целиком (декларативно), отказывает чужому контуру и чужому файлу
  пароля ДО записи, право — только администратору; в журнал действий уходит ПУТЬ, а не пароль;
* **схема** — база держит то же вторым рубежом: АТС задаётся вся или никак, путь пароля —
  одно имя в каталоге ``/run/secrets/ari``, порт — в пределах TCP.

**Почему файл пароля обязан называться слагом ЭТОГО контура** (правило 2 исполнителя, сверх
плана): команда открыта администратору контура по HTTP, а процесс ``ari`` читает файл по пути из
строки и шлёт его содержимое на адрес из той же строки. Путь к файлу соседа рядом со своим адресом
отдал бы администратору контура A пароль АТС контура B. Поэтому путь не выбирается, а сверяется:
``/run/secrets/ari/<слаг контура>``.

Узлы ходят шиной напрямую (форма ``test_channel_admin._declare_class``): предмет — команда и база,
а не HTTP. Контуры кладёт ``test_auth`` (роль-владелец), убирает его же продуктовая уборка.
"""

from __future__ import annotations

import ast
import json
import uuid
from collections.abc import Iterator
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from tests.integration import test_auth, test_rls

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour
database = test_rls.database

pytestmark = [pytest.mark.db]

#: Имя команды и права — одной строкой на узлы.
COMMAND: Final = "tenant.set_telephony"
RIGHT: Final = "tenant:telephony"

#: Дверь перечисления АТС. Литералом, как у ``0038``: имя читают ревизия, ``cli.py`` и
#: контракт definer-функций, и узел сверяет БАЗУ, а не константу ревизии.
DOOR: Final = "app.telephony_list"

#: Каталог паролей АТС в контейнере ``ari`` (bind-монтаж ``.secrets/ari`` только на чтение).
SECRETS_DIR: Final = "/run/secrets/ari"

#: Тенант «ни один» — тот же нулевой uuid, что у ``cli._INGEST_NO_TENANT``.
NO_TENANT: Final = uuid.UUID(int=0)

NOTICE: Final = "Разговор записывается для контроля качества"
RETENTION: Final = 90
PBX_HOST: Final = "pbx.contour.invalid"
PBX_PORT: Final = 8088
PBX_APP: Final = "corecrm"
PBX_USER: Final = "corecrm-ari"

#: Колонки двери в порядке выдачи.
DOOR_COLUMNS: Final = (
    "tenant_id",
    "pbx_host",
    "pbx_port",
    "pbx_app",
    "pbx_username",
    "pbx_password_file",
    "keep_copy_on_pbx",
)


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СЧИТАЮТ строки по адресу контура и кладут надгробие."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _slug(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> str:
    row = owner.execute("select slug from app.tenant where id = %s", (tenant_id,)).fetchone()
    assert row is not None, f"контура {tenant_id} нет"
    return str(row[0])


def _admin(contour: Contour, *rights: str) -> Actor:
    from corecrm.domain.access import capability

    return Actor(
        kind="human",
        id=UserId(contour.admin.user_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=frozenset(capability(item) for item in (rights or (RIGHT,))),
    )


def _pbx(password_file: str, **changes: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "host": PBX_HOST,
        "port": PBX_PORT,
        "app": PBX_APP,
        "username": PBX_USER,
        "password_file": password_file,
    }
    spec.update(changes)
    return spec


def _command(contour_id: uuid.UUID, **fields: Any) -> Any:
    from corecrm.app.commands.tenant_set_telephony import SetTenantTelephony

    body: dict[str, Any] = {
        "contour_id": contour_id,
        "notice_text": NOTICE,
        "retention_days": RETENTION,
    }
    body.update(fields)
    return SetTenantTelephony.model_validate(body)


async def _execute(database: Database, command: Any, actor: Actor) -> Any:
    from corecrm.app.bus import CommandBus

    return await CommandBus(database).execute(
        command, actor, idempotency_key=f"12.1-12-{uuid.uuid4()}"
    )


def _row(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[Any, ...] | None:
    row = owner.execute(
        "select notice_text, retention_days, pbx_host, pbx_port, pbx_app, pbx_username,"
        " pbx_password_file, keep_copy_on_pbx from app.telephony_config where tenant_id = %s",
        (tenant_id,),
    ).fetchone()
    return None if row is None else tuple(row)


def _journal(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in owner.execute(
            "select outcome, params from app.action_log"
            " where tenant_id = %s and command = %s order by id",
            (tenant_id, COMMAND),
        ).fetchall()
    ]


def _lay_row(
    owner: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    pbx: bool,
    keep: bool = False,
) -> None:
    """Строка телефонии владельцем — для узлов двери, которым команда не предмет."""
    slug = _slug(owner, tenant_id)
    if pbx:
        owner.execute(
            "insert into app.telephony_config (tenant_id, notice_text, retention_days, pbx_host,"
            " pbx_port, pbx_app, pbx_username, pbx_password_file, keep_copy_on_pbx)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                tenant_id,
                NOTICE,
                RETENTION,
                PBX_HOST,
                PBX_PORT,
                PBX_APP,
                PBX_USER,
                f"{SECRETS_DIR}/{slug}",
                keep,
            ),
        )
    else:
        owner.execute(
            "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
            " values (%s, %s, %s)",
            (tenant_id, NOTICE, RETENTION),
        )


async def _door(database: Database) -> dict[uuid.UUID, tuple[Any, ...]]:
    """Дверь ТЕМ путём, каким её зовёт процесс: транзакция нулевого тенанта, без GUC-а контура."""
    actor = Actor(
        kind="system", id=UserId(uuid.uuid4()), tenant=TenantId(NO_TENANT), capabilities=frozenset()
    )
    async with database.unit_of_work(actor) as uow:
        cursor = await uow.execute(f"select {', '.join(DOOR_COLUMNS)} from {DOOR}()")
        rows = await cursor.fetchall()
    return {uuid.UUID(str(row[0])): tuple(row[1:]) for row in rows}


# ---------------------------------------------------------------------------
# Дверь app.telephony_list()
# ---------------------------------------------------------------------------


async def test_the_door_names_a_contour_with_a_pbx_and_not_one_without(
    database: Database,
    contour: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Тенант с АТС назван со всеми полями конфигурации, тенант без АТС — нет.

    Без двери процесс без тенанта видел бы ноль строк и «работал» с пустым результатом — тот
    самый тихий отказ, ради которого ``D-09-28`` и записан. Тенант со строкой телефонии без АТС
    (текст уведомления и срок хранения — есть, адреса — нет) — законное состояние: запись звонков
    у него не включена, и сокет к нему процессу поднимать некуда.
    """
    _lay_row(owner, contour.tenant_id, pbx=True, keep=True)
    _lay_row(owner, neighbour.tenant_id, pbx=False)

    listed = await _door(database)

    assert contour.tenant_id in listed, f"контур с АТС дверь не назвала: {sorted(listed)}"
    assert listed[contour.tenant_id] == (
        PBX_HOST,
        PBX_PORT,
        PBX_APP,
        PBX_USER,
        f"{SECRETS_DIR}/{_slug(owner, contour.tenant_id)}",
        True,
    ), listed[contour.tenant_id]
    assert neighbour.tenant_id not in listed, (
        "дверь назвала контур без АТС: процесс поднял бы сокет на пустой адрес"
    )


async def test_the_door_skips_a_tombstoned_contour(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Надгробие (ревизия ``0047``) дверь отфильтровывает — T-12.1-12-05.

    Строки удалённого контура снимает ``tenant delete``, но между надгробием и снятием (и при
    ручной правке базы) строка телефонии может стоять. Процесс, поднявший сокет к АТС удалённого
    контура, принимал бы его звонки в контур, которого нет.
    """
    _lay_row(owner, contour.tenant_id, pbx=True)
    assert contour.tenant_id in await _door(database), "без надгробия контур не назван — узел слеп"

    owner.execute("update app.tenant set deleted_at = now() where id = %s", (contour.tenant_id,))

    assert contour.tenant_id not in await _door(database), (
        "дверь назвала контур с надгробием: процесс поднял бы сокет к АТС удалённого контура"
    )


async def test_the_transaction_of_no_tenant_reads_nothing_but_the_door(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Транзакция нулевого тенанта физически не читает ничего, кроме объявленной двери.

    Узел держит обе половины: дверь в этой транзакции видит строку контура, а прямой запрос
    к таблице — ноль строк (RLS с таким GUC не отдаёт ничего). Иначе обход RLS жил бы не в
    двери, а в транзакции процесса, и список definer-функций его бы не видел.
    """
    _lay_row(owner, contour.tenant_id, pbx=True)
    actor = Actor(
        kind="system", id=UserId(uuid.uuid4()), tenant=TenantId(NO_TENANT), capabilities=frozenset()
    )
    async with database.unit_of_work(actor) as uow:
        cursor = await uow.execute("select count(*) from app.telephony_config")
        row = await cursor.fetchone()
    assert row is not None and int(row[0]) == 0, (
        f"транзакция нулевого тенанта прочла строки телефонии напрямую: {row}"
    )
    assert contour.tenant_id in await _door(database)


# ---------------------------------------------------------------------------
# Команда tenant.set_telephony
# ---------------------------------------------------------------------------


async def test_the_command_lays_the_row_with_the_pbx_and_the_copy_policy(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Свежий контур (строки телефонии нет): команда кладёт строку целиком одной транзакцией.

    Умолчание политики копии — ``false`` (решение владельца: копия записи на АТС удаляется после
    проверенного присоединения). В журнал действий уходит ПУТЬ к файлу пароля и ни одного
    значения пароля: пароля в команде нет по построению (T-12.1-12-01).
    """
    assert _row(owner, contour.tenant_id) is None, "у свежего контура уже есть строка телефонии"
    path = f"{SECRETS_DIR}/{_slug(owner, contour.tenant_id)}"

    outcome = await _execute(database, _command(contour.tenant_id, pbx=_pbx(path)), _admin(contour))

    assert outcome.outcome == "ok", outcome
    assert _row(owner, contour.tenant_id) == (
        NOTICE,
        RETENTION,
        PBX_HOST,
        PBX_PORT,
        PBX_APP,
        PBX_USER,
        path,
        False,
    )
    journal = _journal(owner, contour.tenant_id)
    assert [item[0] for item in journal] == ["ok"], journal
    params = json.dumps(journal[0][1], ensure_ascii=False)
    assert path in params, f"путь к файлу пароля не попал в журнал действия: {params}"
    assert 'password"' not in params.replace('password_file"', ""), params


async def test_the_command_is_declarative_and_a_section_without_a_pbx_clears_it(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Команда несёт состояние, которым контур ДОЛЖЕН стать: АТС не названа — её у контура нет.

    Форма ``tenant.set_layer``: «что не названо, выключено». Повтор без АТС после команды с АТС
    снимает все пять колонок разом (база иначе и не примет — CHECK «вся или никак»), а политика
    копии берёт названное значение.
    """
    path = f"{SECRETS_DIR}/{_slug(owner, contour.tenant_id)}"
    actor = _admin(contour)
    await _execute(database, _command(contour.tenant_id, pbx=_pbx(path)), actor)

    outcome = await _execute(
        database,
        _command(
            contour.tenant_id,
            notice_text="Звонок записывается",
            retention_days=30,
            keep_copy_on_pbx=True,
        ),
        actor,
    )

    assert outcome.outcome == "ok", outcome
    assert _row(owner, contour.tenant_id) == (
        "Звонок записывается",
        30,
        None,
        None,
        None,
        None,
        None,
        True,
    )


async def test_a_foreign_contour_is_refused_before_any_write(
    database: Database,
    contour: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Чужой контур — объявленный отказ ДО записи (T-12.1-12-03), а не молчаливый отказ RLS."""
    from corecrm.app.bus import CommandRejected
    from corecrm.app.commands.tenant_set_telephony import FOREIGN_CONTOUR

    path = f"{SECRETS_DIR}/{_slug(owner, neighbour.tenant_id)}"
    with pytest.raises(CommandRejected) as refused:
        await _execute(database, _command(neighbour.tenant_id, pbx=_pbx(path)), _admin(contour))

    assert str(refused.value) == FOREIGN_CONTOUR
    assert _row(owner, neighbour.tenant_id) is None
    assert _row(owner, contour.tenant_id) is None


async def test_the_password_file_of_another_contour_is_refused_before_any_write(
    database: Database,
    contour: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Файл пароля — только свой: ``/run/secrets/ari/<слаг ЭТОГО контура>`` (T-12.1-12-01).

    Команда открыта администратору контура по HTTP, а процесс ``ari`` шлёт содержимое файла по
    адресу из той же строки. Путь к файлу соседа рядом со своим адресом выдал бы пароль АТС
    соседа. Отказ — ДО записи: ни строки телефонии, ни строки журнала с исходом ``ok``.
    """
    from corecrm.app.bus import CommandRejected
    from corecrm.app.commands.tenant_set_telephony import pbx_password_path

    mine = pbx_password_path(_slug(owner, contour.tenant_id))
    theirs = pbx_password_path(_slug(owner, neighbour.tenant_id))
    with pytest.raises(CommandRejected) as refused:
        await _execute(database, _command(contour.tenant_id, pbx=_pbx(theirs)), _admin(contour))

    assert mine in str(refused.value), f"отказ не называет свой путь: {refused.value}"
    assert _row(owner, contour.tenant_id) is None
    assert [item[0] for item in _journal(owner, contour.tenant_id)] in ([], ["failed"])


async def test_a_tombstoned_contour_gets_no_pbx(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Надгробие (``0047``): удалённый контур АТС не получает — отказ до записи.

    С ревизии ``0054`` (план ``12.1-23``, ``D-12.1-21``, решение владельца «запрет в базе»)
    первым рубежом отказывает уже транзакция шины: ``app.assert_contour_alive`` на входе, и
    шина отвечает объявленным ``failures.CONTOUR_DELETED_LINE``. Чтение реестра в команде несёт
    предикат надгробия и остаётся вторым рубежом (перепись ``test_tenant_enumerators``): без него
    удалённый контур получил бы АТС, которую дверь всё равно не назовёт.
    """
    from corecrm.app.bus import CommandRejected
    from corecrm.app.failures import CONTOUR_DELETED_LINE

    path = f"{SECRETS_DIR}/{_slug(owner, contour.tenant_id)}"
    owner.execute("update app.tenant set deleted_at = now() where id = %s", (contour.tenant_id,))
    with pytest.raises(CommandRejected) as refused:
        await _execute(database, _command(contour.tenant_id, pbx=_pbx(path)), _admin(contour))

    assert str(refused.value) == CONTOUR_DELETED_LINE
    assert _row(owner, contour.tenant_id) is None


async def test_the_right_is_the_administrators_alone(
    database: Database, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``tenant:telephony`` — только администратору, обеими половинами (``DEFAULT_ROLES``, ревизия).

    Узел смотрит обе половины: декларацию ролей и строки прав контура, который положил онбординг
    из той же декларации; и третью — шина без права отказывает до транзакции.
    """
    from corecrm.app.authz import Forbidden
    from corecrm.app.defaults import capabilities_of
    from corecrm.domain.access import Role, capability

    holders = sorted(role.value for role in Role if capability(RIGHT) in capabilities_of(role))
    assert holders == ["admin"], f"право {RIGHT} у ролей {holders}, ожидался только admin"

    granted = {
        str(row[0])
        for row in owner.execute(
            "select r.code from app.role_capability rc join app.role r"
            " on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and rc.capability = %s",
            (contour.tenant_id, RIGHT),
        ).fetchall()
    }
    assert granted == {"admin"}, granted

    path = f"{SECRETS_DIR}/{_slug(owner, contour.tenant_id)}"
    with pytest.raises(Forbidden):
        await _execute(
            database,
            _command(contour.tenant_id, pbx=_pbx(path)),
            _admin(contour, "client:read"),
        )
    assert _row(owner, contour.tenant_id) is None


def test_the_command_refuses_a_path_outside_the_directory_a_bad_port_and_a_blank_value() -> None:
    """Проверка формы — до шины: ни строки, ни журнала. Тот же рубеж, что держит база вторым."""
    from pydantic import ValidationError

    contour_id = uuid.uuid4()
    for bad in (
        _pbx("/run/secrets/db_app_password"),
        _pbx(f"{SECRETS_DIR}/../db_app_password"),
        _pbx(f"{SECRETS_DIR}/sub/name"),
        _pbx("relative/name"),
        _pbx(f"{SECRETS_DIR}/demo", port=0),
        _pbx(f"{SECRETS_DIR}/demo", port=65536),
        _pbx(f"{SECRETS_DIR}/demo", host="  "),
        _pbx(f"{SECRETS_DIR}/demo", app=""),
        _pbx(f"{SECRETS_DIR}/demo", username=" "),
    ):
        with pytest.raises(ValidationError):
            _command(contour_id, pbx=bad)
    with pytest.raises(ValidationError):
        _command(contour_id, retention_days=0)
    with pytest.raises(ValidationError):
        _command(contour_id, notice_text="   ")


def test_the_command_is_irreversible_for_the_api_surface_and_has_no_agent_way() -> None:
    """Пять решений ``Meta`` по форме ``tenant.set_layer``: поверхность ``api``, право, необратима,
    субъект — контур, ключ обязателен."""
    from corecrm.app.commands.base import Reversibility
    from corecrm.app.commands.tenant_set_telephony import SetTenantTelephony

    meta = SetTenantTelephony.Meta
    assert meta.name == COMMAND
    assert meta.surfaces == frozenset({"api"})
    assert meta.capability == RIGHT
    assert meta.reversibility is Reversibility.IRREVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("tenant", "contour_id")
    assert meta.idempotency == "required"


# ---------------------------------------------------------------------------
# Схема — второй рубеж
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("pbx_password_file", "/run/secrets/db_app_password"),
        ("pbx_password_file", f"{SECRETS_DIR}/../db_app_password"),
        ("pbx_password_file", f"{SECRETS_DIR}/a/b"),
        ("pbx_port", 0),
        ("pbx_port", 65536),
    ],
)
def test_the_base_refuses_a_path_outside_the_directory_and_a_port_outside_tcp(
    contour: Contour, owner: psycopg.Connection[TupleRow], column: str, value: object
) -> None:
    """CHECK держит форму пути и порта даже против ручной правки базы владельцем."""
    _lay_row(owner, contour.tenant_id, pbx=True)
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            f"update app.telephony_config set {column} = %s where tenant_id = %s",
            (value, contour.tenant_id),
        )


@pytest.mark.parametrize("column", ["pbx_host", "pbx_port", "pbx_app", "pbx_username"])
def test_the_base_refuses_half_a_pbx(
    contour: Contour, owner: psycopg.Connection[TupleRow], column: str
) -> None:
    """АТС задаётся вся или никак: строка с адресом без пользователя — не настроенная АТС, а
    сокет, который поднимется с пустым полем и упадёт 401 по кругу."""
    _lay_row(owner, contour.tenant_id, pbx=True)
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            f"update app.telephony_config set {column} = null where tenant_id = %s",
            (contour.tenant_id,),
        )


def test_the_telephony_screen_carries_no_pbx_topology() -> None:
    """Топология АТС теперь в таблице, но на экран «Телефония» не едет.

    До плана это было свойством схемы («таблица их не несёт»); теперь — свойством запроса и
    модели экрана: модель не имеет ни одного поля АТС, запрос не называет ни одной колонки
    ``pbx_*``. Экран открыт правом ``client:read``, то есть каждому менеджеру.
    """
    from corecrm.app.telephony import settings

    fields = set(settings.TelephonySettingsView.model_fields)
    assert not {name for name in fields if "pbx" in name or "password" in name}, fields
    tree = ast.parse(settings.__file__ and open(settings.__file__, encoding="utf-8").read())
    query = next(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "_SETTINGS_SQL"
    )
    assert isinstance(query, ast.Constant) and isinstance(query.value, str)
    assert "pbx" not in query.value and "password" not in query.value, query.value
