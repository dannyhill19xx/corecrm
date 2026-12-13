"""ACCESS-04 и TENANT-06: у агента СВОЯ роль, войти ею нельзя, сосед её ходов не видит.

**Почему узлы спрашивают БАЗУ, а не генератор.** «Агент действует под
собственной идентичностью» — утверждение о состоянии контура, а не о намерении
кода, который контур собирает. Сид до ревизии ``0014`` приписывал агенту роль
``manager``, то есть агент буквально нёс права менеджера, — и обнаружить это
чтением ``generator.py`` было можно, а чтением ``DEFAULT_ROLES`` нельзя: там всё
было правильно. Поэтому предмет узлов — загруженный ПРОДУКТОВОЙ командой контур.

**Роль ``agent`` — четвёртый код, а не переиспользованный ``manager``** (решение
координатора K-1, ревизия ``0014``). Довод: ACCESS-04 требует «собственная
идентичность со СВОИМИ правами»; права агента становятся ДАННЫМИ, и фаза 6
расширит их правкой ``app.role_capability``, а не правкой кода.

**Вход проверяется настоящим входом.** Утверждение «у учётки нет пароля» — это
утверждение о поле, и оно осталось бы верным в контуре, где вход перестал
спрашивать пароль. Узел ходит в ``POST /api/auth/login`` — тем же путём, каким
пойдёт тот, кто попробует войти агентом.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import Role, capability
from corecrm.seed.generator import UserRow
from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_auth
from tests.seed.test_seed_cli import seeded
from tests.seed_identity_support import small_test_dataset

app_role_url = test_auth.app_role_url
client = test_auth.client
ORIGIN = test_auth.ORIGIN

# `seeded` приезжает импортом, а не копией: контур обязан загружаться той же
# командой, которой его загружает человек, иначе узлы описывали бы фикстуру.
__all__ = ["seeded"]

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право хода — единственное, которое агент нёс всю фазу 5.
AGENT_CAPABILITY = capability("agent_run:record")

#: Write-capability, выданные волнами 4 и 5 фазы 6: ревизиями ``0019``/``0020``
#: существующим тенантам и ``app/defaults.py`` — новым.
#:
#: **Под ровно три команды**, применимые под триггером фазы: ``client.add_note``
#: (``note:create``), ``client.update_fields`` (``client:update``) и
#: ``email.draft`` (``email:draft``). Ни ``triage:resolve``, ни
#: ``client:create`` агент не получает: они отклоняются доменом при любом ответе
#: модели, и право на них было бы декоративным — а декоративное право хуже
#: отсутствующего, оно создаёт ложное представление о рубеже.
AGENT_WRITE_CAPABILITIES = frozenset(
    {capability("note:create"), capability("client:update"), capability("email:draft")}
)

#: ``email:send`` — четвёртое write-право и ЕДИНСТВЕННОЕ, выданное затем, чтобы
#: им не пользовались (план ``06-07``, ревизия ``0020``). Тем планом снят
#: СЛУЧАЙНЫЙ рубеж «процесс агента собран без порта почты», и на его место
#: поставлен ОБЪЯВЛЕННЫЙ — ``email.send: deny`` в дефолтной политике тенанта.
#: Объявленный рубеж обязан быть доказуем срывом, а без права снятие ``deny`` не
#: изменило бы ничего: отказ пришёл бы от ``require_capability``, и проба мерила
#: бы не тот рубеж. Стоит отдельной константой, а не в наборе выше, потому что
#: это право ДРУГОГО рода: остальные агент применяет, это — нет.
AGENT_SEND_CAPABILITY = capability("email:send")

#: ``task:create`` — пятое write-право, приехало волной 9 (план ``06-11``,
#: ревизия ``0022``). Стоит отдельной константой, потому что оно ТРЕТЬЕГО рода:
#: остальные агент применяет свободно, ``email:send`` не применяет вовсе, а это
#: применяет УЖЕ выданного — ``task.create`` объявляет ``Meta.authorize``, и
#: актору-агенту разрешена только задача со ссылкой на факт (P6-21). Право в
#: наборе ЕСТЬ, а сужение живёт в декларации команды: набор прав отвечает
#: «может ли», декларация — «может ли ТАК».
#:
#: ``task:close`` агенту НЕ выдаётся: он задачи ставит, а «сделано» говорит тот,
#: кто делал. Отсутствие проверяется поимённо ниже.
AGENT_TASK_CAPABILITY = capability("task:create")

#: ``digest:send`` — приехало волной 10 (план ``06-14``, ревизия ``0025``) и
#: стоит отдельной константой, потому что оно ЧЕТВЁРТОГО рода: это не действие
#: по домену вовсе, а СЛУЖЕБНЫЙ КАНАЛ, которым агент ОТЧИТЫВАЕТСЯ перед
#: человеком (AUDIT-11). Второе право набора, которого нет ни у одной роли
#: людей, — первое ``agent_run:record``. Оба одного класса: не привилегии НАД
#: человеком, а поверхности, которыми человек не пользуется.
#:
#: Роли людей его НЕ получают, и это решение: расписание дайджеста — конфиг
#: поставки, а не пульт (правило A-09 фазы 3), экрана «разослать сейчас» нет и
#: не планируется, и право у роли людей выглядело бы рубежом, ничего не
#: ограничивая. Отсутствие проверяется поимённо ниже.
AGENT_DIGEST_CAPABILITY = capability("digest:send")

#: ``document:update`` — шестое write-право, приехало планом ``08-08`` (ревизия
#: ``0030``). Стоит отдельной константой, потому что оно ПЯТОГО рода: у него
#: рубеж держат не права и не политика, а ПРОВЕНАНС — команда
#: ``document.set_field`` не принимает значения без ссылки на фрагмент
#: источника, и не принимает ВАЛИДАТОРОМ МОДЕЛИ, то есть и в tool-схеме тоже
#: (``D-18``). Модель физически не может предложить факт без источника.
#:
#: Право НЕ сведено к ``client:update``: то открывает правку РЕКВИЗИТОВ
#: карточки, а извлечение поля из договора реквизитов не трогает вовсе, и
#: общее право сделало бы «разрешить агенту читать договоры» неотличимым от
#: «разрешить переписывать ИНН».
#:
#: ``document:create`` агенту НЕ выдаётся, и разница названа: там право было бы
#: декоративным (``surfaces = {"api"}``, байты приносит ЧЕЛОВЕК), здесь —
#: несущим. Отсутствие проверяется поимённо ниже.
AGENT_FIELD_CAPABILITY = capability("document:update")

#: ``deal:move_stage`` — седьмое write-право, приехало планом ``10-10`` (ревизия
#: ``0036``). Того же ПЯТОГО рода, что ``document:update``: рубеж держит
#: ПРОВЕНАНС — ``deal.move_stage`` не принимает переноса без ссылки на
#: наблюдённый фрагмент истории клиента, валидатором модели и в tool-схеме
#: (DEAL-05). Право выдано затем, чтобы строка ``deal.move_stage: deny``
#: дефолтной политики была доказуема срывом: без права отказ приходил бы от
#: ``require_capability``, и проба мерила бы не тот рубеж.
#:
#: ``deal:create`` и ``deal:update`` агенту НЕ выдаются: поверхности ``agent``
#: у обеих команд нет (P10-12), право было бы декоративным. Отсутствие
#: проверяется поимённо ниже.
AGENT_MOVE_CAPABILITY = capability("deal:move_stage")

#: ``task:move`` — восьмое write-право, приехало планом ``12.2-01`` (ревизия ``0055``).
#: Того же рода, что ``deal:move_stage``: выдано затем, чтобы строка политики
#: ``task.move_stage`` была доказуема срывом. Рубеж «агент переносит только открытую задачу
#: между РАБОЧИМИ этапами» держит команда (план ``12.2-07``), а не отсутствие права;
#: ``task:close`` агенту по-прежнему НЕ выдаётся (проверяется поимённо ниже).
AGENT_TASK_MOVE_CAPABILITY = capability("task:move")

#: Полный набор прав роли ``agent`` после плана ``12.2-01``: десять.
AGENT_CAPABILITIES = (
    frozenset(
        {
            AGENT_CAPABILITY,
            AGENT_SEND_CAPABILITY,
            AGENT_TASK_CAPABILITY,
            AGENT_DIGEST_CAPABILITY,
            AGENT_FIELD_CAPABILITY,
            AGENT_MOVE_CAPABILITY,
            AGENT_TASK_MOVE_CAPABILITY,
        }
    )
    | AGENT_WRITE_CAPABILITIES
)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца схем — им узлы СМОТРЯТ состояние контура."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, app_role: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ — единственное, на котором RLS действует.

    Владельцем узел изоляции доказывался бы вакуумно: в тестовом кластере
    владелец — суперпользователь, и ``force row level security`` его не
    останавливает. Не autocommit: тенант ставится ``set_config(..., true)``,
    который живёт ровно до конца транзакции.
    """
    password = f"agent{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


