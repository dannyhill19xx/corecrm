"""Цепочка объединений НА ЧТЕНИИ (``D-10-25``, исход 1): ``CLIENT-07``/``CLIENT-08`` по духу.

``client.merge`` переводит рёбра и НЕ трогает журналы — ``public.history_event``
отказывает в смене ``client_id`` физически. До этих узлов вопрос о клиенте,
заданный на сохранённой карточке, не видел истории поглощённой, и Core Value
продукта («любой вопрос о клиенте получает точный ответ по ВСЕЙ его истории»)
выполнялся буквально и не выполнялся по духу.

ЧТО ИМЕННО УТВЕРЖДАЮТ УЗЛЫ, ПО ОДНОМУ СИМПТОМУ НА УЗЕЛ
--------------------------------------------------------

* **Лента сохранённой карточки не видит поглощённую.** Узел ищет НАЗВАННЫЙ
  ФАКТ — заметку с меткой, положенную на поглощаемую карточку ДО объединения, —
  а не число записей. Проба срывом (снять разрешение цепочки) краснит его
  отсутствием метки, то есть пропавшим фактом; число записей при этом тоже
  изменилось бы, но «стало меньше» не говорит, ЧЕГО не хватает.
* **Факт виден, а сослаться на него нечем.** Ссылка ``?span=`` на фрагмент
  поглощённой карточки обязана резолвиться С АДРЕСА СОХРАНЁННОЙ и отдавать
  цитату: ценность продукта — «ответ СО ССЫЛКАМИ НА ИСТОЧНИКИ», и факт без
  проверяемой ссылки ей не отвечает.
* **Лента и шкала разошлись.** Строка охвата панели вопроса («1 248 событий с
  марта 2023») считается ДРУГИМ запросом; разреши цепочку в ленте и не разреши
  в шкале — человек увидит на одном экране два утверждения об архиве. Это
  дословно ``WR-04``, уже случившийся однажды.
* **Обход пошёл ВВЕРХ.** Поглощённая карточка обязана остаться собой: её лента
  — её собственная. Обход по ссылке вверх подмешал бы ей историю сохранённой.
* **Объединение перестало быть обратимым.** Откат обязан РАЗВЕСТИ две ленты
  обратно; иначе «обратимо» — это утверждение про строки, а не про то, что
  видит человек.
* **Панель вопроса молчит о поглощённом архиве.** ``corpus_state`` — рубеж
  ``ACCESS-05``: он решает, звать ли модель вообще. Карточка, поглотившая архив,
  до цепочки отвечала ``empty`` при тысяче записей в этом архиве.

ПОЧЕМУ ДАННЫЕ БЕРУТСЯ У СИДА, А НЕ СОЧИНЯЮТСЯ
----------------------------------------------

Тот же довод, что в ``test_history_feed``: лента, фрагменты и их провенанс
существуют вместе, и самодельная пара строк дала бы зелёный узел на наборе, в
котором связь «запись -> фрагмент -> цитата» потеряна. Помеченный факт —
ЕДИНСТВЕННОЕ, что узлы добавляют к сиду, и добавляется он КОМАНДОЙ через шину.
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.ask.store import corpus_state
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.clients.chain import MERGE_CHAIN_MAX_DEPTH, merge_chain
from corecrm.domain.ids import ClientId
from tests.integration import (
    test_agent_feed,
    test_agent_shadow,
    test_auth,
    test_bus,
    test_history_feed,
)
from tests.seed.test_seed_cli import small_dataset

pytestmark = [pytest.mark.slow, pytest.mark.db]

Contour = test_auth.Contour
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
database = test_agent_shadow.database
domain = test_bus.domain
human_actor_with_caps = test_agent_shadow.human_actor_with_caps
agent_user = test_agent_shadow.agent_user
agent_actor_with_caps = test_agent_shadow.agent_actor_with_caps
a_span = test_agent_feed.a_span
AGENT_RECORD = test_agent_feed.RECORD
login = test_auth.login
owner = test_history_feed.owner
seed_client = test_bus.seed_client
send = test_bus.send

Seeded = test_history_feed.Seeded
_seed_client_with_history = test_history_feed._seed_client_with_history


async def _merge(http: AsyncClient, keep: uuid.UUID, absorb: uuid.UUID) -> Any:
    """Объединение через единственный путь записи — шину команд."""
    return await send(
        http,
        "client.merge",
        {"keep_id": str(keep), "absorb_id": str(absorb)},
        key=f"merge-{uuid.uuid4()}",
    )


async def _note(http: AsyncClient, client_id: uuid.UUID, body: str) -> Any:
    """Помеченный факт, положенный КОМАНДОЙ: строка ленты пишется шиной."""
    return await send(
        http,
        "client.add_note",
        {"client_id": str(client_id), "body": body},
        key=f"note-{uuid.uuid4()}",
    )


async def _feed(http: AsyncClient, client_id: uuid.UUID, **params: Any) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _texts(page: dict[str, Any]) -> list[str]:
    """Всё, что страница ленты сказала словами, — для поиска НАЗВАННОГО факта."""
    return [f"{item.get('title') or ''} {item.get('body') or ''}" for item in page["items"]]


def _says(page: dict[str, Any], marker: str) -> bool:
    return any(marker in text for text in _texts(page))


def _mark(what: str) -> str:
    """Метка факта: уникальна на прогон, иначе узел зелен от чужой строки."""
    return f"{what} по заявке {uuid.uuid4().hex[:10]}"


# ---------------------------------------------------------------------------
# Главный узел: факт с поглощённой карточки читается с сохранённой
# ---------------------------------------------------------------------------


async def test_the_surviving_card_reads_the_history_of_the_absorbed_one(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``CLIENT-08`` по духу: спросив сохранённую карточку, человек видит ФАКТ поглощённой.

    Предмет утверждения — НАЗВАННЫЙ факт, а не счётчик. Метка кладётся на
    поглощаемую карточку до объединения, и её отсутствие на сохранённой
    проверяется ДО — иначе узел был бы зелен по построению у продукта, который
    показывает вообще всё.

    Проба срывом: вернуть в ленте предикат одной карточки
    (``e.client_id = %(client_id)s``) — узел краснеет строкой
    «сохранённая карточка не увидела факта поглощённой», то есть ИМЕНЕМ факта.
    """
    keep = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=1)
    await login(client, domain.admin)

    marker = _mark("Отгрузка согласована")
    noted = await _note(client, absorb.client_id, marker)
    assert noted.status_code == 200, noted.text

    before = await _feed(client, keep.client_id, limit=100)
    assert not _says(before, marker), (
        "факт поглощаемой карточки виден на сохранённой ДО объединения — "
        "узел зелен по построению и ничего не доказывает"
    )
    assert _says(await _feed(client, absorb.client_id, limit=100), marker), (
        "факт не доехал до ленты собственной карточки — проверять нечего"
    )

    done = await _merge(client, keep.client_id, absorb.client_id)
    assert done.status_code == 200, done.text

    after = await _feed(client, keep.client_id, limit=100)
    assert _says(after, marker), (
        f"сохранённая карточка не увидела факта поглощённой: метки {marker!r} нет "
        f"в ленте. История поглощённой остаётся на ней ФИЗИЧЕСКИ (append-only), и "
        f"единственный способ выполнить CLIENT-07 по духу — разрешить "
        f"merged_into_id на чтении"
    )


