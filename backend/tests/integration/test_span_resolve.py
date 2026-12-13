"""Ссылка в фрагмент, окно вокруг цели и шкала истории.

Три предмета одного плана, и они лежат вместе не по удобству, а потому что
образуют один пользовательский путь: человек приходит по ссылке из ответа
модели (`ASK-03`), лента открывается ВОКРУГ события (`D-62`), а скраббер
показывает, куда ещё можно прыгнуть (`D-65`). Разложить их по трём модулям
значило бы проверять три половины и ни разу — сам путь.

Данные берутся у **сида** через фикстуры `test_history_feed`: фрагменты с
настоящими границами `char_from`/`char_to` и настоящими цитатами существуют
ровно потому, что их порождает генератор. Самодельные две строки дали бы
зелёный узел на наборе, в котором ни одна ссылка не разрешается.

Все проверки идут через HTTP настоящего приложения: неотличимость промаха от
отказа по правам (`D-18`) живёт в ФОРМЕ ОТВЕТА, а не в выборке, и сравнивать
надо сериализованные тела, а не объекты.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from tests.integration import test_auth, test_bus, test_history_feed

Contour = test_auth.Contour
Seeded = test_history_feed.Seeded
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_history_feed.owner
seeded = test_history_feed.seeded
neighbour = test_history_feed.neighbour

pytestmark = [pytest.mark.slow, pytest.mark.db]


async def _feed(http: AsyncClient, client_id: uuid.UUID, **params: Any) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _scale(http: AsyncClient, client_id: uuid.UUID) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history-scale")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
def alien_span(owner: psycopg.Connection[TupleRow], tenant: uuid.UUID) -> Iterator[uuid.UUID]:
    """Фрагмент ДРУГОГО тенанта.

    Кладётся владельцем схем: под ролью приложения чужой тенант недостижим по
    построению — тем самым, что узел и проверяет. Убирается фикстурой, а не
    хвостом теста: строка переживёт падение утверждения, и тогда разбор тенанта
    упрётся во внешний ключ, превратив один красный узел в каскад чужих.
    """
    span = uuid.uuid4()
    owner.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'email', %s, 0, 'seed-1', 'observed', 0, 6, %s, %s)",
        (span, tenant, uuid.uuid4(), "Цитата", "Цитата чужого тенанта"),
    )
    yield span
    owner.execute("delete from public.content_span where id = %s", (span,))


def _a_span_in_the_middle(seeded: Seeded) -> uuid.UUID:
    """Фрагмент письма, вокруг которого точно есть записи и новее, и старее.

    Берётся письмо, стоящее по времени в середине ленты клиента: окно вокруг
    самого нового или самого старого события проверяло бы вырожденный случай, в
    котором одна из половин пуста по построению.
    """
    letters = sorted(seeded.interactions, key=lambda row: row.occurred_at)
    middle = letters[len(letters) // 2]
    fragments = [row for row in seeded.spans if row.source_id == middle.id]
    assert fragments, "у среднего письма нет ни одного фрагмента"
    return fragments[0].id


# ---------------------------------------------------------------------------
# D-62: лента открывается ОКНОМ вокруг цели, а не первой страницей
# ---------------------------------------------------------------------------


async def test_the_window_is_centred_on_the_target(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """k записей новее, k старее, индекс цели в окне.

    Ссылка на письмо годичной давности не имеет права тянуть в память тысячи
    строк — именно поэтому окно, а не «первая страница до нужной даты».
    """
    await login(client, domain.admin)
    span = _a_span_in_the_middle(seeded)

    page = await _feed(client, seeded.client_id, span=str(span), half_window=3)

    assert page["target_index"] is not None, page
    index = page["target_index"]
    assert 0 < index < len(page["items"]) - 1, (
        "цель оказалась на краю окна — это не окно ВОКРУГ, а страница ОТ"
    )
    assert page["items"][index]["id"] == page["span"]["event_id"]
    assert len(page["items"]) == 7, len(page["items"])

    moments = [datetime.fromisoformat(item["occurred_at"]) for item in page["items"]]
    assert moments == sorted(moments, reverse=True), "окно не в обратной хронологии"
    assert moments[0] > moments[index] > moments[-1]

    assert page["next_cursor"] is not None, "нет курсора вниз — окно не догружается"
    assert page["newer_cursor"] is not None, "нет курсора вверх — окно не догружается"


async def test_the_two_cursors_walk_the_whole_feed_without_repeats(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """Догрузка вверх и вниз от двух курсоров даёт непрерывную ленту без дублей.

    Утверждается не «курсоры непусты», а СВОЙСТВО ленты: обойдя окно в обе
    стороны, человек видит ровно те же записи, что при обычной прокрутке, и ни
    одной дважды. Курсор, который двигается не туда, оставил бы дыру, которую
    никто не заметит — записи просто не будет.
    """
    await login(client, domain.admin)
    whole = await _feed(client, seeded.client_id, limit=100)
    expected = [item["id"] for item in whole["items"]]
    assert len(expected) == seeded.events

    span = _a_span_in_the_middle(seeded)
    window = await _feed(client, seeded.client_id, span=str(span), half_window=2)
    seen = [item["id"] for item in window["items"]]

    cursor = window["next_cursor"]
    for _ in range(50):
        if cursor is None:
            break
        page = await _feed(client, seeded.client_id, limit=3, cursor=cursor)
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
    assert cursor is None, "лента вниз не закончилась — курсор не двигается"

    upward = window["newer_cursor"]
    for _ in range(50):
        if upward is None:
            break
        page = await _feed(client, seeded.client_id, limit=3, after=upward)
        seen[:0] = [item["id"] for item in page["items"]]
        upward = page["newer_cursor"]
    assert upward is None, "лента вверх не закончилась — курсор не двигается"

    assert len(set(seen)) == len(seen), "догрузка выдала запись дважды"
    assert seen == expected, "обход двумя курсорами разошёлся с обычной лентой"


async def test_an_event_link_opens_the_same_window_without_a_quote(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`?event=` — то же окно, но без полезной нагрузки фрагмента.

    Нужен строкам поиска, у которых спана нет (`UI-SPEC` § Deep-link).
    """
    await login(client, domain.admin)
    span = _a_span_in_the_middle(seeded)
    by_span = await _feed(client, seeded.client_id, span=str(span), half_window=3)
    target = by_span["span"]["event_id"]

    by_event = await _feed(client, seeded.client_id, event=target, half_window=3)

    assert by_event["span"] is None, "у ссылки на событие взялась цитата ниоткуда"
    assert by_event["target_index"] == by_span["target_index"]
    assert [item["id"] for item in by_event["items"]] == [item["id"] for item in by_span["items"]]


