"""CLIENT-12, шестое поле карточки: передача записи другому ответственному.

Разрыв 1 из ``01-VERIFICATION.md`` со стороны бэкенда. Переназначение — не
правка реквизита: ответственный несёт **видимость** записи (D-17), поэтому у
него отдельная команда, отдельная проверка полномочий и отдельная read-поверхность
«кому можно назначить».

Шесть свойств команды и одно свойство read-поверхности, и ни одно не выводится
из остальных:

1. **Передача внутри своей ветки работает** и оставляет ровно одно действие.
2. **Передавший продолжает видеть запись.** Он предок нового ответственного —
   значит запись не ушла из-под него вместе с правом её вернуть.
3. **Передача откатывается** штатным ``action.revert``, без строчки кода
   компенсации. Этот узел и доказывает, что ограничение поддеревом не
   декоративно: без него ``UPDATE`` отката упёрся бы в RLS.
4. **Обладатель временной выдачи запись забрать не может.** ``app.record_grant``
   даёт срочное чтение, а не постоянное владение.
5. **«Такого человека нет» и «человек не в вашей ветке» отвечают побайтово
   одинаково** — иначе поле выбора становится способом перечислить штат (D-18).
6. **``client.update_fields`` по-прежнему не знает ключа ``responsible_user_id``.**
   Узел существует затем, чтобы попытка «упростить» позже краснела здесь, а не
   обнаруживалась потерей доступа у пользователя.
7. **Список «кому можно назначить» открыт менеджеру** (у которого нет
   ``user:read``) и ограничен его поддеревом.

Плюс седьмой узел команды —
:func:`test_the_new_owner_cannot_revert_the_handover_into_invisibility`. Он про
путь, который сегодня отвечал бы 500: НОВЫЙ ответственный откатывает передачу,
обратный дифф уводит строку из-под его же видимости, и ``with check``
RESTRICTIVE-политики ревизии ``0005`` отвечает ``42501``. Предмет узла — именно
подмена 500 на внятный отказ, поэтому статус утверждается явно.

Всё идёт через настоящее ASGI-приложение и настоящий PostgreSQL: половина
проверяемых свойств живёт в базе (замыкание дерева, RESTRICTIVE-политики,
generic-триггер аудита, обратный дифф), и на моках проверялась бы форма вызова,
а не они.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.security.passwords import hash_password
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL, UPDATE_CLIENTS
from corecrm.api.commands import ERROR_CODE_HEADER
from corecrm.app.commands.action_revert import REVERT_VALUE_REJECTED
from corecrm.app.commands.client_set_responsible import (
    ASSIGNEE_UNKNOWN,
    NOT_YOURS,
    SetClientResponsible,
)
from corecrm.app.custom_fields import UNKNOWN_FIELD
from tests.integration import test_auth, test_bus, test_client_requisites

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send
journal = test_bus.journal

comparable = test_client_requisites.comparable
seed_card = test_client_requisites.seed_card

pytestmark = [pytest.mark.slow, pytest.mark.db]


@dataclass(frozen=True)
class Tree:
    """Два человека, дописанных к контуру ``test_auth``.

    Базовый контур — это ``admin → manager``, то есть ветка длиной два, в
    которой у менеджера нет подчинённых, а «человека вне дерева» нет вовсе.
    Оба узла нужны здесь по существу: без подчинённого у менеджера список «кому
    можно назначить» состоял бы из него одного и не отличал бы «поддерево» от
    «я сам», а без человека вне дерева нечем отличить отказ «не в вашей ветке»
    от отказа «такого человека нет».

    ``deputy`` подчинён МЕНЕДЖЕРУ, а не администратору: так дерево становится
    трёхуровневым (``admin → manager → deputy``), и у менеджера появляется
    собственное непустое поддерево.

    ``stranger`` — корень собственной ветки: он в том же тенанте, но ни в чьём
    поддереве, кроме своего.
    """

    deputy: Person
    stranger: Person


def add_person(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    *,
    label: str,
    role_code: str,
    manager_id: uuid.UUID | None,
) -> Person:
    """Дописать человека в контур так же, как это делает онбординг тенанта.

    Ролью-владельцем и прямым INSERT: приложение не имеет права заводить людей
    мимо своей модели прав, а фикстура — это путь онбординга, а не путь
    пользователя. Замыкание дерева перестроит триггер ``zz_user_subtree_rebuild``
    сам — приложению и тесту сообщать ему нечего.
    """
    person = Person(
        uuid.uuid4(),
        f"{label}-{contour.tenant_id.hex[:8]}@example.test",
        f"правильный-пароль-{label}-6b30",
        role_code,
    )
    role = conn.execute(
        "select id from app.role where tenant_id = %s and code = %s",
        (contour.tenant_id, role_code),
    ).fetchone()
    assert role is not None, f"роль {role_code} не заведена онбордингом"

    conn.execute(
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, role_id, password_hash, manager_id)"
        " values (%s, %s, %s, %s, %s, %s, %s)",
        (
            person.user_id,
            contour.tenant_id,
            person.email,
            f"Человек {label}",
            role[0],
            hash_password(person.password),
            manager_id,
        ),
    )
    return person


@pytest.fixture
def tree(contour: Contour, migrated_db: str) -> Tree:
    """Контур ``admin → manager → deputy`` плюс ``stranger`` вне дерева.

    Уборки нет намеренно: фикстура ``contour`` удаляет ВСЕХ людей тенанта, и
    вторая уборка здесь означала бы второе место, которое обязано знать состав
    контура.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        return Tree(
            deputy=add_person(
                conn,
                contour,
                label="deputy",
                role_code="manager",
                manager_id=contour.manager.user_id,
            ),
            stranger=add_person(
                conn, contour, label="stranger", role_code="manager", manager_id=None
            ),
        )