async def test_the_link_into_the_absorbed_history_resolves_from_the_surviving_card(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Факт со ССЫЛКОЙ: ``?span=`` поглощённой карточки открывает окно с АДРЕСА сохранённой.

    Ценность продукта — «ответ по всей истории СО ССЫЛКАМИ НА ИСТОЧНИКИ». Факт,
    который видно, но на который нечем сослаться, ей не отвечает: именно так
    выглядел бы продукт, разрешивший цепочку в странице и не разрешивший её в
    разрешении адресов.

    Проба срывом: вернуть одиночный предикат в ``_SPAN_SQL`` — окно вырождается
    в обычную первую страницу, ``span`` приезжает ``null``, узел красен.
    """
    keep = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=1)
    target = absorb.spans[0]
    await login(client, domain.admin)

    missed = await _feed(client, keep.client_id, span=str(target.id), limit=20)
    assert missed["span"] is None, (
        "фрагмент чужой карточки резолвится ДО объединения — значит узел мерит не то"
    )

    done = await _merge(client, keep.client_id, absorb.client_id)
    assert done.status_code == 200, done.text

    window = await _feed(client, keep.client_id, span=str(target.id), limit=20)
    assert window["span"] is not None, (
        f"ссылка на фрагмент {target.id} поглощённой карточки не резолвится с адреса "
        f"сохранённой: факт виден, а проверить его нечем"
    )
    assert window["span"]["quote"], "фрагмент разрешился без цитаты — ссылка пустая"
    assert window["target_index"] is not None, "окно вокруг цели не построено"


async def test_the_coverage_pair_follows_the_same_chain_as_the_feed(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Шкала и лента говорят об ОДНОМ архиве — иначе это ``WR-04`` второй раз.

    Строка охвата панели вопроса («N событий с марта 2023») считается отдельным
    запросом. Разреши цепочку в ленте и не разреши в шкале — на одном экране
    окажутся два утверждения об архиве, и проверить их будет нечем.
    """
    keep = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=1)
    await login(client, domain.admin)

    async def scale(card: uuid.UUID) -> dict[str, Any]:
        answer = await client.get(f"/api/clients/{card}/history-scale")
        assert answer.status_code == 200, answer.text
        body: dict[str, Any] = answer.json()
        return body

    own = await scale(keep.client_id)
    theirs = await scale(absorb.client_id)
    assert own["event_count"] == keep.events and theirs["event_count"] == absorb.events

    done = await _merge(client, keep.client_id, absorb.client_id)
    assert done.status_code == 200, done.text

    merged = await scale(keep.client_id)
    assert merged["event_count"] >= own["event_count"] + theirs["event_count"], (
        f"шкала сохранённой карточки не выросла на архив поглощённой: "
        f"{merged['event_count']} против {own['event_count']} + {theirs['event_count']}. "
        f"Лента показывает один архив, строка охвата — другой (WR-04)"
    )
    assert merged["oldest_at"] is not None