# ---------------------------------------------------------------------------
# ASK-03: ссылка ведёт в ФРАГМЕНТ, а не в документ
# ---------------------------------------------------------------------------


async def test_a_span_resolves_to_a_quote_with_bounds_a_date_and_a_version(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`ASK-03`: цитата, границы, дата и версия нарезки.

    Границы проверяются РАБОТОЙ: вырезка сырого тела по `char_from`/`char_to`
    обязана начинаться цитатой. Подсветка ставится по координатам, а не поиском
    подстроки (`D-02`), и координаты, «примерно правильные», подсветили бы
    соседний абзац — то есть ссылка вела бы не туда, оставаясь зелёной.
    """
    await login(client, domain.admin)
    span_id = _a_span_in_the_middle(seeded)
    source_span = next(row for row in seeded.spans if row.id == span_id)

    page = await _feed(client, seeded.client_id, span=str(span_id))
    span = page["span"]

    assert span is not None, page
    assert span["id"] == str(span_id)
    assert span["quote"] == source_span.quote
    assert span["char_from"] == source_span.char_from
    assert span["char_to"] == source_span.char_to
    assert span["chunker_version"] == source_span.chunker_version
    assert datetime.fromisoformat(span["occurred_at"]) == datetime.fromisoformat(
        page["items"][page["target_index"]]["occurred_at"]
    )

    source = await client.get(f"/api/clients/{seeded.client_id}/history/{span['event_id']}")
    assert source.status_code == 200, source.text
    raw = source.json()["raw_body"]
    cut = raw[span["char_from"] : span["char_to"]]
    assert cut.startswith(span["quote"]), (cut[:120], span["quote"])
    assert cut == source_span.text


# ---------------------------------------------------------------------------
# D-18: промах — одна форма на все причины
# ---------------------------------------------------------------------------


async def test_every_kind_of_miss_looks_exactly_the_same(
    client: AsyncClient,
    domain: Contour,
    seeded: Seeded,
    neighbour: Seeded,
    alien_span: uuid.UUID,
) -> None:
    """«Никогда не существовал», «чужая карточка» и «другой тенант» — один ответ.

    Сравниваются сериализованные ТЕЛА, а не разобранные объекты: различие в
    одном пробеле или в порядке ключей — уже наблюдаемое различие, и именно оно
    становится оракулом существования.

    Четвёртый ответ в сравнении — обычная первая страница ленты: промах обязан
    быть ею, а не «пустой лентой с пометкой». Иначе сама пометка отвечала бы на
    вопрос «а такой фрагмент вообще есть?».
    """
    await login(client, domain.admin)

    async def body(**params: str) -> bytes:
        response = await client.get(f"/api/clients/{seeded.client_id}/history", params=params)
        assert response.status_code == 200, response.text
        return response.content

    plain = await body()
    never = await body(span=str(uuid.uuid4()))
    stranger = await body(span=str(_a_span_in_the_middle(neighbour)))
    other_tenant = await body(span=str(alien_span))

    assert never == stranger == other_tenant == plain, (
        never[:200],
        stranger[:200],
        other_tenant[:200],
        plain[:200],
    )


async def test_the_span_wins_when_both_addresses_are_given(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """Оба параметра сразу — приоритет у `span`, и это записано, а не случайно."""
    await login(client, domain.admin)
    span = _a_span_in_the_middle(seeded)
    whole = await _feed(client, seeded.client_id, limit=100)
    other_event = whole["items"][0]["id"]

    page = await _feed(client, seeded.client_id, span=str(span), event=other_event)

    assert page["span"] is not None
    assert page["items"][page["target_index"]]["id"] == page["span"]["event_id"]
    assert page["span"]["event_id"] != other_event


# ---------------------------------------------------------------------------
# D-65 + ASK-05: шкала знает всю историю, и у строки охвата один производитель
# ---------------------------------------------------------------------------


async def test_the_scale_knows_the_whole_shelf_including_empty_months(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """Агрегат по месяцам считает всю шкалу, а не загруженные страницы.

    Месяц без событий присутствует НУЛЁМ: пропуск месяца и месяц с нулём —
    разные вещи для шкалы, и по пропущенному нельзя нарисовать засечку, в
    которую нельзя прыгнуть.
    """
    await login(client, domain.admin)
    scale = await _scale(client, seeded.client_id)

    assert scale["months"], scale
    months = [row["month"] for row in scale["months"]]
    assert months == sorted(months), "месяцы идут не по возрастанию"
    assert len(set(months)) == len(months), "месяц встретился дважды"
    assert any(row["event_count"] == 0 for row in scale["months"]), (
        "в шкале нет ни одного пустого месяца — пропуск неотличим от нуля"
    )

    assert sum(row["event_count"] for row in scale["months"]) == scale["event_count"], (
        "сумма помесячных чисел разошлась с охватом"
    )
    assert scale["event_count"] == seeded.events


async def test_the_coverage_pair_agrees_with_the_feed(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`ASK-05`: `event_count` + `oldest_at` — единственный производитель строки охвата.

    Строка «Переписка и заметки: 1 248 событий с марта 2023» существует ДО
    первого вопроса и остаётся при недоступной модели (`D-55`), поэтому из
    потока ASK прийти не может ни в какой редакции. Здесь проверяется, что пара
    описывает ту же ленту, которую человек листает.
    """
    await login(client, domain.admin)
    scale = await _scale(client, seeded.client_id)
    whole = await _feed(client, seeded.client_id, limit=100)

    assert scale["event_count"] > 0
    assert scale["oldest_at"] is not None
    assert datetime.fromisoformat(scale["oldest_at"]) == datetime.fromisoformat(
        whole["items"][-1]["occurred_at"]
    )
    assert scale["oldest_at"] == whole["oldest_at"]


async def test_an_empty_corpus_answers_with_zero_and_no_oldest_at_once(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """`D-48`: `event_count = 0` И `oldest_at = null` — строго вместе.

    Узел проверяет ОБА поля, а не одно. Ненулевой счётчик с пустым `oldest_at`
    (и наоборот) означал бы, что «0 событий с » интерфейс однажды соберёт — а
    собирать он её не должен никогда: ноль выбирает отдельный текст «Переписки
    и заметок пока нет».

    Оба ключа обязаны ПРИСУТСТВОВАТЬ: строка охвата существует всегда, и
    отсутствующий ключ оставил бы её пустой на экране.
    """
    await login(client, domain.admin)
    empty = test_bus.seed_client(owner, domain)

    scale = await _scale(client, empty)

    assert set(scale) == {"months", "event_count", "oldest_at"}, sorted(scale)
    assert scale["event_count"] == 0
    assert scale["oldest_at"] is None
    assert scale["months"] == []


async def test_all_three_history_surfaces_are_gated_on_client_read(
    client: AsyncClient,
    domain: Contour,
    seeded: Seeded,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Право у ленты, исходника и шкалы одно — `client:read`, и оно проверено срывом.

    Отдельного `history:read` нет намеренно: лента — это карточка во времени.
    Но «право то же» обязано быть УТВЕРЖДЕНИЕМ, а не совпадением: две новые
    поверхности этого плана появились после того, как право у ленты уже
    работало, и закрыть их забыть проще всего.

    Узел снимает у роли ровно одно право и смотрит на все три поверхности сразу.
    Проверяется и ТЕЛО отказа: имён таблиц и колонок в нём нет — тот же рубеж,
    который план `02-01` поставил откату (`WR-03`).
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=1)
    event = page["items"][0]["id"]
    paths = (
        f"/api/clients/{seeded.client_id}/history",
        f"/api/clients/{seeded.client_id}/history/{event}",
        f"/api/clients/{seeded.client_id}/history-scale",
    )
    for path in paths:
        assert (await client.get(path)).status_code == 200, path

    removed = owner.execute(
        "delete from app.role_capability"
        " where tenant_id = %s and capability = 'client:read'"
        "   and role_id = (select id from app.role where tenant_id = %s and code = 'admin')"
        " returning role_id",
        (domain.tenant_id, domain.tenant_id),
    ).fetchall()
    assert len(removed) == 1, "право не найдено — узел проверял бы отсутствие правила"

    try:
        for path in paths:
            forbidden = await client.get(path)
            assert forbidden.status_code == 403, (path, forbidden.text)
            assert forbidden.json() == {"detail": "Недостаточно прав"}, forbidden.text
            for leak in ("history_event", "content_span", "public.", "client_id", "policy"):
                assert leak not in forbidden.text, (path, leak, forbidden.text)
    finally:
        owner.execute(
            "insert into app.role_capability (tenant_id, role_id, capability)"
            " values (%s, %s, 'client:read')",
            (domain.tenant_id, removed[0][0]),
        )


async def test_the_scale_of_an_invisible_client_matches_the_scale_of_a_missing_one(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """`D-18`, правило 4: шкала не отвечает на вопрос «а такая карточка есть?»."""
    await login(client, domain.admin)
    missing = await client.get(f"/api/clients/{uuid.uuid4()}/history-scale")
    empty = await client.get(f"/api/clients/{test_bus.seed_client(owner, domain)}/history-scale")

    assert missing.status_code == empty.status_code == 200
    assert missing.content == empty.content, (missing.text, empty.text)
