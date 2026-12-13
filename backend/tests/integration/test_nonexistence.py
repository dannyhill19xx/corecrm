"""D-18: чужой записи не существует — на всех шести поверхностях сразу.

«Видна, но закрыта» — это утечка. В продажах сам состав базы клиентов является
ценностью, поэтому подтверждение факта существования записи стоит ровно столько
же, сколько её содержимое: подставляя ИНН или идентификатор, конкурента можно
перечислить целиком, не увидев ни одной карточки.

Поверхностей, через которые это подтверждение просачивается, шесть, и они
независимы: **список, поиск, палитра команд, пикер поля-ссылки, фасет
«Ответственный» и сообщение об ошибке уникальности**. Закрытая пятая ничего не
говорит о шестой, поэтому у каждой здесь свой узел.

Все проверки идут через HTTP настоящего приложения: D-18 — это свойство
**ответа**, а не выборки. Ответ, отличающийся статусом, набором заголовков или
одним байтом тела, уже является оракулом.

**Контур.** Администратор и менеджер фикстуры ``contour`` — РОВЕСНИКИ: ни один
не является руководителем другого. Это не упрощение, а самый частый случай
модели D-17: два менеджера одного отдела не видят записей друг друга.
"""

from __future__ import annotations

import statistics
import time
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient, Response
from psycopg.rows import TupleRow

from corecrm.domain.client import INVALID_TAX_ID
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: ИНН с верной контрольной суммой — им владеет НЕВИДИМАЯ запись.
TAKEN_INN = "7707083893"

#: ИНН с неверной контрольной суммой. Ответ на него обязан совпадать дословно с
#: ответом на занятый: два разных текста — и есть оракул (Pitfall 6).
BROKEN_INN = "7707083890"

#: Заголовки, которые обязаны совпасть. `date` исключён: он меняется между
#: любыми двумя запросами и к утечке отношения не имеет.
_VOLATILE_HEADERS = frozenset({"date"})

#: Столько раз замеряется каждый из двух путей в проверке времени ответа.
_TIMING_SAMPLES = 25

#: Во сколько раз медианам разрешено разойтись.
#:
#: Порог нарочито щедрый: цель — поймать РАЗНУЮ РАБОТУ (лишний запрос к БД,
#: ранний выход без обращения к базе, разбор чужой строки), а не микросекунды.
#: Узкий порог на машине разработчика под Windows давал бы мигающий тест, то
#: есть тест, который через месяц отключат.
_TIMING_RATIO = 8.0


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им заводятся записи, которых спрашивающий не увидит."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def invisible(domain: Contour, owner: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Клиент администратора: менеджеру он не виден, потому что они ровесники."""
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            domain.tenant_id,
            "ООО «Северный Стандарт»",
            "Северный Стандарт",
            TAKEN_INN,
            domain.admin.user_id,
        ),
    )
    return client_id


def _comparable(response: Response) -> dict[str, Any]:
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


# ---------------------------------------------------------------------------
# Прямая ссылка
# ---------------------------------------------------------------------------