async def test_the_absorbed_card_still_reads_only_its_own_history(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """НАПРАВЛЕНИЕ обхода: вниз по ``merged_into_id``, а не вверх.

    Поглощённая карточка остаётся достижимой навсегда (``P10-22``) и обязана
    остаться СОБОЙ: своей историей и пометкой об объединении. Обход вверх по
    ссылке подмешал бы ей историю сохранённой — то есть показал бы чужие записи
    на карточке, которая объявила себя объединённой.

    Проба срывом: соединить рекурсию как ``chain.id = c.merged_into_id``
    (вверх) — узел краснеет чужой меткой в ленте поглощённой.
    """
    keep = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=1)
    await login(client, domain.admin)

    marker = _mark("Счёт выставлен")
    assert (await _note(client, keep.client_id, marker)).status_code == 200

    done = await _merge(client, keep.client_id, absorb.client_id)
    assert done.status_code == 200, done.text

    theirs = await _feed(client, absorb.client_id, limit=100)
    assert not _says(theirs, marker), (
        f"на ленте поглощённой карточки появился факт сохранённой ({marker!r}): "
        f"обход цепочки пошёл ВВЕРХ по ссылке"
    )


async def test_the_revert_separates_the_two_histories_again(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Обратимость — про то, что ВИДИТ человек, а не только про строки.

    Откат снимает признак поглощения, и чтение обязано разойтись обратно ТЕМ ЖЕ
    действием: ни одна строка при этом не двигалась ни туда, ни обратно, и
    именно поэтому объединение остаётся ``REVERSIBLE``.
    """
    keep = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=1)
    await login(client, domain.admin)

    marker = _mark("Претензия закрыта")
    assert (await _note(client, absorb.client_id, marker)).status_code == 200

    done = await _merge(client, keep.client_id, absorb.client_id)
    assert done.status_code == 200, done.text
    assert _says(await _feed(client, keep.client_id, limit=100), marker)

    undone = await send(
        client,
        "action.revert",
        {"action_id": done.json()["action_id"], "subject_id": str(keep.client_id)},
        key=f"revert-{uuid.uuid4()}",
    )
    assert undone.status_code == 200, undone.text

    assert not _says(await _feed(client, keep.client_id, limit=100), marker), (
        "откат снял признак поглощения, а чтение осталось объединённым: "
        "две ленты не разошлись обратно"
    )
    assert _says(await _feed(client, absorb.client_id, limit=100), marker), (
        "откат унёс факт с его собственной карточки — а ни одна строка не двигалась"
    )


# ---------------------------------------------------------------------------
# Глубина и цикл
# ---------------------------------------------------------------------------


async def test_a_chain_two_hops_deep_reads_from_the_root(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Цепочка ``C -> B -> A`` собирается КОМАНДАМИ, и корень читает оба звена.

    Порядок несущий и он единственный: ``client.merge`` отказывает, если
    сохраняемая сторона сама поглощена (``KEEP_IS_MERGED``), поэтому сперва
    ``C`` уходит в ``B``, и только потом ``B`` — в ``A``. Собрать это состояние
    записью в колонку значило бы доказать достижимость того, чего продукт не
    производит.

    Проба срывом: заменить рекурсивный обход одним соединением — узел краснеет
    отсутствием метки ДАЛЬНЕГО звена при живой метке ближнего.
    """
    first = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    second = _seed_client_with_history(owner, domain, small_dataset(), index=1)
    third = _seed_client_with_history(owner, domain, small_dataset(), index=2)
    await login(client, domain.admin)

    near = _mark("Ближнее звено")
    far = _mark("Дальнее звено")
    assert (await _note(client, second.client_id, near)).status_code == 200
    assert (await _note(client, third.client_id, far)).status_code == 200

    step_one = await _merge(client, second.client_id, third.client_id)
    assert step_one.status_code == 200, step_one.text
    step_two = await _merge(client, first.client_id, second.client_id)
    assert step_two.status_code == 200, step_two.text

    page = await _feed(client, first.client_id, limit=100)
    assert _says(page, near), f"корень не увидел ближнего звена: {near!r}"
    assert _says(page, far), (
        f"корень не увидел ДАЛЬНЕГО звена ({far!r}) при живом ближнем: обход "
        f"цепочки не рекурсивный, а одношаговый"
    )


async def test_a_cycle_written_straight_into_the_column_does_not_hang_the_read(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Цикл ``A -> B -> A`` останавливает обход, а не чтение.

    Командой такой цикл не собирается (``KEEP_IS_MERGED``), но ``merged_into_id``
    — обычная колонка с правом ``update`` у прикладной роли, и ``CHECK`` ревизии
    ``0039`` запрещает только самоссылку на ``id``. Рекурсия по такому графу без
    защиты не заканчивается НИКОГДА — то есть лента висит вместо ответа.

    Защиту держит ``CYCLE id SET looped USING trail``, а не счётчик. Проба
    срывом снимает эту строку — и узел НЕ КРАСНЕЕТ, а ВИСНЕТ; прогонять её
    следует с ``statement_timeout``, иначе останавливать придётся процесс.
    Поэтому утверждение здесь двойное: обход закончился И вернул ровно две
    карточки, а не бесконечный их повтор.
    """
    left = seed_client(owner, domain)
    right = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (right, domain.tenant_id, "ООО «Кольцо»", "Кольцо", domain.admin.user_id),
    )
    for absorbed, into in ((left, right), (right, left)):
        owner.execute(
            "update public.client set merged_into_id = %s, merged_at = now() where id = %s",
            (into, absorbed),
        )

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:read")
    async with database.unit_of_work(actor) as uow:
        chain = await merge_chain(uow, ClientId(left))

    assert chain[0] == str(left), "корень обязан стоять первым при любом графе"
    assert sorted(chain) == sorted({str(left), str(right)}), (
        f"обход по циклу вернул {chain}: защита от повтора не сработала, и "
        f"единственная причина, по которой узел дошёл до этой строки, — везение"
    )


async def test_the_depth_limit_refuses_instead_of_truncating(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Предел глубины ОТКАЗЫВАЕТ, и отказ этот наблюдаем ДО предела тоже.

    Обрезанная цепочка есть частичная история, выглядящая полной, — ровно тот
    дефект, ради которого цепочка вообще разрешается. Узел собирает цепочку
    глубиной РОВНО ``MERGE_CHAIN_MAX_DEPTH`` (законное состояние) и убеждается,
    что она читается ЦЕЛИКОМ: рекурсия разворачивается на звено глубже предела
    именно затем, чтобы законная глубина не отказывала наравне с патологической.

    Цепочка собирается записью в колонку, а не командами: шестьдесят четыре
    объединения через шину — это шестьдесят четыре транзакции ради утверждения
    о рекурсии, и предмет узла от этого не изменился бы.
    """
    cards = [seed_client(owner, domain)]
    for step in range(MERGE_CHAIN_MAX_DEPTH):
        card = uuid.uuid4()
        owner.execute(
            "insert into public.client"
            " (id, tenant_id, legal_name, short_name, responsible_user_id)"
            " values (%s, %s, %s, %s, %s)",
            (card, domain.tenant_id, f"ООО «Звено {step}»", f"Звено {step}", domain.admin.user_id),
        )
        owner.execute(
            "update public.client set merged_into_id = %s, merged_at = now() where id = %s",
            (cards[-1], card),
        )
        cards.append(card)

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:read")
    async with database.unit_of_work(actor) as uow:
        chain = await merge_chain(uow, ClientId(cards[0]))

    assert len(chain) == len(cards), (
        f"цепочка глубиной ровно {MERGE_CHAIN_MAX_DEPTH} прочиталась не целиком: "
        f"{len(chain)} звеньев вместо {len(cards)}. Законная глубина отказывает "
        f"наравне с патологической"
    )


# ---------------------------------------------------------------------------
# ASK: рубеж `ACCESS-05` знает про цепочку
# ---------------------------------------------------------------------------


async def test_the_question_panel_sees_the_absorbed_archive(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """``corpus_state`` сохранённой карточки — ``ready``, а не ``empty``.

    Это РУБЕЖ, а не украшение: ``api/ask.py`` по этому состоянию решает, звать
    ли модель вообще (``ACCESS-05``, ``D-48``). Карточка без собственного
    архива, поглотившая карточку с архивом, до цепочки отвечала ``empty`` — то
    есть панель вопроса отказывалась отвечать по истории, которую лента на том
    же экране показывает.

    Пустая карточка берётся намеренно: у карточки со своими фрагментами узел был
    бы ``ready`` и ДО объединения, то есть зелен по построению.
    """
    keep = seed_client(owner, domain)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    # Фрагменты сида лежат с версией нарезки сида, а `corpus_state` спрашивает
    # про АКТИВНУЮ (`D-05`): без строки активной версии узел мерил бы «архив
    # есть» вместо «по архиву есть чем отвечать», то есть половину рубежа.
    borrowed = absorb.spans[0]
    owner.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, %s, %s, %s, %s, %s, 'observed', %s, %s, %s, %s)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            borrowed.source_kind,
            borrowed.source_id,
            borrowed.ord,
            ACTIVE_CHUNKER_VERSION,
            absorb.client_id,
            borrowed.char_from,
            borrowed.char_to,
            borrowed.quote,
            borrowed.text,
        ),
    )

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:read")
    async with database.unit_of_work(actor) as uow:
        assert await corpus_state(uow, ClientId(keep)) == "empty", (
            "у пустой карточки уже есть корпус — узел зелен по построению"
        )

    await login(client, domain.admin)
    done = await _merge(client, keep, absorb.client_id)
    assert done.status_code == 200, done.text

    async with database.unit_of_work(actor) as uow:
        state = await corpus_state(uow, ClientId(keep))
    assert state == "ready", (
        f"панель вопроса на сохранённой карточке отвечает {state!r} при живом архиве "
        f"поглощённой: рубеж ACCESS-05 не знает про цепочку, и модель не позовут"
    )


