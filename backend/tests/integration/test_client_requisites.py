"""CLIENT-12 — правка реквизитов карточки: одна команда, один след, нейтральная ошибка.

Требование заведено владельцем после третьей итерации проверки: из 117 требований
фазы **ни одно** не описывало правку реквизитов — `CLIENT-01` покрывает только
просмотр. Этот файл — доказательная часть `CLIENT-12`, и он проверяет ровно четыре
свойства, каждое из которых ломается по-своему:

1. **Одно сохранение = одно действие.** Правка трёх реквизитов обязана дать одну
   строку `app.action_log`, одну строку `public.history_event` и одну строку
   `audit.change_log` с `changed_cols` ровно по изменённым ключам. Единица отката —
   действие, а не поле (D-12): три команды вместо одной означали бы три кнопки
   «Откатить» на ленте и невозможность вернуть карточку одним движением.
2. **Ошибка ИНН ничего не сообщает.** Неверная контрольная сумма и ИНН, занятый
   **невидимой** записью, обязаны отвечать **побайтово** одинаково. Уникальность
   `(tenant_id, inn)` проверяется НИЖЕ RLS, поэтому конфликт возникает и со
   строкой, которой спрашивающий не видит: два разных текста превратили бы форму
   ввода ИНН в способ перечислить всю базу, не увидев ни одной карточки
   (`Pitfall 6`, UI-SPEC § Экран 8 правило 8).
3. **Право проверяется до всего остального.** Без `client:update` — 403, и ни
   одного изменённого поля, ни одной строки журнала.
4. **Правка чужой записи неотличима от правки несуществующей** (D-18, правило 4).

Все проверки идут через HTTP настоящего приложения и настоящий PostgreSQL: три из
четырёх свойств живут в базе (RLS, уникальный индекс, generic-триггер аудита), и
на моках проверялась бы не они, а форма вызова.
"""

from __future__ import annotations

import ast
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient, Response
from psycopg.rows import TupleRow

from corecrm.api import commands as commands_module
from corecrm.api.clients import FORBIDDEN_DETAIL, NOT_FOUND_DETAIL
from corecrm.api.commands import ERROR_CODE_HEADER, ERROR_FIELD_HEADER, INVALID_TAX_ID_CODE
from corecrm.domain.client import INVALID_TAX_ID
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
send = test_bus.send
journal = test_bus.journal

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Реквизиты невидимой записи. Ими карточка занята ДО того, как спрашивающий
#: попробует их ввести, — и он об этом узнать не должен.
TAKEN_INN = "7736050003"
HIDDEN_NAME = "Северный Стандарт"

#: Контрольная сумма не сходится. Ответ обязан совпасть с ответом на занятый.
BROKEN_INN = "7707083890"

#: Валидные значения, которыми правится собственная карточка.
NEW_INN = "7728168971"
NEW_KPP = "502401001"
NEW_OGRN = "1027700070518"

#: Заголовки, которые обязаны совпасть у двух неразличимых ответов. `date`
#: исключён: он меняется между любыми двумя запросами и к утечке отношения не
#: имеет. Тот же список, что в `test_nonexistence.py`.
_VOLATILE_HEADERS = frozenset({"date"})

#: Слова, которыми поверхность записи не имеет права описывать конфликт ИНН.
#: § Экран 8 правило 8 РАЗРЕШАЕТ назвать владельца, если запись видима, но план
#: `01-09` это разрешение не использовал и закрепил решение узлом
#: `test_the_neutral_text_holds_even_when_the_owner_is_visible`: два текста
#: вместо одного возвращают оракул тем же путём, которым его выгнали.
_OWNER_NAMING = re.compile(r"уже у клиента|занят", re.IGNORECASE)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им заводятся записи и им же СМОТРЯТ в журнал."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def seed_card(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    responsible: uuid.UUID,
    *,
    legal_name: str = "ООО «Импульс»",
    short_name: str = "Импульс",
    inn: str | None = None,
) -> uuid.UUID:
    """Карточка, заведённая МИМО шины — чтобы проверять правку, а не создание."""
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, legal_name, short_name, inn, responsible),
    )
    return client_id