def _set_tenant(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Транзакционный tenant-GUC — та же форма ``set_config(..., true)``, что в uow."""
    conn.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))


def _agent_account() -> UserRow:
    """Служебная учётка агента в наборе сида: единственная без пароля.

    Набор — ТОТ ЖЕ, что кладёт ``seeded`` (тестовый мастер-сид, критерий 17):
    идентификатор учётки производен от мастер-сида, и набор по умолчанию
    назвал бы учётку, которой в контуре узла нет.
    """
    without_password = [row for row in small_test_dataset().users if row.password is None]
    assert len(without_password) == 1, (
        "в наборе сида ровно одна учётка без пароля — служебная учётка агента; "
        f"найдено {len(without_password)}"
    )
    return without_password[0]


# ---------------------------------------------------------------------------
# ACCESS-04: своя роль, свои права, ни одному человеку не выдана
# ---------------------------------------------------------------------------


def test_the_agent_carries_its_own_role_and_not_the_managers(
    seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Учётка агента ссылается на роль с кодом ``agent`` (ACCESS-04).

    Это тот самый узел, который до ревизии 0014 был бы красным: сид приписывал
    агенту ``role_ids["manager"]``, и «у агента свои права» опровергалось одним
    запросом. Проверяется контур, а не генератор.
    """
    row = owner.execute(
        "select r.code, u.password_hash is null, u.is_active"
        "  from app.app_user as u"
        "  join app.role as r on r.tenant_id = u.tenant_id and r.id = u.role_id"
        " where u.tenant_id = %s and u.id = %s",
        (seeded, _agent_account().id),
    ).fetchone()
    assert row is not None, "учётка агента не доехала до контура"
    assert row == ("agent", True, False), (
        f"агент обязан ходить своей ролью, без пароля и неактивной учёткой: получено {row}"
    )


def test_the_contour_carries_four_roles_and_the_fourth_is_the_agent(
    seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """``select code from app.role`` даёт четыре строки на тенант.

    Четвёртая — не «роль заказчика» (те живут в его слое), а роль АКТОРА
    продукта. Множество сравнивается точное: роль, приехавшая мимо
    ``DEFAULT_ROLES``, обязана всплыть здесь, а не у заказчика.
    """
    codes = {
        row[0]
        for row in owner.execute(
            "select code from app.role where tenant_id = %s", (seeded,)
        ).fetchall()
    }
    assert codes == {"admin", "head", "manager", "agent"}


def _granted_to_the_agent(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> set[str]:
    """Права роли ``agent`` В КОНТУРЕ — прочитанные из ``app.role_capability``."""
    return {
        row[0]
        for row in conn.execute(
            "select rc.capability"
            "  from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = 'agent'",
            (tenant_id,),
        ).fetchall()
    }


def test_the_agent_role_carries_exactly_seven_capabilities_and_five_of_them_write(
    seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Восемь capability, шесть write — в ПОДНЯТОМ контуре (T-05-01-01).

    Множество сравнивается ТОЧНОЕ: право, добавленное «за компанию», роняет узел
    ИМЕНЕМ. Эскалация привилегий через данные выглядит именно так — не как новая
    роль, а как лишняя строка в ``app.role_capability``.

    Отдельно утверждается, что права менеджера агенту не достались ЦЕЛИКОМ:
    пересечение непусто (``note:create``, ``client:update``, ``email:draft`` и
    ``email:send`` есть у обоих — это и есть выданное), а разность в пользу
    менеджера не пуста тем более: ``client:create``, ``triage:resolve`` и
    ``action:revert`` остаются человеческими.

    **``email:send`` в наборе — НЕ описка**, и узел это называет: право выдано
    планом ``06-07`` затем, чтобы отправку удерживала СТРОКА политики, а не
    отсутствие права, — иначе объявленный рубеж был бы недоказуем срывом.
    """
    granted = _granted_to_the_agent(owner, seeded)
    assert granted == {str(item) for item in AGENT_CAPABILITIES}, (
        f"права агента в контуре: {sorted(granted)}"
    )

    of_manager = {str(item) for item in capabilities_of(Role.MANAGER)}
    assert not granted >= of_manager, "агент получил ВЕСЬ набор менеджера — граница стёрта"
    assert "action:revert" not in granted, (
        "агент получил право отката: его ходы откатывает человек, а не он сам"
    )
    assert "client:create" not in granted and "triage:resolve" not in granted, (
        "выдано право на команду, неприменимую под триггером фазы, — декоративное "
        "право хуже отсутствующего: оно создаёт ложное представление о рубеже"
    )
    assert str(AGENT_SEND_CAPABILITY) in granted, (
        "у агента нет email:send — снятие email.send: deny из дефолтной политики "
        "перестало бы что-либо менять, и объявленный рубеж стал бы недоказуем срывом"
    )
    assert "task:close" not in granted, (
        "агент получил право закрывать задачи: он их СТАВИТ, а «сделано» говорит "
        "тот, кто делал, — это не декоративное право, а вредное"
    )
    assert str(AGENT_DIGEST_CAPABILITY) in granted, (
        "у агента нет digest:send — дайджест AUDIT-11 не уйдёт, и не уйдёт МОЛЧА: "
        "отправка идёт из цикла процесса, а цикл на отказе не падает"
    )
    assert str(AGENT_DIGEST_CAPABILITY) not in of_manager, (
        "право рассылать дайджест досталось человеку: расписание — конфиг, а не "
        "кнопка, и экрана «разослать сейчас» нет"
    )
    assert str(AGENT_FIELD_CAPABILITY) in granted, (
        "у агента нет document:update — ход откажет за отсутствием ПРАВА, а не за "
        "порогом ПОЛИТИКИ, и рубеж DEFAULT_POLICY_RULES станет недоказуем срывом"
    )
    assert str(AGENT_FIELD_CAPABILITY) in of_manager, (
        "право записи извлечённого поля не досталось человеку: тогда «у агента нет "
        "ничего, чего нет у человека» перестало бы держаться третьей оговоркой"
    )
    assert "document:create" not in granted, (
        "агенту выдано право ЗАГРУЗИТЬ файл: у него нет байтов, и поверхности agent "
        "у document.attach нет вовсе — право было бы декоративным"
    )
    assert str(AGENT_MOVE_CAPABILITY) in granted, (
        "у агента нет deal:move_stage — перенос откажет за отсутствием ПРАВА, а не за "
        "порогом ПОЛИТИКИ, и строка deal.move_stage: deny станет недоказуема срывом"
    )
    assert str(AGENT_MOVE_CAPABILITY) in of_manager, (
        "право переноса не досталось человеку: «у агента нет ничего, чего нет у "
        "человека» перестало бы держаться"
    )
    assert "deal:create" not in granted and "deal:update" not in granted, (
        "агенту выдано право завести или переписать сделку: у обеих команд нет "
        "поверхности agent (P10-12) — право было бы декоративным"
    )


def test_the_write_capabilities_of_the_agent_are_visible_under_the_application_role(
    seeded: uuid.UUID, app_conn: psycopg.Connection[TupleRow]
) -> None:
    """Права видны ТОЙ ролью, которой их читает продукт, — и под RLS.

    Владелец схем политики обходит, поэтому узел выше отвечает на «права
    доехали», но не на «продукт их увидит». Прикладная роль имеет на
    ``app.role_capability`` только ``select`` (ревизия ``0002``) — значит она
    читает и не может дописать: право выдаётся МИГРАЦИЕЙ, а не приложением.
    """
    _set_tenant(app_conn, seeded)
    granted = _granted_to_the_agent(app_conn, seeded)
    assert AGENT_WRITE_CAPABILITIES <= {capability(item) for item in granted}, (
        f"под ролью приложения права агента выглядят так: {sorted(granted)} — "
        f"обе write-capability обязаны быть видны"
    )


def test_the_agent_role_is_granted_to_no_person(
    seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Роль ``agent`` не выдана ни одному человеку (T-05-01-02).

    Человек опознаётся по наличию пароля: учётка с ``password_hash IS NOT NULL``
    — это та, которой можно войти. Проверка идёт по ВСЕЙ базе, а не по одному
    контуру: «человек с ролью агента» опасен в любом тенанте.

    Вторая половина узла — непустота пробы: без неё утверждение «ноль» было бы
    зелёным и в базе, где роли ``agent`` нет вовсе.
    """
    people = owner.execute(
        "select count(*)"
        "  from app.app_user as u"
        "  join app.role as r on r.tenant_id = u.tenant_id and r.id = u.role_id"
        " where r.code = 'agent' and u.password_hash is not null"
    ).fetchone()
    assert people is not None and people[0] == 0, "роль агента выдана учётке, которой можно войти"

    holders = owner.execute(
        "select count(*)"
        "  from app.app_user as u"
        "  join app.role as r on r.tenant_id = u.tenant_id and r.id = u.role_id"
        " where r.code = 'agent'"
    ).fetchone()
    assert holders is not None and holders[0] >= 1, "проба вакуумна: роль агента никто не несёт"


async def test_the_agent_account_cannot_log_in(
    client: AsyncClient, seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Учёткой агента не входят — и это проверяется продуктовым входом.

    Пароля у учётки нет, вход подставляет фиктивный хеш и не сходится ни с чем;
    вдобавок учётка неактивна. Оба рубежа независимы, и узел не различает,
    который сработал: он утверждает наблюдаемое — отказ.
    """
    account = _agent_account()
    response = await client.post(
        "/api/auth/login",
        json={"email": account.email, "password": "любой-пароль-не-подойдёт"},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 401


def test_the_default_capabilities_of_the_agent_are_exactly_seven() -> None:
    """Источник правды о правах агента — ``DEFAULT_ROLES``, и в нём восемь строк.

    Узел дублирует запрос к контуру НАМЕРЕННО и не является его копией: контур
    проверяет, что права доехали, а этот — что их неоткуда взять больше. Новый
    тенант получает права отсюда, и лишняя строка здесь стала бы лишней строкой
    у каждого будущего заказчика.

    **Обе половины нужны порознь, и это Pitfall 8.** Правка только этого набора
    оставила бы СУЩЕСТВУЮЩИЕ контуры без прав (сид уже отработал, роли созданы);
    правка только ревизий ``0019``/``0020``/``0022``/``0025`` оставила бы без прав актора ПРОЦЕССА
    агента — он строит их из ``DEFAULT_ROLES`` в коде (``cli.py``, ``loop.py``),
    а не читает из базы.

    **Обе ветки отказа ведут в ЗАКРЫТУЮ сторону, и это проверено порознь.** Нет
    миграции политики ⇒ у тенанта нет строки ⇒ ``deny`` первым рубежом
    fail-closed; нет правки ``DEFAULT_ROLES`` ⇒ ``Forbidden``. Ни один из двух
    отказов не открывает отправку писем (``tests/integration/test_email_draft.py``).
    """
    assert capabilities_of(Role.AGENT) == AGENT_CAPABILITIES


# ---------------------------------------------------------------------------
# TENANT-06: ход агента принадлежит тенанту
# ---------------------------------------------------------------------------


def test_a_run_of_the_neighbour_is_invisible_under_the_tenant_policy(
    app_conn: psycopg.Connection[TupleRow],
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Ход тенанта B невидим под GUC тенанта A — и симметрично (T-05-01-03).

    Обе стороны проверяются намеренно: политика, поставленная с ошибкой в одну
    сторону, дала бы зелёный узел, смотрящий только в другую. Непустота пробы
    утверждается владельцем — иначе «ноль строк» означало бы «строк нет вовсе».
    """
    pair = (uuid.uuid4(), uuid.uuid4())
    for tenant_id in pair:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"i-{tenant_id.hex[:12]}", "Контур изоляции ходов"),
        )
        owner.execute(
            "insert into app.agent_run (id, tenant_id, trigger_event_id, actor_id)"
            " values (%s, %s, %s, %s)",
            (uuid.uuid4(), tenant_id, uuid.uuid4(), uuid.uuid4()),
        )
    try:
        planted = owner.execute(
            "select count(*) from app.agent_run where tenant_id = any(%s)", (list(pair),)
        ).fetchone()
        assert planted is not None and planted[0] == 2, "проба не легла — узел был бы вакуумным"

        for mine, neighbour in (pair, pair[::-1]):
            _set_tenant(app_conn, mine)
            visible = app_conn.execute(
                "select count(*) from app.agent_run where tenant_id = %s", (neighbour,)
            ).fetchone()
            assert visible is not None and visible[0] == 0, (
                "ход соседнего тенанта виден под GUC своего"
            )
            own = app_conn.execute(
                "select count(*) from app.agent_run where tenant_id = %s", (mine,)
            ).fetchone()
            assert own is not None and own[0] == 1, "свой ход не виден — политика fail-closed"
            app_conn.rollback()
    finally:
        for tenant_id in pair:
            owner.execute("delete from app.agent_run where tenant_id = %s", (tenant_id,))
            owner.execute("delete from app.tenant where id = %s", (tenant_id,))
