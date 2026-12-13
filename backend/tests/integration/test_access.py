"""ACCESS-01: роль определяет права по типам объектов — проверено поверхностью.

Узел ``test_capabilities_by_role`` объявлен строкой ACCESS-01 в
``01-VALIDATION.md``. Здесь он закрыт первой поверхностью, на которой capability
проверяется по-настоящему: ``GET /api/settings/team`` требует ``user:read``.

**Первая половина строки закрыта планом ``01-08``** (слой команд): «менеджер не
может удалить клиента» — ``client:delete`` отсутствует у роли ``manager``, и шина
отклоняет команду ДО обращения к домену. **Вторая половина дописана планом
``01-13``**: ``custom_field:create`` есть только у роли ``admin``, и
``test_a_manager_cannot_create_a_custom_field_but_an_admin_can`` проверяет обе
её стороны на одной и той же поверхности записи.

Обе строки перечислены в ``01-VALIDATION.md`` под тем же требованием, поэтому
дописываются сюда, а не заводят третий файл: иначе «роль определяет права»
окажется проверено в трёх местах и ни в одном целиком.
"""

from __future__ import annotations

import uuid

import psycopg
import pytest
from httpx import AsyncClient

from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

# Фикстуры контура и клиента живут в ``test_auth.py`` и переиспользуются здесь:
# pytest ищет фикстуры по имени в пространстве имён модуля теста, поэтому
# присваивание — это и есть способ их подключить. Отдельный ``conftest.py`` завёл
# бы файл, не объявленный ни одним планом волны, а копия фикстур разъехалась бы с
# оригиналом на первой же правке онбординга.
app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour

# Уборка домена и отправка команды — из ``test_bus``: клиент, оставшийся в
# таблице, не даст фикстуре контура удалить пользователя, на которого он
# ссылается композитным внешним ключом.
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]


async def test_capabilities_by_role(client: AsyncClient, contour: Contour) -> None:
    """Строка ACCESS-01: менеджер получает 403, админ — 200, на одном и том же URL.

    Оба утверждения в одном тесте намеренно. «Менеджеру отказано» само по себе
    ничего не доказывает: отказать можно и сломанным эндпоинтом. Разница между
    половинами теста ровно одна — роль вошедшего.
    """
    await login(client, contour.manager)
    denied = await client.get("/api/settings/team")
    assert denied.status_code == 403, denied.text

    await login(client, contour.admin)
    allowed = await client.get("/api/settings/team")
    assert allowed.status_code == 200, allowed.text

    members = allowed.json()["members"]
    assert {member["email"] for member in members} == {
        contour.admin.email,
        contour.manager.email,
    }
    assert {member["role"] for member in members} == {"admin", "manager"}


async def test_a_manager_cannot_create_a_custom_field_but_an_admin_can(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[psycopg.rows.TupleRow]
) -> None:
    """Строка ACCESS-01, вторая половина: администратор может завести поле.

    Обе половины в одном тесте по той же причине, что и у остальных узлов файла:
    «менеджеру отказано» само по себе ничего не доказывает — отказать можно и
    неработающей командой. Разница между половинами ровно одна — роль вошедшего.

    Проверяется поверхность **записи**, а не список прав в ``/api/me``: право,
    которого нет в списке, и право, которое шина действительно проверяет, — два
    разных утверждения, и расходятся они молча.
    """
    body = {
        "field_id": str(uuid.uuid4()),
        "entity": "client",
        "key": "contract_type",
        "label": "Тип договора",
        "field_type": "string",
        "required": False,
        "options": {},
        "position": 0,
    }
    try:
        await login(client, domain.manager)
        denied = await send(client, "custom_field.create", body)
        assert denied.status_code == 403, denied.text

        absent = owner.execute(
            "select count(*) from app.custom_field_def where tenant_id = %s",
            (domain.tenant_id,),
        ).fetchone()
        assert absent is not None and absent[0] == 0

        await login(client, domain.admin)
        allowed = await send(client, "custom_field.create", body)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["outcome"] == "ok"

        created = owner.execute(
            "select key, label from app.custom_field_def where tenant_id = %s",
            (domain.tenant_id,),
        ).fetchone()
        assert created is not None and created[0] == "contract_type"
        assert created[1] == "Тип договора"
    finally:
        # `app.custom_field_def` ссылается на `app.tenant`, а фикстура контура в
        # конце удаляет тенант. Уборка обязана быть здесь и обязана пережить
        # падение утверждения — иначе один красный тест роняет ещё и teardown.
        owner.execute("delete from app.custom_field_def where tenant_id = %s", (domain.tenant_id,))


async def test_a_manager_cannot_delete_a_client_but_an_admin_can(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[psycopg.rows.TupleRow]
) -> None:
    """Строка ACCESS-01, первая половина: разрушающая операция закрыта ролью.

    Обе половины в одном тесте по той же причине, что и выше: «менеджеру
    отказано» ничего не доказывает само по себе — отказать можно и неработающей
    командой. Разница между половинами ровно одна — роль вошедшего.

    Проверяется поверхность записи, а не набор прав в ``/api/me``: право,
    которого нет в списке, и право, которое шина действительно проверяет, — два
    разных утверждения, и расходятся они молча.
    """
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, domain.tenant_id, "ООО «Удаляемое»", "Удаляемое", domain.admin.user_id),
    )

    await login(client, domain.manager)
    denied = await send(client, "client.delete", {"client_id": str(client_id)})
    assert denied.status_code == 403, denied.text

    still_there = owner.execute(
        "select archived_at from public.client where id = %s", (client_id,)
    ).fetchone()
    assert still_there is not None and still_there[0] is None

    await login(client, domain.admin)
    allowed = await send(client, "client.delete", {"client_id": str(client_id)})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["outcome"] == "ok"

    archived = owner.execute(
        "select archived_at from public.client where id = %s", (client_id,)
    ).fetchone()
    assert archived is not None and archived[0] is not None


async def test_the_denial_body_does_not_describe_the_missing_right(
    client: AsyncClient, contour: Contour
) -> None:
    """Отказ не подсказывает, какое право надо получить и у кого.

    Имя недостающей capability — это описание модели прав контура. В логе оно
    есть (``authz.denied``), в ответе пользователю — нет.
    """
    await login(client, contour.manager)
    response = await client.get("/api/settings/team")

    assert response.status_code == 403
    assert "user:read" not in response.text
    assert "capabilit" not in response.text.lower()


async def test_the_team_response_carries_no_total_counter(
    client: AsyncClient, contour: Contour
) -> None:
    """D-18, правило 1: счётчики считают только видимое, «12 из 40» запрещено везде.

    Контракт-тест на весь OpenAPI приезжает планом ``01-09``; здесь та же
    проверка на первой поверхности, которая могла бы такой счётчик отдать.
    """
    await login(client, contour.admin)
    body = await client.get("/api/settings/team")

    assert body.status_code == 200
    payload = body.json()
    assert set(payload) == {"members"}
    for forbidden in ("total", "total_count", "count"):
        assert forbidden not in payload


async def test_the_team_surface_requires_a_session_at_all(
    client: AsyncClient, contour: Contour
) -> None:
    """Без сессии — 401, а не пустой список: анонимный доступ отсутствует как путь."""
    assert (await client.get("/api/settings/team")).status_code == 401