@pytest.fixture
def invisible(domain: Contour, owner: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Карточка администратора: менеджеру она не видна — они ровесники."""
    return seed_card(
        owner,
        domain,
        domain.admin.user_id,
        legal_name=f"ООО «{HIDDEN_NAME}»",
        short_name=HIDDEN_NAME,
        inn=TAKEN_INN,
    )


def comparable(response: Response) -> dict[str, Any]:
    """Всё, по чему два ответа можно различить снаружи."""
    return {
        "status": response.status_code,
        "headers": {
            name.lower(): value
            for name, value in response.headers.items()
            if name.lower() not in _VOLATILE_HEADERS
        },
        "body": response.content,
    }


def changes_of(conn: psycopg.Connection[TupleRow], contour: Contour) -> list[tuple[Any, ...]]:
    """Before-образы правок карточки, написанные generic-триггером."""
    return [
        tuple(row)
        for row in conn.execute(
            "select action_id, changed_cols, before, after from audit.change_log"
            " where tenant_id = %s and table_name = 'public.client' and op = 'U'"
            " order by id",
            (contour.tenant_id,),
        )
    ]


def scalar(conn: psycopg.Connection[TupleRow], sql: str, *args: Any) -> Any:
    row = conn.execute(sql, args).fetchone()
    assert row is not None
    return row[0]


# ---------------------------------------------------------------------------
# Одно сохранение — одна команда (D-12)
# ---------------------------------------------------------------------------


async def test_one_save_is_one_command(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Три изменённых реквизита одним сохранением дают ОДНО действие.

    «Ровно одна» здесь несущее слово с трёх сторон сразу: одна строка журнала —
    иначе откат стал бы тремя кнопками; одна строка ленты — иначе одно действие
    выглядело бы тремя событиями в главном виджете фазы; один before-образ с
    `changed_cols` ровно по изменённым ключам — иначе обнаружение конфликта
    D-13 срабатывало бы на полях, которых человек не трогал.
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)

    response = await send(
        client,
        "client.update_fields",
        {
            "client_id": str(card),
            "fields": {"inn": NEW_INN, "kpp": NEW_KPP, "ogrn": NEW_OGRN},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "ok"

    actions = journal(owner, domain)
    assert len(actions) == 1, f"одно сохранение дало {len(actions)} действий: {actions}"
    action_id, command, outcome, *_ = actions[0]
    assert command == "client.update_fields"
    assert outcome == "ok"
    assert body["action_id"] == action_id

    feed = scalar(
        owner,
        "select count(*) from public.history_event where tenant_id = %s",
        domain.tenant_id,
    )
    assert feed == 1, f"лента получила {feed} строк вместо одной"

    changes = changes_of(owner, domain)
    assert len(changes) == 1, f"правка дала {len(changes)} before-образов: {changes}"
    assert changes[0][0] == action_id, "before-образ не связан с действием"
    assert sorted(changes[0][1]) == ["inn", "kpp", "ogrn"], changes[0][1]
    assert changes[0][3]["inn"] == NEW_INN
    assert changes[0][3]["kpp"] == NEW_KPP
    assert changes[0][3]["ogrn"] == NEW_OGRN

    # И поверхность чтения показывает то же самое: правка не осталась в журнале.
    card_view = await client.get(f"/api/clients/{card}")
    assert card_view.status_code == 200, card_view.text
    assert card_view.json()["inn"] == NEW_INN
    assert card_view.json()["kpp"] == NEW_KPP
    assert card_view.json()["ogrn"] == NEW_OGRN


async def test_a_field_left_alone_is_not_reported_as_changed(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Присланный, но не изменившийся ключ в `changed_cols` не попадает.

    Форма шлёт все изменённые ключи одним вызовом, и «изменённые» она считает
    сама. Если бы `changed_cols` наполнялся присланным составом, а не фактической
    разницей, обнаружение конфликта D-13 краснело бы на полях, которые никто не
    трогал, — и `force=true` стал бы рефлексом ровно так же, как от `updated_at`.
    """
    card = seed_card(owner, domain, domain.admin.user_id, short_name="Импульс")
    await login(client, domain.admin)

    response = await send(
        client,
        "client.update_fields",
        {"client_id": str(card), "fields": {"short_name": "Импульс", "inn": NEW_INN}},
    )
    assert response.status_code == 200, response.text

    changes = changes_of(owner, domain)
    assert len(changes) == 1, changes
    assert sorted(changes[0][1]) == ["inn"], changes[0][1]


# ---------------------------------------------------------------------------
# Ошибка ИНН как оракул
# ---------------------------------------------------------------------------


async def test_inn_errors_are_indistinguishable(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    invisible: uuid.UUID,
) -> None:
    """Занятый невидимой записью ИНН и не сошедшаяся сумма отвечают побайтово одинаково.

    Сравниваются не «оба 400», а объекты целиком: статус, набор заголовков и
    тело. «Оба 400» зелёные и при разных телах, а тело — самое удобное место,
    куда просачивается объяснение.
    """
    mine = seed_card(owner, domain, domain.manager.user_id)
    await login(client, domain.manager)

    taken = await send(
        client, "client.update_fields", {"client_id": str(mine), "fields": {"inn": TAKEN_INN}}
    )
    broken = await send(
        client, "client.update_fields", {"client_id": str(mine), "fields": {"inn": BROKEN_INN}}
    )

    assert taken.status_code == 400, taken.text
    assert comparable(taken) == comparable(broken)
    assert taken.json() == {"detail": INVALID_TAX_ID}

    # Машиночитаемый код тоже один: форма подставляет свою строку по коду, а не
    # по совпадению текста, и два кода дали бы оракул в обход одинакового тела.
    assert taken.headers[ERROR_CODE_HEADER] == INVALID_TAX_ID_CODE
    assert taken.headers[ERROR_FIELD_HEADER] == "inn"

    # Ни имени, ни идентификатора владельца значения — ни в одном из двух.
    for response in (taken, broken):
        assert HIDDEN_NAME not in response.text
        assert str(invisible) not in response.text
        assert str(domain.admin.user_id) not in response.text

    # И карточка не изменилась ни от одной из двух попыток.
    assert scalar(owner, "select inn from public.client where id = %s", mine) is None


async def test_a_broken_kpp_and_a_broken_ogrn_answer_with_the_same_code(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """КПП и ОГРН несут тот же код и тот же текст, что ИНН.

    § Экран 8 правило 8 объявляет нейтральную формулировку для **всех трёх**
    реквизитов, а не для одного: у КПП и ОГРН уникальности нет, но различие
    формулировок само по себе учило бы, какое поле чем проверяется.
    """
    card = seed_card(owner, domain, domain.admin.user_id)
    await login(client, domain.admin)

    kpp = await send(
        client, "client.update_fields", {"client_id": str(card), "fields": {"kpp": "12"}}
    )
    ogrn = await send(
        client, "client.update_fields", {"client_id": str(card), "fields": {"ogrn": "12345"}}
    )

    for response, field in ((kpp, "kpp"), (ogrn, "ogrn")):
        assert response.status_code == 400, response.text
        assert response.json() == {"detail": INVALID_TAX_ID}
        assert response.headers[ERROR_CODE_HEADER] == INVALID_TAX_ID_CODE
        assert response.headers[ERROR_FIELD_HEADER] == field


def test_the_write_surface_never_names_the_owner_of_a_taken_value() -> None:
    """Нейтральность текста не зависит от внимательности — она проверяется механически.

    Гейт сканирует **недокстринговые** строковые литералы `api/commands.py`: тот
    же идиом, что у сканера вокабуляра и у гейта `COUNT(*)` (`Pitfall 5`).
    Буквальный grep был бы красным на этом самом объяснении, а правило, красное
    на объяснении самого себя, сначала сужают, а потом выключают.
    """
    source = Path(commands_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    offenders = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and _OWNER_NAMING.search(node.value)
    ]
    assert offenders == [], (
        f"поверхность записи называет владельца занятого значения: {offenders}. "
        "Формулировка обязана быть одна на обе причины (UI-SPEC § Экран 8 правило 8)"
    )

    # Канарейка: без неё «чисто» неотличимо от «сканер ничего не смотрит».
    assert _OWNER_NAMING.search("Такой ИНН уже у клиента «Импульс»") is not None


# ---------------------------------------------------------------------------
# Право и видимость
# ---------------------------------------------------------------------------


async def test_update_requires_capability(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Без `client:update` — 403, и ни одного изменённого поля.

    Право отзывается у роли, а не подменяется в приложении: проверка стоит
    шагом 1 шины, ДО открытия транзакции, и утверждать здесь надо именно то, что
    отказ не оставил ни строки домена, ни строки журнала.
    """
    card = seed_card(owner, domain, domain.manager.user_id, short_name="Исходное")
    owner.execute(
        "delete from app.role_capability rc using app.role r"
        " where rc.tenant_id = %s and rc.role_id = r.id"
        "   and r.code = 'manager' and rc.capability = 'client:update'",
        (domain.tenant_id,),
    )
    await login(client, domain.manager)

    response = await send(
        client, "client.update_fields", {"client_id": str(card), "fields": {"short_name": "Другое"}}
    )

    assert response.status_code == 403, response.text
    assert response.json() == {"detail": FORBIDDEN_DETAIL}
    # Недостающее право в теле не называется: имя capability описывает модель
    # прав контура, а не ошибку вызывающего.
    assert "client:update" not in response.text

    assert scalar(owner, "select short_name from public.client where id = %s", card) == "Исходное"
    assert journal(owner, domain) == [], "отказ по правам оставил строку в журнале"
    assert changes_of(owner, domain) == []


async def test_update_of_invisible_client_is_indistinguishable_from_missing(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    invisible: uuid.UUID,
) -> None:
    """Правка чужой карточки отвечает ровно тем же, что правка несуществующей (D-18).

    Поверхность записи — шестая, на которой это свойство обязано держаться, и
    держится оно конструкцией: RESTRICTIVE-политика отсекает строку до того, как
    её увидит `select` обработчика, поэтому обработчик сам не знает, чем «нет»
    отличается от «не для вас».
    """
    await login(client, domain.manager)

    hidden = await send(
        client,
        "client.update_fields",
        {"client_id": str(invisible), "fields": {"short_name": "Чужое"}},
    )
    missing = await send(
        client,
        "client.update_fields",
        {"client_id": str(uuid.uuid4()), "fields": {"short_name": "Чужое"}},
    )

    assert hidden.status_code == 404, hidden.text
    assert comparable(hidden) == comparable(missing)
    assert hidden.json() == {"detail": NOT_FOUND_DETAIL}

    lowered = hidden.text.lower()
    for word in ("доступ", "прав", "руководител", "администратор", "видим"):
        assert word not in lowered, f"тело 404 содержит «{word}»: {hidden.text}"

    assert scalar(owner, "select short_name from public.client where id = %s", invisible) == (
        HIDDEN_NAME
    )


# ---------------------------------------------------------------------------
# D-77: архивная карточка отпускает ИНН (ревизия 0007)
# ---------------------------------------------------------------------------


async def test_an_archived_card_stops_holding_its_tax_id(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Решение владельца D-77 — и обе его половины, потому что одна ничего не значит.

    **Половина первая: две ЖИВЫЕ карточки с одним ИНН по-прежнему конфликтуют.**
    Без неё узел проверял бы отсутствие правила, а не правило: индекс, снятый
    целиком, дал бы ту же зелень, что частичный.

    **Половина вторая: после архивации ИНН освобождается.** Проверяется
    продуктовым путём — ``client.delete`` и ``client.create``, — а не вставкой
    мимо шины: D-77 обещает, что новую карточку МОЖНО ЗАВЕСТИ, и обещание
    исполняется на той поверхности, где человек его и обнаружит.

    Отказ первой половины неотличим от неверной контрольной суммы — это
    свойство закреплено соседним узлом и здесь не переизмеряется; здесь важно
    только, что отказ ЕСТЬ.
    """
    live = seed_card(owner, domain, domain.admin.user_id, inn=NEW_INN)
    await login(client, domain.admin)

    async def create(inn: str) -> Any:
        return await send(
            client,
            "client.create",
            {
                "client_id": str(uuid.uuid4()),
                "legal_name": "ООО «Второе»",
                "short_name": "Второе",
                "inn": inn,
            },
            key=f"create-{uuid.uuid4()}",
        )

    taken = await create(NEW_INN)
    assert taken.status_code == 400, taken.text
    assert taken.json() == {"detail": INVALID_TAX_ID}
    assert taken.headers[ERROR_CODE_HEADER] == INVALID_TAX_ID_CODE

    archived = await send(client, "client.delete", {"client_id": str(live)})
    assert archived.status_code == 200, archived.text
    assert scalar(owner, "select archived_at from public.client where id = %s", live) is not None

    freed = await create(NEW_INN)
    assert freed.status_code == 200, freed.text

    # Обе строки лежат рядом: история архивной карточки никуда не делась, а ИНН
    # у неё сохранён — освободила его архивация, а не затирание значения.
    holders = owner.execute(
        "select archived_at is null from public.client"
        " where tenant_id = %s and inn = %s order by created_at",
        (domain.tenant_id, NEW_INN),
    ).fetchall()
    assert [row[0] for row in holders] == [False, True], holders

    # И вторая живая карточка с тем же ИНН по-прежнему невозможна — правило
    # сузилось до неархивных, а не исчезло.
    third = await create(NEW_INN)
    assert third.status_code == 400, third.text
    assert third.json() == {"detail": INVALID_TAX_ID}