async def test_direct_link_to_invisible_record_is_indistinguishable_from_missing_id(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Правило 4 § Экрана 8: один и тот же ответ, включая набор заголовков и тело.

    Сравниваются не «оба 404», а объекты целиком. «Оба 404» зелёные и при разных
    телах, а тело — самое удобное место, куда просачивается объяснение.
    """
    await login(client, domain.manager)

    hidden = await client.get(f"/api/clients/{invisible}")
    missing = await client.get(f"/api/clients/{uuid.uuid4()}")

    assert hidden.status_code == 404, hidden.text
    assert _comparable(hidden) == _comparable(missing)

    # И ни одного слова, по которому можно догадаться, что запись есть.
    lowered = hidden.text.lower()
    for word in ("доступ", "прав", "руководител", "администратор", "видим"):
        assert word not in lowered, f"тело 404 содержит «{word}»: {hidden.text}"


async def test_the_two_paths_take_comparable_time(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Время ответа тоже не должно различать «нет» и «не для вас».

    Свойство держится конструкцией: RESTRICTIVE-политика отсекает строку до
    того, как её увидит `where`, поэтому оба запроса выполняют один и тот же SQL
    с разным параметром и оба возвращают ноль строк. Замер здесь — не измерение
    производительности, а проверка того, что путей действительно два одинаковых,
    а не «нашли и отбросили» против «не нашли».
    """
    await login(client, domain.manager)

    async def median_for(client_id: uuid.UUID) -> float:
        samples = []
        for _ in range(_TIMING_SAMPLES):
            started = time.perf_counter()
            await client.get(f"/api/clients/{client_id}")
            samples.append(time.perf_counter() - started)
        return statistics.median(samples)

    hidden = await median_for(invisible)
    missing = await median_for(uuid.uuid4())
    ratio = max(hidden, missing) / min(hidden, missing)

    assert ratio < _TIMING_RATIO, (
        f"пути расходятся по времени в {ratio:.1f} раза "
        f"(невидимая {hidden * 1000:.2f} мс, несуществующая {missing * 1000:.2f} мс): "
        "значит они делают разную работу, и разница наблюдаема снаружи"
    )


# ---------------------------------------------------------------------------
# Выборки: список, поиск, палитра, пикер
# ---------------------------------------------------------------------------


async def test_invisible_record_absent_from_list(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Записи нет в списке, и в ответе нет ни одного счётчика, который бы её выдал."""
    await login(client, domain.manager)

    listing = await client.get("/api/clients")
    assert listing.status_code == 200, listing.text
    page = listing.json()

    assert all(item["id"] != str(invisible) for item in page["items"])
    assert set(page) == {"items", "next_cursor"}, (
        f"у страницы появилось третье поле: {sorted(page)}"
    )


async def test_invisible_record_absent_from_search(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Поиск по названию и по ИНН не находит невидимую запись и отвечает как при пустой выдаче."""
    await login(client, domain.manager)

    by_name = await client.get("/api/search", params={"q": "Северный Стандарт"})
    by_inn = await client.get("/api/search", params={"q": TAKEN_INN})
    nothing = await client.get("/api/search", params={"q": "заведомо-несуществующее-слово"})

    assert by_name.status_code == 200, by_name.text
    assert by_name.json() == nothing.json(), "выдача, опустошённая правами, отличима от пустой"
    assert by_inn.json() == nothing.json(), "поиск по ИНН подтвердил существование записи"


async def test_invisible_record_absent_from_command_palette(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Палитра ⌘K питается тем же эндпоинтом и обязана отвечать тем же байтом.

    Узел отдельный от предыдущего намеренно: палитра — независимая поверхность
    § Экрана 8 (правило 3 называет её поимённо), и «поиск закрыт» ничего не
    говорит про неё, пока не проверено, что она ходит туда же.
    """
    await login(client, domain.manager)

    palette = await client.get("/api/search", params={"q": "Северный"})
    empty = await client.get("/api/search", params={"q": "Северный"})
    assert _comparable(palette) == _comparable(empty)

    # Групп у палитры две с фазы 2 (D-69), и пусты обязаны быть ОБЕ: невидимая
    # запись не находится ни по названию, ни по своей переписке. Проверять одну
    # значило бы закрыть половину поверхности — ровно ту половину, которая
    # приехала позже и потому опаснее.
    body = palette.json()
    assert set(body) == {"clients", "history"}, body
    assert body["clients"]["items"] == []
    assert body["history"]["items"] == []
    # Ни «найдено», ни «показано» — палитра не получает материала для счётчика.
    assert set(body["clients"]) == {"items", "next_cursor"}
    assert set(body["history"]) == {"items", "next_cursor"}


async def test_invisible_record_absent_from_reference_lookup(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Пикер поля-ссылки ограничен теми же границами (§ Экран 3, D-18 правило 7).

    Виджет приезжает планом `01-13` и дописывает сюда своё утверждение; сама
    поверхность обязана быть закрыта с самого начала — иначе он приедет к уже
    работающей утечке.
    """
    await login(client, domain.manager)

    lookup = await client.get("/api/clients/lookup", params={"q": "Северный"})
    assert lookup.status_code == 200, lookup.text
    assert lookup.json() == {"items": [], "next_cursor": None}

    # Тот же адрес не должен разбираться как идентификатор карточки: иначе
    # поверхность вернула бы 422 и её отсутствие осталось бы незамеченным.
    assert lookup.headers["content-type"].startswith("application/json")


async def test_reference_value_of_invisible_target_is_masked(
    client: AsyncClient,
    domain: Contour,
    invisible: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """§ Экран 8, правило 7: СОХРАНЁННОЕ значение-ссылка тоже не выдаёт цель.

    Узел заведён планом ``01-13`` и закрывает вторую половину правила. Первую
    (пикер) закрыл ``01-09``, и её было мало: утечка оставалась на **показе уже
    сохранённого значения**, где пикер не участвует вовсе.

    Проверяется побайтовое совпадение с карточкой, у которой это поле никогда не
    заполняли. Более слабые формы отвергнуты сознательно и все три являются
    оракулом: идентификатор цели — прямым, ``null`` под тем же ключом —
    «заполнено чем-то, чего вам не видно», плашка «недоступно» — тем же самым
    словами. Различима любая из них, поэтому утверждается **отсутствие ключа**,
    а не значение под ним.
    """
    field_id = uuid.uuid4()
    owner.execute(
        "insert into app.custom_field_def"
        " (id, tenant_id, entity, key, label, field_type, options, agent_writable)"
        " values (%s, %s, 'client', 'acceptance_owner',"
        "         'Ответственный за приёмку работ со стороны заказчика',"
        "         'reference', '{\"target_entity\": \"client\"}'::jsonb, false)",
        (field_id, domain.tenant_id),
    )
    # Клиент МЕНЕДЖЕРА, у которого поле-ссылка указывает на НЕВИДИМУЮ ему запись.
    # Заполняет его владелец: через поверхность записи менеджер этого сделать не
    # смог бы — и это правильно, но проверяем мы показ, а не запись.
    visible_id = uuid.uuid4()
    blank_id = uuid.uuid4()
    filled_extensions = f'{{"acceptance_owner": "{invisible}"}}'
    for client_id, extensions in ((visible_id, filled_extensions), (blank_id, "{}")):
        owner.execute(
            "insert into public.client"
            " (id, tenant_id, legal_name, short_name, responsible_user_id, extensions)"
            " values (%s, %s, %s, %s, %s, %s::jsonb)",
            (
                client_id,
                domain.tenant_id,
                "ООО «Своё»",
                "Своё",
                domain.manager.user_id,
                extensions,
            ),
        )

    try:
        await login(client, domain.manager)

        filled = await client.get(f"/api/clients/{visible_id}")
        blank = await client.get(f"/api/clients/{blank_id}")
        assert filled.status_code == 200, filled.text

        assert filled.json()["extensions"] == {}, (
            f"значение поля-ссылки с невидимой целью попало в ответ: {filled.json()['extensions']}"
        )
        assert filled.json()["extensions"] == blank.json()["extensions"]
        assert str(invisible) not in filled.text
        for word in ("недоступ", "нет доступа", "скрыт"):
            assert word not in filled.text.lower()

        # Половина «цель видна» проверяется тем же узлом: без неё зелёный тест
        # был бы зелёным и на поле, которое не отдаётся никогда.
        owner.execute(
            "update public.client set extensions = %s::jsonb where id = %s",
            (f'{{"acceptance_owner": "{blank_id}"}}', visible_id),
        )
        shown = await client.get(f"/api/clients/{visible_id}")
        assert shown.json()["extensions"] == {"acceptance_owner": str(blank_id)}
    finally:
        owner.execute(
            "update public.client set extensions = '{}'::jsonb where id in (%s, %s)",
            (visible_id, blank_id),
        )
        owner.execute("delete from app.custom_field_def where id = %s", (field_id,))


async def test_history_of_an_invisible_record_is_indistinguishable_from_a_missing_one(
    client: AsyncClient,
    domain: Contour,
    invisible: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Седьмая поверхность: лента карточки (план `01-11`).

    Лента знает о записи больше, чем сама запись: строка ``history_event``
    хранит заголовок и тело правки. Значит закрытая карточка ничего не говорит о
    закрытой ленте, пока это не проверено отдельно — и проверено объектами
    целиком, а не «оба ответа пустые».

    У невидимой карточки при этом ЕСТЬ история: без неё узел был бы зелёным на
    пустой таблице и ничего бы не значил.
    """
    owner.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, actor_kind,"
        "  actor_id, record_class, title, body)"
        " values (%s, %s, %s, now(), 'note', 'human', %s, 'observed', %s, %s)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            invisible,
            domain.admin.user_id,
            "Заметка",
            "Текст, которого менеджер не должен увидеть ни в каком виде",
        ),
    )

    await login(client, domain.manager)

    hidden = await client.get(f"/api/clients/{invisible}/history")
    missing = await client.get(f"/api/clients/{uuid.uuid4()}/history")

    assert hidden.status_code == 200, hidden.text
    assert _comparable(hidden) == _comparable(missing)
    assert hidden.json() == {
        "items": [],
        "next_cursor": None,
        "newer_cursor": None,
        "oldest_at": None,
        # Фаза 2: лента умеет открываться окном вокруг цели. У невидимой
        # карточки цель не разрешается никогда, и ответ обязан совпадать с
        # ответом карточки, которой нет, — включая ЭТИ поля: непустой
        # `target_index` или непустой `span` и был бы оракулом существования.
        "target_index": None,
        "span": None,
    }
    assert "менеджер не должен увидеть" not in hidden.text

    # И у того, кому карточка видна, та же лента непуста — иначе совпадение выше
    # объяснялось бы «эндпоинт всегда пуст».
    await login(client, domain.admin)
    visible = await client.get(f"/api/clients/{invisible}/history")
    assert visible.status_code == 200, visible.text
    assert len(visible.json()["items"]) == 1


async def test_invisible_owner_absent_from_responsible_facet(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Фасет не называет человека, чьи записи спрашивающему не видны (Pitfall 7)."""
    await login(client, domain.manager)

    facet = await client.get("/api/clients/facets/responsible")
    assert facet.status_code == 200, facet.text
    assert facet.json() == [], (
        "фасет менеджера непуст: он раскрывает, что у кого-то в контуре есть клиенты"
    )

    # Обратная половина: у администратора, который видит свою запись, фасет тоже
    # пуст — потому что в нём остался бы он один. Проверяется, чтобы пустота
    # выше не объяснялась «эндпоинт всегда отдаёт пусто».
    await login(client, domain.admin)
    assert (await client.get("/api/clients/facets/responsible")).json() == []


# ---------------------------------------------------------------------------
# Ошибка уникальности как оракул
# ---------------------------------------------------------------------------


async def test_inn_uniqueness_is_not_an_oracle(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Правило 8 § Экрана 8: занятый ИНН и не сошедшаяся сумма отвечают дословно одинаково.

    Уникальность ``(tenant_id, inn)`` проверяется НИЖЕ RLS, поэтому конфликт
    возникает и со строкой, которой спрашивающий не видит. Сообщение «Клиент с
    таким ИНН уже существует» позволяет перечислить всю базу, не увидев ни одной
    записи, — это единственное место фазы, где утечка идёт через ошибку, а не
    через выборку.
    """
    await login(client, domain.manager)

    taken = await send(
        client,
        "client.create",
        {
            "client_id": str(uuid.uuid4()),
            "legal_name": "ООО «Попытка занять»",
            "short_name": "Попытка",
            "inn": TAKEN_INN,
        },
        key=f"taken-{uuid.uuid4()}",
    )
    broken = await send(
        client,
        "client.create",
        {
            "client_id": str(uuid.uuid4()),
            "legal_name": "ООО «Неверная сумма»",
            "short_name": "Сумма",
            "inn": BROKEN_INN,
        },
        key=f"broken-{uuid.uuid4()}",
    )

    assert taken.status_code == 400, taken.text
    assert broken.status_code == 400, broken.text
    assert taken.json() == broken.json() == {"detail": INVALID_TAX_ID}

    # Ни имени, ни идентификатора владельца значения — ни в одном из двух.
    for response in (taken, broken):
        assert "Северный Стандарт" not in response.text
        assert str(invisible) not in response.text
        assert str(domain.admin.user_id) not in response.text


async def test_the_neutral_text_holds_even_when_the_owner_is_visible(
    client: AsyncClient, domain: Contour, invisible: uuid.UUID
) -> None:
    """Владелец занятого ИНН не называется даже тогда, когда он виден спрашивающему.

    § Экран 8 правило 8 такую подсказку **разрешает**, но не требует. Она не
    сделана намеренно: два текста вместо одного означают, что отличить «занято
    видимой записью» от «занято невидимой» можно по форме ответа, — то есть
    оракул возвращается тем же путём, которым его выгнали, только с лишним
    шагом. Узел закрепляет решение, чтобы «улучшение» не приехало молча.
    """
    await login(client, domain.admin)

    response = await send(
        client,
        "client.create",
        {
            "client_id": str(uuid.uuid4()),
            "legal_name": "ООО «Дубль своего»",
            "short_name": "Дубль",
            "inn": TAKEN_INN,
        },
        key=f"visible-{uuid.uuid4()}",
    )
    assert response.status_code == 400, response.text
    assert response.json() == {"detail": INVALID_TAX_ID}
    assert "Северный Стандарт" not in response.text