async def test_the_chain_of_an_unmerged_card_is_the_card_itself(
    domain: Contour, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Правка — чистое ДОБАВЛЕНИЕ: у карточки без объединений скоуп прежний.

    Корень стоит в ответе безусловно, поэтому невидимая и несуществующая
    карточка дают ОДИН И ТОТ ЖЕ скоуп из одного элемента — ровно тот предикат,
    который стоял в запросах до цепочки (``D-18``, правило 4).
    """
    alone = seed_client(owner, domain)
    nobody = uuid.uuid4()

    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, "client:read")
    async with database.unit_of_work(actor) as uow:
        assert await merge_chain(uow, ClientId(alone)) == (str(alone),)
        assert await merge_chain(uow, ClientId(nobody)) == (str(nobody),), (
            "несуществующая карточка дала не тот скоуп, что невидимая: "
            "цепочка стала оракулом существования"
        )


# ---------------------------------------------------------------------------
# Потребители того же корпуса: проверяющий предложения и команды со ссылкой
# ---------------------------------------------------------------------------


async def test_a_fact_from_the_absorbed_card_does_not_refuse_the_whole_agent_turn(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
) -> None:
    """``CR-01``: проверяющий предложения сверяется со СКОУПОМ хода, а не с одной карточкой.

    Корпус хода строится по цепочке (``loop.py``: ``merge_chain`` →
    ``chain_ids``), а ``resolve_facts`` до правки сверялся с одним
    ``trigger.client_id``. ``client.merge`` ``public.content_span`` не переводит,
    поэтому ``subject_id`` фрагмента поглощённой карточки остаётся ЕЁ
    идентификатором — и ход, в чьё окно попал такой фрагмент, отклонялся
    ЦЕЛИКОМ (``ExplanationUnverifiable`` не деградирует до «этот факт
    пропустим»).

    Узел утверждает ОБЕ половины предиката, и вторая половина существеннее
    первой: фрагмент цепочки проходит, фрагмент ПОСТОРОННЕЙ карточки того же
    тенанта — нет. Без второй половины правка была бы неотличима от снятия
    проверки вовсе.

    Проба срывом: вернуть сверку с одним идентификатором
    (``found[span] != str(client_id)``) — узел краснеет
    ``ExplanationUnverifiable`` на фрагменте поглощённой карточки, то есть
    законным ходом, отклонённым целиком.
    """
    from corecrm.app.agent.explanation import ExplanationUnverifiable, resolve_facts

    keep = seed_client(owner, domain)
    absorb = _seed_client_with_history(owner, domain, small_dataset(), index=0)
    stranger = _seed_client_with_history(owner, domain, small_dataset(), index=1)

    absorbed_span = a_span(owner, domain.tenant_id, absorb.client_id, quote="из поглощённой")
    stranger_span = a_span(owner, domain.tenant_id, stranger.client_id, quote="из посторонней")

    await login(client, domain.admin)
    done = await _merge(client, keep, absorb.client_id)
    assert done.status_code == 200, done.text

    actor = agent_actor_with_caps(agent_user, domain.tenant_id, AGENT_RECORD)
    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        chain = list(await merge_chain(uow, ClientId(keep)))
    assert str(absorb.client_id) in chain, (
        "поглощённая карточка не попала в цепочку — узел проверял бы не тот рубеж"
    )
    assert str(stranger.client_id) not in chain

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        facts = await resolve_facts(uow, test_agent_feed.facts_of(1), [str(absorbed_span)], chain)
    assert [fact.span_id for fact in facts] == [absorbed_span], (
        "ход, сославшийся на факт поглощённой карточки, отклонён целиком — при том "
        "что корпус хода собран ПО ЭТОЙ ЖЕ цепочке"
    )

    async with database.unit_of_work(actor, visibility_scope="tenant") as uow:
        with pytest.raises(ExplanationUnverifiable) as refusal:
            await resolve_facts(uow, test_agent_feed.facts_of(1), [str(stranger_span)], chain)
    assert "другого субъекта" in str(refusal.value), (
        f"фрагмент посторонней карточки прошёл проверку: предикат расширили до "
        f"«любой клиент», а не до цепочки. Видно: {refusal.value}"
    )
