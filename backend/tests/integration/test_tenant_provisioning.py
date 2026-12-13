"""TENANT-05 / OPS-06: заведение контура аудируемо и исполнимо, не расширив ни одного права.

План ``11-04``, решение 7 владельца (``11-CONTEXT.md``). Ревизия ``0042`` несёт два
предмета, и узлы модуля стоят на обоих.

**Первый — аудит операций над контуром.** До ревизии ``app.tenant`` стояла в
``NOT_AUDITED`` (``tests/boundary/test_db_guards.py``) с доводом «Аудит операций над
контуром — отдельное требование OPS-06 фазы 11», то есть запись сама назвала эту
фазу владельцем срока. Освобождение снято, ``zz_audit`` навешен тем же способом,
что на доменные таблицы (ревизия ``0004``). Узел аудита стоит на ДВУХ половинах, и
вторая обязательна: строка, рождённая внутри действия, несёт ``action_id`` этого
действия, а строка, рождённая мимо действия, — пустой. Без второй половины
утверждение «заведение контура попадает в аудит с владельцем» было бы зелено и у
триггера, который пишет ``null`` всегда.

**Второй — дверь провижининга ролей.** Прикладной роли ``insert`` на ``app.role`` и
``app.role_capability`` не выдан и выдаваться не должен: выдать себе право не должно
быть технически возможно. Новый контур без ролей нерабочий, поэтому роли кладёт
объявленная ``SECURITY DEFINER``-дверь — ровно один раз на контур и только на
СВОЁМ тенанте сессии. Состава прав дверь не решает: он приезжает аргументом.

**Под какой ролью идут узлы.** Вставка строки реестра и вызов двери — под
ПРИКЛАДНОЙ ролью: это и есть продуктовый путь (политика ``app.tenant`` объявлена
``for all`` с ``with check`` по ``app.tenant_id``, грант — ``insert``), и
владелец тестового кластера, будучи суперпользователем, прошёл бы любую проверку
RLS при снятых политиках. Образы ``audit.change_log`` узлы задачи 1 читают
ВЛАДЕЛЬЦЕМ: их предмет — что триггер пишет, а не кто это видит. Кто видит — свой
узел: с ревизии ``0043`` (план ``11-06``, решение ``D-11-09``) образ строки реестра
несёт тенант самого контура, и его прикладная роль читает этот образ; до неё
образ ложился с ``tenant_id = NULL`` и не был виден никому, кроме владельца.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Final

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm.app.defaults import DEFAULT_ROLES, RoleDefaults
from corecrm.cli import _alembic_config, main, schema_head, schema_revision
from corecrm.domain.access import CAPABILITY_PATTERN, Capability, Role
from corecrm.seed import loader
from tests.conftest import APP_ROLE
from tests.integration import test_auth
from tests.seed_identity_support import (
    TEST_MASTER_SEED,
    TEST_NEIGHBOUR_TENANT_ID,
    TEST_TENANT_ID,
)

pytestmark = [pytest.mark.db]

# Фикстура заимствуется, а не переписывается: второй дом формы разошёлся бы с
# первым молча (урок `D9`, та же строка у `test_channel_poll`).
app_role_url = test_auth.app_role_url

#: Ревизия, ДО которой откатывается узел отката. Имя целиком: идентификаторы
#: ревизий в дереве несут слово, и ``"0041"`` alembic не узнал бы.
BEFORE_PROVISIONING: Final = "0041_channel_poll_success"

#: Имя триггера аудита — то же, что у доменных таблиц (ревизия ``0004``).
AUDIT_TRIGGER: Final = "zz_audit"

#: Реестр тенантов полным именем. ``audit.change_log.table_name`` несёт имя СО
#: СХЕМОЙ (замер ``10-26``): узел, спрашивающий ``'tenant'``, ответил бы «образов
#: ноль» там, где их сколько угодно.
REGISTRY: Final = "app.tenant"

#: Доменная таблица, у которой ``zz_audit`` стоит с ревизии ``0004`` с тем же
#: аргументом ключа (``'id'``). Эталон для узла «навешен тем же способом».
REFERENCE_TABLE: Final = "public.client"

#: Дверь провижининга — имя и сигнатура. Сигнатура нужна ``regprocedure``:
#: без неё каталог не отличил бы перегрузку, заведённую поздней ревизией.
DOOR: Final = "app.provision_default_roles"
DOOR_SIGNATURE: Final = "app.provision_default_roles(uuid, jsonb)"

#: SQLSTATE двух отказов двери. Собственные коды, а не ``restrict_violation``:
#: вызывающий обязан отличать «дверь отказала» от «дверь сработала, заводить было
#: нечего» (возврат ``0``) и от отказа целостности (``23505``), и у этих исходов
#: разная цена на прерванном онбординге. Класс ``TP`` лежит в диапазоне,
#: отданном стандартом реализациям, и PostgreSQL его не занимает.
FOREIGN_CONTOUR: Final = "TP001"
ALREADY_PROVISIONED: Final = "TP002"


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СМОТРЯТ каталог и журнал, а не действуют."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def contour_ids(owner: psycopg.Connection[TupleRow]) -> Iterator[list[uuid.UUID]]:
    """Идентификаторы контуров, заведённых узлом. Убираются владельцем за собой.

    Уборка идёт в порядке ссылок (права → роли → реестр). Строки журнала НЕ
    убираются и не могут: журнал бессрочный (D-15), и узлы опираются на
    идентификатор своей строки, а не на «пусто до прогона».
    """
    created: list[uuid.UUID] = []
    yield created
    for tenant_id in created:
        owner.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        owner.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        owner.execute("delete from app.tenant where id = %s", (tenant_id,))


def _enter_contour(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Тенант-контекст транзакции — ``SET LOCAL`` через ``set_config(..., true)``.

    Плейн ``SET`` прожил бы до конца соединения и утёк бы через пул в чужой
    запрос — ровно тот дефект, против которого написан ``adapters/db/uow.py``.
    """
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_kind', 'system', true)",
        (str(tenant_id),),
    )