async def hand_over(http: AsyncClient, card: uuid.UUID, to: uuid.UUID) -> Any:
    """Нажать «Передать запись»."""
    return await send(
        http,
        "client.set_responsible",
        {"client_id": str(card), "responsible_user_id": str(to)},
    )


async def revert(http: AsyncClient, action_id: int) -> Any:
    """Нажать «Откатить». Ключ идемпотентности — как его шлёт браузер."""
    return await http.post(
        f"/api/actions/{action_id}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )


def responsible_of(conn: psycopg.Connection[TupleRow], card: uuid.UUID) -> uuid.UUID:
    row = conn.execute(
        "select responsible_user_id from public.client where id = %s", (card,)
    ).fetchone()
    assert row is not None, "карточка исчезла из таблицы"
    return uuid.UUID(str(row[0]))


# ---------------------------------------------------------------------------
# Передача внутри своей ветки
# ---------------------------------------------------------------------------


async def test_reassigning_inside_the_subtree_changes_the_card(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """Руководитель передаёт свою запись подчинённому — одним действием.

    «Ровно одно действие» здесь несущее: единица отката — действие (D-12), и
    передача, разложенная на две команды, дала бы две кнопки «Откатить» на
    ленте и половинчатое состояние между ними.
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)

    handed = await hand_over(client, card, domain.manager.user_id)
    assert handed.status_code == 200, handed.text
    assert handed.json()["outcome"] == "ok"

    assert responsible_of(owner, card) == domain.manager.user_id

    view = await client.get(f"/api/clients/{card}")
    assert view.status_code == 200, view.text
    assert view.json()["responsible"]["user_id"] == str(domain.manager.user_id)

    actions = journal(owner, domain)
    assert len(actions) == 1, f"передача дала {len(actions)} действий: {actions}"
    assert actions[0][1] == "client.set_responsible"
    assert actions[0][2] == "ok"
    assert actions[0][4] == card, "субъектом действия обязана быть карточка"


async def test_the_new_owner_sees_the_record_and_the_former_one_still_does(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """Передача не отнимает видимость у того, кто её выполнил.

    Это не удобство, а условие обратимости: передавший остаётся предком нового
    ответственного, значит запись остаётся ему видна, значит откат передачи
    вообще достижим. Ограничение поддеревом в шаге 4 обработчика существует
    ровно ради этого утверждения.
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)
    assert (await hand_over(client, card, tree.deputy.user_id)).status_code == 200

    await login(client, tree.deputy)
    assert (await client.get(f"/api/clients/{card}")).status_code == 200

    await login(client, domain.admin)
    assert (await client.get(f"/api/clients/{card}")).status_code == 200


async def test_reassignment_is_revertible(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """Передача откатывается штатным механизмом — без единой строчки компенсации.

    ``REVERSIBLE`` означает «обратный дифф из ``audit.change_log``», и для
    передачи он верен буквально: команда меняет одну колонку, право ``update``
    на ``public.client`` у прикладной роли есть. Узел заодно доказывает, что
    ограничение поддеревом не декоративно: без него откат упёрся бы в RLS и
    вернул бы ``rowcount = 0`` молча.
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)

    handed = await hand_over(client, card, domain.manager.user_id)
    assert handed.status_code == 200, handed.text
    handover_id = handed.json()["action_id"]
    assert responsible_of(owner, card) == domain.manager.user_id

    undone = await revert(client, handover_id)
    assert undone.status_code == 200, undone.text
    assert responsible_of(owner, card) == domain.admin.user_id

    actions = journal(owner, domain)
    assert [row[1] for row in actions] == ["client.set_responsible", "action.revert"]

    marked = owner.execute(
        "select undone_by from app.action_log where id = %s", (handover_id,)
    ).fetchone()
    assert marked is not None and marked[0] == undone.json()["action_id"], (
        "откат не отмечен в журнале откатываемого действия"
    )


# ---------------------------------------------------------------------------
# Границы: временная выдача, неизвестный получатель, чужой ключ
# ---------------------------------------------------------------------------


async def test_a_temporary_grantee_cannot_take_the_record(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """``app.record_grant`` даёт срочное чтение, а не постоянное владение.

    Это рубеж ``T-01-16-01``: без предиката поддерева в шаге 3 обработчика
    любая выдача доступа «на разобраться» конвертировалась бы в переназначение,
    то есть в необратимую передачу записи мимо дерева подчинения.

    **Вторая половина узла — READ-поверхность, и она про другое полномочие**
    (``01-REVIEW § WR-05``). Внешний ``exists`` в ``_ASSIGNABLE_SQL`` отвечает на
    вопрос «а вправе ли спрашивающий назначать вообще»; до этого плана его
    удаление оставляло весь сьют зелёным, то есть свойство держалось ревью, а не
    кодом. Обладатель выдачи — единственный актор, у которого «карточку вижу» и
    «назначать не вправе» расходятся, поэтому проверять полномочие можно только
    на нём.
    """
    card = seed_card(owner, domain, domain.manager.user_id)
    await login(client, domain.admin)

    try:
        granted = await send(
            client,
            "access.grant",
            {
                "subject_id": str(card),
                "grantee_user_id": str(tree.stranger.user_id),
                "valid_to": "2099-01-01T00:00:00+00:00",
                "reason": "разбор обращения клиента",
            },
            key=f"grant-{uuid.uuid4()}",
        )
        assert granted.status_code == 200, granted.text

        await login(client, tree.stranger)
        # Карточку он видит — выдача работает.
        assert (await client.get(f"/api/clients/{card}")).status_code == 200

        refused = await hand_over(client, card, tree.stranger.user_id)
        assert refused.status_code == 400, refused.text
        assert refused.json() == {"detail": NOT_YOURS}
        assert responsible_of(owner, card) == domain.manager.user_id

        # Список назначаемых для обладателя выдачи ПУСТ: временное чтение не даёт
        # права переназначать, а значит и перечня чужих подчинённых. Со снятым
        # внешним `exists` он получил бы своё поддерево — то есть себя, — и узел
        # покраснел бы (проверено срывом, план `02-01`).
        options = await client.get(f"/api/clients/{card}/responsible-options")
        assert options.status_code == 200, options.text
        assert options.json() == [], options.text
    finally:
        # `app.record_grant` не входит в `wipe_domain`: DELETE на неё прикладной
        # роли не выдан вовсе, и убрать строку может только владелец.
        owner.execute("delete from app.record_grant where tenant_id = %s", (domain.tenant_id,))


async def test_a_grantee_cannot_take_the_record_by_reverting_a_past_handover(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """``01-REVIEW § CR-01`` шаг за шагом: «Откатить» — не обход модели прав.

    Узел воспроизводит эксплойт целиком, а не его форму. Обладателю временной
    выдачи достаточно, чтобы у прошлой передачи в ``before`` лежал человек **из
    его поддерева**: обратный дифф вернёт запись туда, и выдача, которая
    кончится, превратится во владение, которое не кончится.

    Постановка держится на одной особенности дерева ``admin → manager →
    deputy``: администратор — предок обоих, поэтому передачу ``deputy → admin``
    выполнить может, а менеджер после неё запись **перестаёт видеть** (он не
    предок администратора). Это утверждается прямо, до выдачи: иначе узел
    прошёл бы потому, что эксплойт недостижим, а не потому, что он закрыт.

    Отказ обязан совпасть с отказом прямого пути **побайтово** — и это не
    украшение, а содержание принципа «права нужны те же». Разный ответ означал
    бы, что откат знает про запись что-то, чего не знает передача.
    """
    card = seed_card(owner, domain, tree.deputy.user_id)

    try:
        # 1. Прошлая передача. `before` = `deputy` — человек из поддерева
        #    менеджера, то есть ровно то, что делает откат путём к владению.
        await login(client, domain.admin)
        handed = await hand_over(client, card, domain.admin.user_id)
        assert handed.status_code == 200, handed.text
        handover_id = handed.json()["action_id"]
        assert responsible_of(owner, card) == domain.admin.user_id

        # 2. До выдачи менеджер записи НЕ ВИДИТ: он не предок администратора.
        await login(client, domain.manager)
        assert (await client.get(f"/api/clients/{card}")).status_code == 404

        # 3. Временная выдача — единственная причина, по которой он её увидит.
        await login(client, domain.admin)
        granted = await send(
            client,
            "access.grant",
            {
                "subject_id": str(card),
                "grantee_user_id": str(domain.manager.user_id),
                "valid_to": "2099-01-01T00:00:00+00:00",
                "reason": "разбор обращения клиента",
            },
            key=f"grant-{uuid.uuid4()}",
        )
        assert granted.status_code == 200, granted.text

        await login(client, domain.manager)
        assert (await client.get(f"/api/clients/{card}")).status_code == 200

        # 4. Лента отдаёт ему номер прошлой передачи и её обратимость — то
        #    есть кнопка «Откатить» ему нарисуется. Без этой строки узел
        #    доказывал бы закрытость двери, к которой нет коридора.
        feed = await client.get(f"/api/clients/{card}/history")
        assert feed.status_code == 200, feed.text
        offered = [item for item in feed.json()["items"] if item["action_id"] == handover_id]
        assert offered, feed.text
        assert offered[0]["reversibility"] == "reversible", offered[0]
        assert offered[0]["undone_by_action_id"] is None, offered[0]

        # 5. Прямой путь ему закрыт — это работало и до плана `01-23`.
        forward = await hand_over(client, card, tree.deputy.user_id)
        assert forward.status_code == 400, forward.text
        assert forward.json() == {"detail": NOT_YOURS}

        # 6. …и обратный отвечает ТЕМ ЖЕ. Побайтово: статус, заголовки, тело.
        refused = await revert(client, handover_id)
        assert refused.status_code == 400, refused.text
        assert refused.json() == {"detail": NOT_YOURS}
        assert refused.headers[ERROR_CODE_HEADER] == "rejected"
        assert comparable(refused) == comparable(forward)

        # 7. Строка не сдвинулась, и действие не помечено откатанным.
        assert responsible_of(owner, card) == domain.admin.user_id
        marked = owner.execute(
            "select undone_by from app.action_log where id = %s", (handover_id,)
        ).fetchone()
        assert marked is not None and marked[0] is None, marked

        # 8. Отказ никого не называет — тот же рубеж, что у
        #    `test_an_unknown_and_an_outside_person_are_indistinguishable`.
        for person in (tree.deputy, domain.manager):
            assert str(person.user_id) not in refused.text
            assert person.email not in refused.text
    finally:
        # `app.record_grant` не входит в `wipe_domain`: DELETE на неё прикладной
        # роли не выдан вовсе, и убрать строку может только владелец.
        owner.execute("delete from app.record_grant where tenant_id = %s", (domain.tenant_id,))


async def test_an_unknown_and_an_outside_person_are_indistinguishable(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """Случайный UUID и реальный человек вне поддерева отвечают побайтово одинаково.

    Сравниваются не «оба 400», а объекты целиком: статус, набор заголовков и
    тело. Разный ответ превратил бы поле выбора ответственного в способ
    перечислить штат контура, не увидев ни одной карточки (D-18, ``T-01-16-05``).
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)

    nobody = await hand_over(client, card, uuid.uuid4())
    outside = await hand_over(client, card, tree.stranger.user_id)

    assert outside.status_code == 400, outside.text
    assert comparable(outside) == comparable(nobody)
    assert outside.json() == {"detail": ASSIGNEE_UNKNOWN}

    # Ни имени, ни идентификатора человека вне ветки — ни в одном из двух.
    for response in (nobody, outside):
        assert str(tree.stranger.user_id) not in response.text
        assert tree.stranger.email not in response.text

    assert responsible_of(owner, card) == domain.admin.user_id


async def test_update_fields_still_refuses_the_responsible_key(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """``responsible_user_id`` остаётся вне ``CORE_FIELDS`` — и это проверяется.

    Узел существует затем, чтобы попытка «упростить» передачу до ключа в общем
    словаре краснела здесь, а не обнаруживалась потерей доступа у пользователя:
    правка реквизита и перекраивание видимости обязаны проходить разные
    проверки (``T-01-16-04``).
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)

    refused = await send(
        client,
        "client.update_fields",
        {"client_id": str(card), "fields": {"responsible_user_id": str(domain.manager.user_id)}},
    )

    assert refused.status_code == 400, refused.text
    assert refused.json() == {"detail": UNKNOWN_FIELD}
    assert responsible_of(owner, card) == domain.admin.user_id


async def test_the_new_owner_cannot_revert_the_handover_into_invisibility(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """Откат передачи НОВЫМ ответственным отвечает отказом, а не 500.

    Сценарий достижим в два клика и сегодня не обработан: администратор
    передаёт запись из ветки менеджера его подчинённому; подчинённый видит
    карточку (он ответственный) и имеет ``client:update``, поэтому
    ``action.revert`` до него доходит — откат авторизуется правом ОТКАТЫВАЕМОЙ
    команды, а не правами исходного актора. Обратный дифф возвращает прежнего
    ответственного, то есть уводит строку из-под видимости самого откатывающего,
    и ``with check`` RESTRICTIVE-политики отвечает ``42501``.

    **Предмет узла — код ответа.** До правки ``_neutral_conflict`` наружу уходила
    неотображённая ошибка драйвера, то есть 500 там, где правильный ответ —
    внятный отказ. Поэтому статус утверждается явно и падение на 5xx обязано
    быть красным.

    **С плана ``01-23`` отказ приходит РАНЬШЕ и из другого места, а текст и
    статус те же.** Объявленная авторизация ``client.set_responsible`` видит,
    что прежний ответственный не в поддереве откатывающего, и отвечает
    :data:`REVERT_VALUE_REJECTED` до всякой записи — то есть ``42501`` из базы
    здесь больше не возникает. Узел от этого не изменился ни на байт, и это
    само по себе утверждение: два разных рубежа обязаны отвечать одинаково,
    иначе разница текстов сама становится каналом. Следствие для покрытия
    записано в ``01-23-SUMMARY``: ветку ``guarded`` в
    ``action_revert._neutral_conflict`` не достигает теперь ни один узел
    (проверено прогоном с временной ловушкой в ней), и она остаётся рубежом в
    глубину для команд, чьё право сводится к capability.
    """
    card = seed_card(owner, domain, domain.manager.user_id)
    await login(client, domain.admin)

    handed = await hand_over(client, card, tree.deputy.user_id)
    assert handed.status_code == 200, handed.text
    handover_id = handed.json()["action_id"]

    await login(client, tree.deputy)
    refused = await revert(client, handover_id)

    assert refused.status_code < 500, (
        f"откат в невидимость ответил {refused.status_code}: {refused.text}"
    )
    assert refused.status_code == 400, refused.text
    assert refused.json() == {"detail": REVERT_VALUE_REJECTED}
    assert refused.headers[ERROR_CODE_HEADER] == "rejected"

    # Строка осталась там, где была: отказ отката ничего не применил.
    assert responsible_of(owner, card) == tree.deputy.user_id

    # Отказ не объясняет причину и не называет прежнего владельца.
    lowered = refused.text.lower()
    assert str(domain.manager.user_id) not in refused.text
    for word in ("доступ", "прав", "руководител", "администратор", "видим"):
        assert word not in lowered, f"тело отказа содержит «{word}»: {refused.text}"


# ---------------------------------------------------------------------------
# Read-поверхность «кому можно назначить»
# ---------------------------------------------------------------------------


async def test_responsible_options_are_the_subtree_and_nothing_else(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """Менеджер получает список, и в списке ровно его поддерево.

    Две половины, и обе несущие. Первая — **доступность**: у роли ``manager``
    нет ``user:read``, поэтому ``GET /api/settings/team`` отвечает ей 403, а
    список «кому можно назначить» обязан отвечать 200 — иначе разрешённое
    действие нечем выполнить. Вторая — **состав**: за пределы поддерева
    спрашивающего список не выходит, и элемент не несёт ни роли, ни счётчиков
    (``T-01-16-02``).
    """
    mine = seed_card(owner, domain, domain.manager.user_id)
    theirs = seed_card(
        owner, domain, tree.stranger.user_id, legal_name="ООО «Чужое»", short_name="Чужое"
    )
    await login(client, domain.manager)

    # Половина первая: поверхность людей, требующая `user:read`, ему закрыта.
    assert (await client.get("/api/settings/team")).status_code == 403

    options = await client.get(f"/api/clients/{mine}/responsible-options")
    assert options.status_code == 200, options.text

    listed = options.json()
    assert {item["user_id"] for item in listed} == {
        str(domain.manager.user_id),
        str(tree.deputy.user_id),
    }, listed
    assert str(domain.admin.user_id) not in options.text, "список вышел вверх по дереву"
    assert str(tree.stranger.user_id) not in options.text, "список вышел за поддерево"

    # Ни роли, ни счётчика, ни признака «это вы».
    for item in listed:
        assert set(item) == {"user_id", "display_name"}, item

    # Чужая карточка отвечает ровно тем же, чем несуществующая (D-18).
    hidden = await client.get(f"/api/clients/{theirs}/responsible-options")
    missing = await client.get(f"/api/clients/{uuid.uuid4()}/responsible-options")
    assert hidden.status_code == 404, hidden.text
    assert comparable(hidden) == comparable(missing)
    assert hidden.json() == {"detail": NOT_FOUND_DETAIL}


async def test_the_options_surface_is_gated_on_the_action_it_serves(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow], tree: Tree
) -> None:
    """``01-REVIEW § WR-04``: право поверхности — право ДЕЙСТВИЯ, а не чтения.

    Список «кому можно назначить» существует ради ``client.set_responsible``, и
    закрыт он был ``client:read``. Штатные роли несут оба права, поэтому дефект
    латентный — но ``app.role_capability`` это ДАННЫЕ тенанта, а не константа
    сборки: роль, которой выдали только чтение, получала перечень имён всего
    своего поддерева. Ту же поверхность (``GET /api/settings/team``)
    ``user:read`` держит закрытой намеренно.

    Узел снимает у роли ровно одно право и смотрит на две поверхности сразу:
    карточка по-прежнему читается (``client:read`` на месте), а список — уже нет.
    Без второй половины он проверял бы «отказ вообще», а не «отказ именно по
    этому праву».
    """
    # Второй источник правды не заводится: константа поверхности и capability
    # команды сверяются здесь, а не совпадают по договорённости.
    assert str(UPDATE_CLIENTS) == SetClientResponsible.Meta.capability

    card = seed_card(owner, domain, domain.manager.user_id)
    await login(client, domain.manager)
    assert (await client.get(f"/api/clients/{card}/responsible-options")).status_code == 200

    removed = owner.execute(
        "delete from app.role_capability"
        " where tenant_id = %s and capability = %s"
        "   and role_id = (select id from app.role where tenant_id = %s and code = 'manager')"
        " returning role_id",
        (domain.tenant_id, SetClientResponsible.Meta.capability, domain.tenant_id),
    ).fetchall()
    assert len(removed) == 1, "право не найдено — узел проверял бы отсутствие правила"

    try:
        forbidden = await client.get(f"/api/clients/{card}/responsible-options")
        assert forbidden.status_code == 403, forbidden.text
        assert forbidden.json() == {"detail": FORBIDDEN_DETAIL}
        # Право capability в теле не называется — тот же рубеж, что у остальных 403.
        assert SetClientResponsible.Meta.capability not in forbidden.text

        # А чтение карточки не пострадало: снято было именно право действия.
        assert (await client.get(f"/api/clients/{card}")).status_code == 200
    finally:
        owner.execute(
            "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)",
            (domain.tenant_id, removed[0][0], SetClientResponsible.Meta.capability),
        )