def _insert_registry_row(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Строка реестра — продуктовым швом: прикладная роль, GUC в будущий идентификатор."""
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур проверки провижининга"),
    )


def _new_contour(owner: psycopg.Connection[TupleRow], contour_ids: list[uuid.UUID]) -> uuid.UUID:
    """Строка реестра без единой роли — то состояние, в котором дверь и зовут.

    Кладёт владелец: предмет узлов двери — роли, а не рождение строки реестра
    (оно закреплено узлами задачи 1 под прикладной ролью).
    """
    tenant_id = uuid.uuid4()
    contour_ids.append(tenant_id)
    _insert_registry_row(owner, tenant_id)
    return tenant_id


def _spec(roles: Mapping[Role, RoleDefaults]) -> str:
    """Состав ролей аргументом двери — из ``DEFAULT_ROLES`` или его подмножества.

    Это не второй дом состава прав: функция только СЕРИАЛИЗУЕТ то, что ей дали,
    и не знает ни одного кода роли и ни одной capability.
    """
    return json.dumps(
        [
            {
                "code": role.value,
                "display_name": defaults.display_name,
                "capabilities": sorted(defaults.capabilities),
            }
            for role, defaults in roles.items()
        ],
        ensure_ascii=False,
    )


def _call_door(
    app: psycopg.Connection[TupleRow], session_tenant: uuid.UUID, target: uuid.UUID, spec: str
) -> int:
    """Вызов двери под прикладной ролью, в тенант-контексте ``session_tenant``."""
    _enter_contour(app, session_tenant)
    row = app.execute(
        "select app.provision_default_roles(%s, %s::jsonb)", (target, spec)
    ).fetchone()
    assert row is not None
    return int(row[0])


def _attempt(
    app: psycopg.Connection[TupleRow], session_tenant: uuid.UUID, target: uuid.UUID, spec: str
) -> psycopg.Error | int:
    """Вызов двери, ФИКСИРУЕМЫЙ при успехе: отказ возвращается значением, а не бросается.

    Узлам отказа нужно не «исключения не было», а ЧТО дверь сделала, когда не
    отказала: сколько ролей легло и в какой контур. ``pytest.raises`` ответил бы
    на снятый рубеж словами ``DID NOT RAISE`` и унёс бы это число с собой.
    Положенное убирает ``contour_ids`` владельцем.
    """
    try:
        laid = _call_door(app, session_tenant, target, spec)
    except psycopg.Error as refused:
        app.rollback()
        return refused
    app.commit()
    return laid


def _granted(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """``({(code, display_name)}, {(code, capability)})`` ролей контура — владельцем."""
    roles = {
        (str(row[0]), str(row[1]))
        for row in conn.execute(
            "select code, display_name from app.role where tenant_id = %s", (tenant_id,)
        ).fetchall()
    }
    capabilities = {
        (str(row[0]), str(row[1]))
        for row in conn.execute(
            "select r.code, rc.capability from app.role_capability rc"
            "  join app.role r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s",
            (tenant_id,),
        ).fetchall()
    }
    return roles, capabilities


def _expected(
    roles: Mapping[Role, RoleDefaults],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """То же, что :func:`_granted`, но снятое с состава, переданного двери."""
    return (
        {(role.value, defaults.display_name) for role, defaults in roles.items()},
        {
            (role.value, str(cap))
            for role, defaults in roles.items()
            for cap in defaults.capabilities
        },
    )


def _door_routines(conn: psycopg.Connection[TupleRow]) -> tuple[int, set[str]]:
    """``(число функций двери в pg_proc, грантополучатели EXECUTE)`` — из каталога."""
    functions = conn.execute(
        "select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
        " where n.nspname = 'app' and p.proname = 'provision_default_roles'"
    ).fetchone()
    assert functions is not None
    grantees = {
        str(row[0])
        for row in conn.execute(
            "select grantee from information_schema.routine_privileges"
            " where routine_schema = 'app' and routine_name = 'provision_default_roles'"
            "   and privilege_type = 'EXECUTE'"
        ).fetchall()
    }
    return int(functions[0]), grantees


#: Форма литерала capability внутри текста функции: та же, что
#: ``CAPABILITY_PATTERN``, но ищется В ТЕКСТЕ, а не на целой строке. Границы —
#: не буква, не цифра, не подчёркивание и не двоеточие: приведение ``x::uuid``
#: формой capability не является и не должно ею считаться.
_CAPABILITY_IN_TEXT: Final = re.compile(r"(?<![\w:])[a-z_]+:[a-z_]+(?![\w:])")


def _what_the_body_decides(definition: str) -> tuple[list[str], list[str], list[str]]:
    """``(литералы формы capability, токены формы capability, имена ролей)`` в тексте.

    Литералы проверяются ``CAPABILITY_PATTERN`` целиком — ровно тем шаблоном, что
    держит тип и ``CHECK`` в базе. Токены ищутся по всему тексту, включая
    комментарии: capability, «выключенная» в комментарий, сегодня молчит, а
    завтра раскомментируется. Имена ролей — словами, без учёта регистра.
    """
    literals = [
        literal.replace("''", "'") for literal in re.findall(r"'((?:[^']|'')*)'", definition)
    ]
    shaped = [literal for literal in literals if CAPABILITY_PATTERN.fullmatch(literal)]
    tokens = _CAPABILITY_IN_TEXT.findall(definition)
    role_names = [
        role.value
        for role in Role
        if re.search(rf"\b{re.escape(role.value)}\b", definition, re.IGNORECASE)
    ]
    return shaped, tokens, role_names


def _registry_images(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[str, int | None, uuid.UUID | None]]:
    """``(op, action_id, tenant_id)`` образов строки реестра, в порядке записи."""
    return [
        (str(row[0]), None if row[1] is None else int(row[1]), row[2])
        for row in conn.execute(
            "select op, action_id, tenant_id from audit.change_log"
            " where table_name = %s and row_id = %s order by id",
            (REGISTRY, tenant_id),
        ).fetchall()
    ]


def _triggers_of(conn: psycopg.Connection[TupleRow], table: str) -> dict[str, str]:
    """Имя пользовательского триггера таблицы → его определение из каталога."""
    schema, _, name = table.partition(".")
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select t.tgname, pg_get_triggerdef(t.oid)"
            "  from pg_trigger t"
            "  join pg_class c on c.oid = t.tgrelid"
            "  join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = %s and c.relname = %s and not t.tgisinternal",
            (schema, name),
        ).fetchall()
    }


# ---------------------------------------------------------------------------
# Задача 1: аудит операций над контуром
# ---------------------------------------------------------------------------


def test_the_contour_registry_carries_the_audit_trigger(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``zz_audit`` стоит на ``app.tenant`` — и стоит ТЕМ ЖЕ способом, что на доменных.

    «Тем же способом» проверяется сравнением определений из каталога с эталоном
    ``public.client`` (ревизия ``0004``, тот же ключ ``'id'``): AFTER, на все три
    операции, по строке, той же функцией с тем же аргументом. Триггер с другим
    аргументом ключа дал бы ``row_id = NULL`` и образы, невыбираемые по индексу.
    """
    registry = _triggers_of(owner, REGISTRY)
    assert AUDIT_TRIGGER in registry, (
        f"у {REGISTRY} нет триггера {AUDIT_TRIGGER}: заведение, переименование и снятие "
        f"контура не оставляют образов «было → стало». Пользовательские триггеры таблицы: "
        f"{sorted(registry)}"
    )
    reference = _triggers_of(owner, REFERENCE_TABLE)[AUDIT_TRIGGER]
    assert registry[AUDIT_TRIGGER].replace(REGISTRY, "<t>") == reference.replace(
        REFERENCE_TABLE, "<t>"
    ), (
        f"{AUDIT_TRIGGER} на {REGISTRY} навешен не так, как на доменных таблицах:\n"
        f"  {registry[AUDIT_TRIGGER]}\n  эталон {reference}"
    )


def test_a_contour_row_born_inside_an_action_is_audited_with_that_action(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Половина (а): строка реестра, вставленная ВНУТРИ действия, несёт его ``action_id``.

    Действие открыто ``app.begin_action`` в той же транзакции, что и вставка, —
    ровно та форма, которой команда ``tenant.create`` (план ``11-06``) заведёт
    контур. Утверждается РАВЕНСТВО номеру действия, а не «не пусто»: образ,
    привязанный к чужому действию, тоже «не пуст».
    """
    tenant_id = uuid.uuid4()
    contour_ids.append(tenant_id)
    with psycopg.connect(app_role_url) as app:
        _enter_contour(app, tenant_id)
        started = app.execute(
            "select app.begin_action(%s, %s::jsonb, %s, %s, %s, %s)",
            ("tenant.create", "{}", "tenant", str(tenant_id), "irreversible", None),
        ).fetchone()
        assert started is not None
        action_id = int(started[0])
        _insert_registry_row(app, tenant_id)
        app.commit()

    images = _registry_images(owner, tenant_id)
    assert [(op, action) for op, action, _ in images] == [("I", action_id)], (
        f"образы строки реестра, рождённой внутри действия {action_id}: {images}. "
        "Ожидался ровно один образ вставки, привязанный к ЭТОМУ действию"
    )


def test_a_contour_row_born_outside_an_action_is_audited_without_an_owner(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Половина (б): строка реестра, вставленная МИМО действия, несёт ПУСТОЙ ``action_id``.

    **Это ОГРАНИЧЕНИЕ триггера, а не одобрение.** Generic-триггер читает номер
    действия из GUC ``app.action_id``, и вставка, перед которой никто не позвал
    ``app.begin_action``, ложится образом «событие, которого никто не совершал» —
    ровно тот класс, на который наступил ``D-10-37`` (строка воронки, план
    ``11-07`` закрывает его командой). Для реестра закрытие приезжает планом
    ``11-06``: строка тенанта рождается командой ``tenant.create``, а не вставкой
    мимо шины.

    Половина нужна не для полноты. Без неё половина (а) была бы зелена и у
    триггера, который пишет ``null`` всегда, и у узла, который сравнивает не те
    столбцы: различие двух половин — ровно один вызов ``begin_action``.
    """
    tenant_id = uuid.uuid4()
    contour_ids.append(tenant_id)
    with psycopg.connect(app_role_url) as app:
        _enter_contour(app, tenant_id)
        _insert_registry_row(app, tenant_id)
        app.commit()

    images = _registry_images(owner, tenant_id)
    assert [(op, action) for op, action, _ in images] == [("I", None)], (
        f"образы строки реестра, рождённой мимо действия: {images}. Ожидался ровно один "
        "образ вставки с ПУСТЫМ action_id — иначе либо триггера нет, либо номер "
        "действия приезжает не из GUC, и половина (а) ничего не доказывает"
    )


def test_the_audit_image_of_a_contour_row_carries_that_contour_and_the_contour_reads_it(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Образ строки реестра несёт тенант САМОГО контура, и контур его видит (``D-11-09``).

    **Узел перевёрнут решением, а не сюрпризом.** До ревизии ``0043`` он был
    ЗАМЕРОМ: ``audit.log_change`` брал тенант образа из колонки ``tenant_id``
    строки, у реестра её нет, образ ложился с ``tenant_id = NULL``, и политика
    журнала прикладной роли не показывала его никому. Узел закреплял свойство,
    чтобы его исправление было выбором. Выбор сделан планом ``11-06``: триггер
    научен реестру — тенант образа строки ``app.tenant`` берётся из её ``id``, то
    есть из ПРАВЛЕНОЙ строки, а не из GUC. Довод — в докстроке ревизии ``0043``:
    след одного действия (реестр + роли + права) виден контуру целиком.

    Прикладная роль контура видит РОВНО один образ и одну строку журнала: оба
    числа, а не одно — образ без строки журнала или строка без образа означали бы
    след, видимый наполовину.
    """
    tenant_id = uuid.uuid4()
    contour_ids.append(tenant_id)
    with psycopg.connect(app_role_url) as app:
        _enter_contour(app, tenant_id)
        started = app.execute(
            "select app.begin_action(%s, %s::jsonb, %s, %s, %s, %s)",
            ("tenant.create", "{}", "tenant", str(tenant_id), "irreversible", None),
        ).fetchone()
        assert started is not None
        action_id = int(started[0])
        _insert_registry_row(app, tenant_id)
        app.commit()

        _enter_contour(app, tenant_id)
        seen_images = app.execute(
            "select count(*) from audit.change_log where table_name = %s and row_id = %s",
            (REGISTRY, tenant_id),
        ).fetchone()
        seen_actions = app.execute(
            "select count(*) from app.action_log where id = %s", (action_id,)
        ).fetchone()
        app.rollback()

    images = _registry_images(owner, tenant_id)
    assert [(op, action, tenant) for op, action, tenant in images] == [
        ("I", action_id, tenant_id)
    ], (
        f"образ строки реестра: {images}. С ревизии 0043 — один образ с action_id "
        "действия и tenant_id САМОГО контура; пустой tenant_id значит, что решение "
        "D-11-09 откатано"
    )
    assert seen_actions is not None and int(seen_actions[0]) == 1, (
        "строка журнала действий своего контура не видна прикладной роли — узел "
        "сравнивал бы невидимое с невидимым"
    )
    assert seen_images is not None and int(seen_images[0]) == 1, (
        f"прикладная роль контура видит {seen_images} образ(ов) строки реестра, а не "
        "один: след действия виден контуру наполовину (D-11-09)"
    )


def test_a_registry_image_takes_the_tenant_from_the_row_and_not_from_the_session(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Тенант образа реестра — из ПРАВЛЕНОЙ строки, даже когда GUC сессии другой или пуст (WR-70).

    Решение ``D-11-09`` («из строки, а не из GUC») ни один узел не мог покраснеть:
    каждая вставка реестра прикладной ролью идёт при ``GUC = id`` (этого требует
    ``WITH CHECK`` реестра), и тело, читающее GUC, давало те же образы. Здесь GUC и
    строка РАСХОДЯТСЯ — так, как это бывает у обслуживания владельцем (будущее
    переименование контура, уборка):

    1. ``update`` строки контура A в сеансе, где GUC стоит на контуре B, — образ
       обязан нести A, и сессия B его не видит (иначе B читала бы before/after
       чужой строки реестра: slug и имя);
    2. ``delete`` строки владельцем БЕЗ GUC — образ обязан нести ``id`` строки, а
       не ``NULL`` (иначе ``D-11-09`` переоткрыт молча).
    """
    target = _new_contour(owner, contour_ids)
    other = _new_contour(owner, contour_ids)
    with owner.transaction():
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(other),))
        owner.execute(
            "update app.tenant set display_name = %s where id = %s", ("Переименован", target)
        )
    updates = [(op, tenant) for op, _, tenant in _registry_images(owner, target) if op == "U"]
    assert updates == [("U", target)], (
        f"образ правки строки контура A при GUC контура B: {updates} — тенант взят из сессии, "
        "а не из правленой строки"
    )
    with psycopg.connect(app_role_url) as app:
        _enter_contour(app, other)
        seen = app.execute(
            "select count(*) from audit.change_log"
            " where table_name = %s and row_id = %s and op = 'U'",
            (REGISTRY, target),
        ).fetchone()
        app.rollback()
    assert seen == (0,), f"образ строки контура A виден сессии контура B: {seen}"

    gone = _new_contour(owner, contour_ids)
    owner.execute("delete from app.tenant where id = %s", (gone,))
    deletes = [(op, tenant) for op, _, tenant in _registry_images(owner, gone) if op == "D"]
    assert deletes == [("D", gone)], (
        f"образ удаления строки реестра владельцем без GUC: {deletes} — пустой тенант "
        "значит, что D-11-09 переоткрыт"
    )


# ---------------------------------------------------------------------------
# Задача 2: дверь провижининга ролей
# ---------------------------------------------------------------------------


def test_without_the_door_the_app_role_cannot_insert_a_role(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Рубеж, который дверь НЕ ослабляет: прямой ``insert`` в обе таблицы прав — ``42501``.

    «Выдать себе право не должно быть технически возможно» (``bin/corecrm``,
    довод ``cmd_seed``). Узел стоит на двух вещах: живом отказе вставки и
    КАТАЛОГЕ прав — у прикладной роли на обеих таблицах ровно ``SELECT``, как
    выдала ревизия ``0002``. Ревизия ``0042`` не расширила ни одного гранта.
    """
    tenant_id = _new_contour(owner, contour_ids)
    attempts = (
        (
            "app.role",
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (uuid.uuid4(), tenant_id, Role.MANAGER.value, "Менеджер"),
        ),
        (
            "app.role_capability",
            "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)",
            (tenant_id, uuid.uuid4(), "client:read"),
        ),
    )
    with psycopg.connect(app_role_url) as app:
        for table, statement, params in attempts:
            _enter_contour(app, tenant_id)
            with pytest.raises(psycopg.errors.InsufficientPrivilege) as denied:
                app.execute(statement, params)
            assert denied.value.sqlstate == "42501", (table, denied.value.sqlstate)
            app.rollback()

    for table in ("role", "role_capability"):
        privileges = {
            str(row[0])
            for row in owner.execute(
                "select privilege_type from information_schema.role_table_grants"
                " where grantee = %s and table_schema = 'app' and table_name = %s",
                (APP_ROLE, table),
            ).fetchall()
        }
        assert privileges == {"SELECT"}, (
            f"права {APP_ROLE} на app.{table}: {sorted(privileges)} вместо ['SELECT'] — "
            "прикладная роль получила право выдать себе право"
        )


def test_the_door_lays_exactly_the_spec_it_was_given(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Дверь кладёт РОВНО переданный состав и возвращает число заведённых ролей.

    Два контура, два состава: полный ``DEFAULT_ROLES`` и подмножество из одной
    роли. Совпадение второго с переданным — то, чего дверь с зашитым составом не
    выдала бы: она положила бы свой набор независимо от аргумента.
    """
    full = _new_contour(owner, contour_ids)
    reduced = _new_contour(owner, contour_ids)
    subset = {
        Role.MANAGER: RoleDefaults(
            DEFAULT_ROLES[Role.MANAGER].display_name,
            frozenset({Capability("client:read"), Capability("note:create")}),
        )
    }
    with psycopg.connect(app_role_url) as app:
        laid_full = _call_door(app, full, full, _spec(DEFAULT_ROLES))
        app.commit()
        laid_reduced = _call_door(app, reduced, reduced, _spec(subset))
        app.commit()

    assert laid_full == len(DEFAULT_ROLES), (
        f"дверь вернула {laid_full}, ролей в составе {len(DEFAULT_ROLES)}"
    )
    assert _granted(owner, full) == _expected(DEFAULT_ROLES), (
        "роли и права полного контура разошлись с DEFAULT_ROLES"
    )
    assert laid_reduced == 1, f"дверь вернула {laid_reduced} на составе из одной роли"
    assert _granted(owner, reduced) == _expected(subset), (
        f"контур с составом из одной роли получил {_granted(owner, reduced)}"
    )


def test_the_door_refuses_a_tenant_that_is_not_the_session_one(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """GUC тенанта A, аргумент B ⇒ отказ объявленным кодом, ноль строк у обоих.

    Отказ — ``raise`` с собственным SQLSTATE, а не ``return 0``: «дверь
    отказала» и «заводить было нечего» обязаны различаться у вызывающего.
    """
    session_tenant = _new_contour(owner, contour_ids)
    foreign_tenant = _new_contour(owner, contour_ids)
    with psycopg.connect(app_role_url) as app:
        outcome = _attempt(app, session_tenant, foreign_tenant, _spec(DEFAULT_ROLES))

    assert isinstance(outcome, psycopg.Error), (
        f"дверь сработала на ЧУЖОМ контуре: из-под тенанта {session_tenant} положила "
        f"{outcome} ролей и {len(_granted(owner, foreign_tenant)[1])} прав в контур "
        f"{foreign_tenant}"
    )
    assert outcome.sqlstate == FOREIGN_CONTOUR, (
        f"дверь на чужом контуре ответила {outcome.sqlstate}: {outcome}"
    )
    assert "только на своём контуре" in str(outcome), str(outcome)
    for tenant_id in (foreign_tenant, session_tenant):
        assert _granted(owner, tenant_id) == (set(), set()), (
            f"после отказа у контура {tenant_id} появились роли: {_granted(owner, tenant_id)}"
        )


def test_the_door_refuses_without_a_tenant_context(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Без тенант-контекста дверь отказывает, а не сравнивает с пустой строкой.

    ``current_setting('app.tenant_id', true)`` после сброса отдаёт ``''``, а не
    ``NULL`` (замер ``test_guc_after_commit_is_empty_string_so_nullif_is_mandatory``),
    и сравнение ``uuid`` с пустой строкой упало бы ошибкой приведения, а не
    отказом двери. Узел требует ОБЪЯВЛЕННЫЙ код.
    """
    tenant_id = _new_contour(owner, contour_ids)
    with psycopg.connect(app_role_url) as app:
        with pytest.raises(psycopg.Error) as refused:
            app.execute(
                "select app.provision_default_roles(%s, %s::jsonb)",
                (tenant_id, _spec(DEFAULT_ROLES)),
            )
        app.rollback()

    assert refused.value.sqlstate == FOREIGN_CONTOUR, (
        f"дверь без тенант-контекста ответила {refused.value.sqlstate}: {refused.value}"
    )
    assert _granted(owner, tenant_id) == (set(), set())


def test_the_door_works_exactly_once_per_contour(
    app_role_url: str,
    owner: psycopg.Connection[TupleRow],
    contour_ids: list[uuid.UUID],
) -> None:
    """Второй вызов на том же контуре ⇒ отказ, и ни одна строка прав не прибавилась.

    Второй вызов несёт ДРУГОЙ состав — роль администратора поверх уже
    заведённого менеджера. Это и есть угроза ``T-11-04-02`` («дверь дописывает
    права существующему контуру»), и только такой вызов отличает проверку
    «контур уже провижинен» от уникального индекса ``(tenant_id, code)``: повтор
    ТОГО ЖЕ состава упал бы на индексе и без проверки, и узел был бы зелен при
    снятом рубеже.
    """
    tenant_id = _new_contour(owner, contour_ids)
    first = {Role.MANAGER: DEFAULT_ROLES[Role.MANAGER]}
    escalation = {Role.ADMIN: DEFAULT_ROLES[Role.ADMIN]}
    with psycopg.connect(app_role_url) as app:
        assert _call_door(app, tenant_id, tenant_id, _spec(first)) == 1
        app.commit()
        before = _granted(owner, tenant_id)
        outcome = _attempt(app, tenant_id, tenant_id, _spec(escalation))

    after = _granted(owner, tenant_id)
    assert after == before == _expected(first), (
        f"второй вызов двери изменил права контура (вернул {outcome}): было "
        f"{len(before[0])} ролей и {len(before[1])} прав, стало {len(after[0])} ролей "
        f"({sorted(code for code, _ in after[0])}) и {len(after[1])} прав"
    )
    assert isinstance(outcome, psycopg.Error), f"второй вызов двери вернул {outcome}"
    assert outcome.sqlstate == ALREADY_PROVISIONED, (
        f"второй вызов двери ответил {outcome.sqlstate}: {outcome}"
    )
    assert "контур уже провижинен" in str(outcome), str(outcome)


def test_the_door_decides_nothing_about_what_is_granted(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """В теле двери нет ни одного литерала capability и ни одного имени роли.

    Читается ``pg_get_functiondef``, а не файл ревизии: файл ревизии — не
    состояние базы, а инструкция по переходу в него (довод
    ``test_report_activity_kinds.py`` дословно), и функция, переписанная более
    поздней ревизией, оставила бы текст ``0042`` неизменным.

    Второй дом состава прав внутри SQL разошёлся бы с ``DEFAULT_ROLES`` молча
    (``T-11-04-03``). Сканер сначала доказывает, что видеть умеет: на тексте с
    литералом capability и именем роли он обязан найти оба.
    """
    canary = "insert into app.role_capability values (x, 'client:read'); -- manager"
    assert _what_the_body_decides(canary) == (["client:read"], ["client:read"], ["manager"]), (
        "сканер тела двери не видит литерала capability и имени роли — проверка была бы холостой"
    )

    row = owner.execute("select pg_get_functiondef(%s::regprocedure)", (DOOR_SIGNATURE,)).fetchone()
    assert row is not None
    definition = str(row[0])
    assert "insert into app.role" in definition.lower(), (
        "в теле двери нет вставки в app.role — сканируется не та функция"
    )
    shaped, tokens, role_names = _what_the_body_decides(definition)
    assert (shaped, tokens, role_names) == ([], [], []), (
        f"тело {DOOR} решает состав прав: литералы {shaped}, токены {tokens}, "
        f"имена ролей {role_names}. Состав приезжает аргументом p_spec из DEFAULT_ROLES"
    )


# ---------------------------------------------------------------------------
# Задача 3: уборка контура гасит триггер реестра — замер, а не предположение
# ---------------------------------------------------------------------------


def _change_log_watermark(conn: psycopg.Connection[TupleRow]) -> int:
    """Последний номер строки журнала образов — нижняя граница «после», не счёт."""
    row = conn.execute("select coalesce(max(id), 0) from audit.change_log").fetchone()
    assert row is not None
    return int(row[0])


def _registry_images_since(
    conn: psycopg.Connection[TupleRow], watermark: int, contour_ids: list[uuid.UUID]
) -> int:
    """Образы строк реестра ЭТИХ контуров, легшие после ``watermark``.

    По адресам узла, а не по всему журналу (WR-71 ревью фазы 11): прежний счёт
    брал ВСЕ образы ``app.tenant`` кластера, и любая фикстура соседнего процесса
    pytest, кладущая или убирающая контур владельцем, сдвигала его на ±1. Довод
    «у образа реестра ``tenant_id`` пуст» ложен с ревизии ``0043``; фильтр здесь —
    по ``row_id``, то есть по самой строке реестра. ``table_name`` — со схемой
    (замер ``10-26``).
    """
    row = conn.execute(
        "select count(*) from audit.change_log"
        " where table_name = %s and id > %s and row_id = any(%s)",
        (REGISTRY, watermark, contour_ids),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _tenant_present(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> bool:
    """Контур с ВЫВЕДЕННЫМ идентификатором есть в базе (не по слагу: ``D-12-04``, узел C7)."""
    row = conn.execute("select 1 from app.tenant where id = %s", (tenant_id,)).fetchone()
    return row is not None


def _seed(database_url: str, manifest: Path, profile: str) -> int:
    """Та команда, которой контур поднимает администратор (``bin/corecrm seed``).

    С флагом ``--master-seed`` тестовой идентичности (критерий 17, ``D-11-49``).
    """
    return main(
        [
            "--database-url",
            database_url,
            "seed",
            "--profile",
            profile,
            "--master-seed",
            str(TEST_MASTER_SEED),
            "--out-manifest",
            str(manifest),
        ]
    )


def test_the_wipe_scan_finds_the_trigger_of_the_contour_registry(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``audit_triggers_of`` находит ``zz_audit`` реестра в ``pg_trigger`` — без правки списков.

    Замер, а не чтение: ``AUDIT_TRIGGER_TABLES`` — конкатенация двух кортежей, и
    человек, читающий их глазами, ровно так и ошибается. Пара входит в выдачу,
    потому что ``app.tenant`` стоит в ``_WRITE_ORDER`` с первой ревизии, а триггер
    появился ревизией ``0042``; до неё пары не было вовсе.
    """
    found = loader.audit_triggers_of(owner)
    assert (REGISTRY, AUDIT_TRIGGER) in found, (
        f"скан триггеров уборки не видит {REGISTRY}.{AUDIT_TRIGGER}: уборка контура "
        f"писала бы образы удаления реестра без action_id. Найдено: {found}"
    )
    assert REGISTRY not in loader._WIPE_ONLY_WITH_TRIGGERS, (
        f"{REGISTRY} записан в _WIPE_ONLY_WITH_TRIGGERS при том, что стоит в "
        "_WRITE_ORDER: одна таблица в двух списках — два дома одного решения"
    )


@pytest.mark.slow
def test_a_full_seed_cycle_with_a_neighbour_wipe_lays_no_image_of_the_registry(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    tmp_path: Path,
) -> None:
    """Полный цикл ``corecrm seed`` с уборкой соседа не прибавляет ни одного образа реестра.

    Цикл — продуктовыми путями и только ими: загрузка профиля с соседом
    (``isolation``: два контура), смена профиля на ``small`` (команда снимает
    соседа :func:`loader.wipe_tenant`, и это уборка), и уборка оставшегося
    контура тем же :func:`loader.wipe_tenant`. Каждый шаг удаляет и/или
    вставляет строки ``app.tenant``; при погашенном триггере журнал реестра не
    растёт ни на одну строку.

    **Счёт ТОЧНЫЙ, до и после, а не «не больше».** «Не больше» не отличало бы
    уборку, которая гасит триггер, от уборки, у которой триггер погас бы по
    другой причине на части шагов: предмет узла — что образов ноль, и ноль
    утверждается равенством.
    """
    watermark = _change_log_watermark(owner)
    touched: list[uuid.UUID] = []
    try:
        assert _seed(migrated_db, tmp_path / "anchors.isolation.json", "isolation") == 0
        assert _tenant_present(owner, TEST_TENANT_ID) and _tenant_present(
            owner, TEST_NEIGHBOUR_TENANT_ID
        ), "профиль isolation не поднял двух контуров — уборке соседа не с чего начаться"
        touched.extend([TEST_TENANT_ID, TEST_NEIGHBOUR_TENANT_ID])

        assert _seed(migrated_db, tmp_path / "anchors.small.json", "small") == 0
        assert not _tenant_present(owner, TEST_NEIGHBOUR_TENANT_ID), (
            "смена профиля на small не сняла соседа — уборка не исполнилась вовсе"
        )

        removed = loader.wipe_tenant(migrated_db, tenant_id=TEST_TENANT_ID)
        assert removed > 0, "уборка оставшегося контура не удалила ни строки"
    finally:
        # По ВЫВЕДЕННЫМ идентификаторам тестовой идентичности, а не по слагу
        # (критерий 17): загрузка здесь стоит ВНУТРИ ``try``, и на базе, где демо
        # уже лежит, она откатывается на слаге — а уборка «всё со слагом demo»
        # сняла бы настоящий демо-контур.
        for leftover in (TEST_NEIGHBOUR_TENANT_ID, TEST_TENANT_ID):
            loader.wipe_tenant(migrated_db, tenant_id=leftover)

    written = _registry_images_since(owner, watermark, touched)
    assert written == 0, (
        f"полный цикл сида с уборкой соседа дописал {written} образ(ов) строк {REGISTRY} "
        "своих контуров: загрузка или уборка шли с непогашенным zz_audit реестра — "
        "события, которых никто не совершал"
    )


# ---------------------------------------------------------------------------
# Откат: ревизия, оставляющая объект, откатом не является
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_the_rollback_of_the_revision_returns_the_state_of_0041(migrated_db: str) -> None:
    """Контур, откатанный до ``0041``, — контур без триггера на реестре и без двери.

    Проверяется ЗАПРОСОМ к каталогу, а не отсутствием исключения на
    ``downgrade``: ревизия, чей ``downgrade`` оставляет триггер, функцию или
    право ``EXECUTE``, объявляет откат существующим и им не является. Три
    утверждения — три каталога: ``pg_trigger``, ``pg_proc``,
    ``information_schema.routine_privileges``.

    Все утверждения стоят ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_PROVISIONING)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled_triggers = _triggers_of(connection, REGISTRY)
            rolled_functions, rolled_grantees = _door_routines(connection)
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    assert AUDIT_TRIGGER not in rolled_triggers, (
        f"откат 0042 оставил {AUDIT_TRIGGER} на {REGISTRY}: {rolled_triggers}"
    )
    assert rolled_functions == 0, f"откат 0042 оставил дверь {DOOR} ({rolled_functions} шт.)"
    assert rolled_grantees == set(), f"откат 0042 оставил EXECUTE на двери: {rolled_grantees}"

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        restored = _triggers_of(connection, REGISTRY)
        functions, grantees = _door_routines(connection)
    assert AUDIT_TRIGGER in restored, f"повторный upgrade не вернул триггер: {sorted(restored)}"
    assert functions == 1, f"повторный upgrade вернул дверей: {functions}"
    assert APP_ROLE in grantees and "PUBLIC" not in grantees, (
        f"EXECUTE на двери после повторного upgrade: {sorted(grantees)} — обязан быть у "
        f"{APP_ROLE} и не у PUBLIC"
    )
