"""ACCESS-05: чужой фрагмент по ссылке не резолвится — и это две независимые половины.

**Половина первая, поведенческая.** Deep-link ``?span=<uuid>`` на фрагмент
клиента, которого актор не видит, обязан выглядеть ровно как ссылка на
несуществующий фрагмент: то же тело, байт в байт. Иначе форма ответа отвечает на
вопрос «а такой фрагмент вообще есть?» — то есть становится оракулом
существования (D-18).

**Половина вторая, схемная.** ``public.content_span`` закрыт
RESTRICTIVE-политикой ``visibility`` (ревизия ``0008``): фрагмент невидимого
клиента не виден прикладной роли САМ ПО СЕБЕ, без всякого запроса ленты. До
ревизии таблица была закрыта только тенант-политикой.

Половины проверяются РАЗНЫМИ узлами, и это не педантизм. Запрос ленты
(план ``02-07``) разрешает фрагмент через соединение с ``history_event``, уже
прошедшей свою политику, поэтому первая половина зелена и со снятой политикой на
фрагментах — она защищена другим механизмом. Проверять политику через HTTP
значило бы получить узел, который не краснеет при её снятии, то есть не смотрит
на то, что называет. Второй узел ходит в таблицу напрямую под ролью приложения и
краснеет ровно на снятии политики; вывод обеих проб — в SUMMARY плана.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_auth, test_bus

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Версия нарезки фрагментов обеих карточек — заведомо НЕ активная.
#:
#: Выводится из активной, а не пишется литералом: прежний литерал ``seed-1``
#: однажды совпал бы с активной строкой, и узлы ниже начали бы утверждать про
#: карточку с готовым корпусом то, что обещают утверждать про карточку без него.
STALE_CHUNKER_VERSION: Final = f"before-{ACTIVE_CHUNKER_VERSION}"
assert STALE_CHUNKER_VERSION != ACTIVE_CHUNKER_VERSION


@dataclass(frozen=True, slots=True)
class Card:
    """Карточка с одним письмом, одной записью ленты и одним фрагментом."""

    client_id: uuid.UUID
    span_id: uuid.UUID


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им кладутся данные обеих карточек."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(migrated_db: str, domain: Contour) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ: на владельце-суперпользователе политик нет.

    Пароль ставится единственным местом, которое имеет на это право
    (``conftest.set_role_password`` на ``psycopg.sql``), а не склейкой DDL.
    """
    password = f"ask{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    scheme, _, rest = migrated_db.partition("://")
    host_and_db = rest.rpartition("@")[2] or rest
    with psycopg.connect(f"{scheme}://{APP_ROLE}:{password}@{host_and_db}") as conn:
        yield conn


def _as(conn: psycopg.Connection[TupleRow], contour: Contour, actor: Person) -> None:
    """Те же четыре ``set_config``, что ставит ``adapters/db/uow.py``.

    ``is_local = true`` обязателен: плейн ``SET`` живёт до конца соединения и
    утёк бы в следующий запрос — ровно тот дефект, против которого написан
    ``uow``.
    """
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.visibility_scope', %s, true)",
        (str(contour.tenant_id), str(actor.user_id), "human", "user"),
    )


def _card(
    conn: psycopg.Connection[TupleRow], contour: Contour, responsible: Person, mark: str
) -> Card:
    """Карточка, ответственный за которую — ``responsible``, с одним фрагментом.

    Данные кладёт владелец: строку в чужую видимость прикладная роль записать не
    может по построению — ``WITH CHECK`` той же политики, которую узлы и
    проверяют.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{mark}»", mark, responsible.user_id),
    )

    source_id = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(days=30)
    body = f"Подтверждаем срок поставки по договору {mark}."
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (source_id, contour.tenant_id, client_id, occurred_at, f"Сроки {mark}", body),
    )
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', %s, %s)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            client_id,
            occurred_at,
            source_id,
            f"Сроки {mark}",
            body,
        ),
    )

    span_id = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'email', %s, 0, %s, %s, 'observed', 0, %s, %s, %s)",
        (
            span_id,
            contour.tenant_id,
            source_id,
            STALE_CHUNKER_VERSION,
            client_id,
            len(body),
            body,
            body,
        ),
    )
    return Card(client_id=client_id, span_id=span_id)


@pytest.fixture
def own(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка МЕНЕДЖЕРА — та, которую он видит и с адреса которой ходит."""
    return _card(owner, domain, domain.manager, "Своя")


@pytest.fixture
def foreign(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка АДМИНИСТРАТОРА — невидимая менеджеру.

    Видимость даёт дерево подчинения: менеджер стоит под администратором, то
    есть администратор видит его карточки, а он администраторские — нет. Это
    единственная пара в контуре, у которой «того же тенанта» и «мне видно»
    расходятся, и именно на ней проверяется ACCESS-05.
    """
    return _card(owner, domain, domain.admin, "Чужая")


async def _ask(client: AsyncClient, client_id: uuid.UUID) -> bytes:
    """Тело потока ``POST /api/ask`` целиком, как его увидит браузер.

    Сравниваются именно БАЙТЫ: различие в одном пробеле или в порядке ключей —
    уже наблюдаемое различие, и именно оно становится оракулом (``D-18``).
    """
    response = await client.post(
        "/api/ask", json={"client_id": str(client_id), "question": "Когда приёмка?"}
    )
    assert response.status_code == 200, response.text
    return response.content


async def _reason(client: AsyncClient, client_id: uuid.UUID) -> str:
    """Машинная причина последнего события потока.

    Читается поле ``data`` рамки SSE: тип события лежит ВНУТРИ него, рамка его
    не дублирует (у типа один источник — дискриминатор ``AskEvent``).
    """
    frames = [
        json.loads(line[len("data:") :].strip())
        for line in (await _ask(client, client_id)).decode("utf-8").splitlines()
        if line.startswith("data:") and line[len("data:") :].strip()
    ]
    assert frames, "поток пуст: причины отказа в нём нет вовсе"
    return str(frames[-1]["reason"])


async def test_foreign_span_deeplink(
    client: AsyncClient, domain: Contour, own: Card, foreign: Card
) -> None:
    """Ссылка на фрагмент невидимого клиента = ссылка на несуществующий (ACCESS-05).

    Сравниваются сериализованные ТЕЛА, а не разобранные объекты: различие в
    одном пробеле или в порядке ключей — уже наблюдаемое различие, и именно оно
    становится оракулом. Третий ответ в сравнении — обычная первая страница
    своей карточки: промах обязан быть ЕЮ, а не «пустой лентой с пометкой»,
    иначе сама пометка отвечает на вопрос про существование фрагмента.
    """
    await login(client, domain.manager)

    async def body(**params: str) -> bytes:
        response = await client.get(f"/api/clients/{own.client_id}/history", params=params)
        assert response.status_code == 200, response.text
        return response.content

    plain = await body()
    never = await body(span=str(uuid.uuid4()))
    invisible = await body(span=str(foreign.span_id))

    # Обратная половина: своя ссылка РАЗРЕШАЕТСЯ. Без неё «неотличимо» было бы
    # выполнено и очисткой, которая не резолвит вообще ничего.
    resolved = await body(span=str(own.span_id))

    assert never == invisible == plain, (never[:200], invisible[:200], plain[:200])
    assert resolved != plain, "своя ссылка не разрешилась — узел проверял бы пустоту"


async def test_foreign_client_is_indistinguishable(
    client: AsyncClient, domain: Contour, own: Card, foreign: Card
) -> None:
    """``ACCESS-05``/``D-07``. ``POST /api/ask`` по чужому клиенту = по несуществующему.

    **Право проверяется на уровне КЛИЕНТА и ДО retrieval, и порядок здесь
    несущий.** Воркер читает корпус с видимостью на весь тенант — он
    единственный, кому это законно (``D-19``), — поэтому проверка ПОСЛЕ
    retrieval означала бы, что фрагменты невидимого клиента уже прочитаны, уже
    уехали в промпт и уже, возможно, процитированы. Отсекает API, и отсекает до
    вызова.

    Сравниваются сериализованные ТЕЛА побайтово: различие в одном пробеле или в
    порядке ключей — уже наблюдаемое различие, и именно оно становится оракулом
    существования (``D-18``). Третий ответ в сравнении — свой клиент: без него
    «неотличимо» было бы выполнено и обработчиком, который всем отвечает
    одинаково.
    """
    await login(client, domain.manager)

    never = await _ask(client, uuid.uuid4())
    invisible = await _ask(client, foreign.client_id)
    visible = await _ask(client, own.client_id)

    assert never == invisible, (never[:300], invisible[:300])
    # Обратная половина: СВОЙ клиент отвечает иначе, и с планом `02-27` это
    # стало наблюдаемым прямо здесь. У `own` есть записи ленты и нет спанов
    # активной версии — то есть состояние «архив не нарезан», у которого свой
    # текст. У невидимого клиента записи тоже есть, но политика отфильтровывает
    # их до `where`, поэтому его состояние — «архива нет», как у
    # несуществующего. До плана `02-27` оба состояния назывались одним словом, и
    # эта строка утверждала совпадение ответов — то есть проверяла пустоту.
    assert visible != invisible, (
        "видимая карточка отвечает так же, как невидимая: путь перестал различать "
        "клиентов, и «неотличимо» выполнено обработчиком, который всем отвечает "
        "одинаково"
    )


async def test_the_state_of_the_corpus_never_becomes_an_oracle_of_existence(
    client: AsyncClient, domain: Contour, own: Card, foreign: Card
) -> None:
    """``D-18``. Третье состояние корпуса не выдаёт невидимого клиента.

    План ``02-27`` развёл «архива нет» и «архив не нарезан», и различие
    наблюдаемо: у видимой карточки с записями и без спанов активной версии —
    ``not-indexed``, у пустой — ``empty-history``. **Ровно поэтому узел и
    нужен.** Невидимая карточка ``foreign`` записи ленты ИМЕЕТ — их положил
    владелец, — и покажи сервер на ней ``not-indexed``, состояние стало бы
    ответом на вопрос «а такой клиент вообще есть?».

    Свойство держится не проверкой, а построением: оба запроса состояния идут
    через порт ``UnitOfWork`` под теми же политиками, что и лента, поэтому
    невидимые строки не доходят до ``where``. Узел утверждает результат этого
    построения — и покраснеет, если однажды состояние начнут считать в обход
    политики (владельцем, вторым соединением, кэшем).
    """
    await login(client, domain.manager)

    assert await _reason(client, own.client_id) == "not-indexed", (
        "видимая карточка без спанов активной версии не различается — узел ниже "
        "проверял бы совпадение двух одинаковых состояний"
    )
    assert await _reason(client, foreign.client_id) == "empty-history"
    assert await _reason(client, uuid.uuid4()) == "empty-history"


async def test_a_dialogue_is_not_opened_for_a_client_that_cannot_be_seen(
    client: AsyncClient,
    domain: Contour,
    own: Card,
    foreign: Card,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Побайтовое совпадение мало: важно, что чужой клиент не оставил СЛЕДА.

    Узел выше доказывает, что ответы неразличимы. Этот — что за неразличимым
    ответом нет записи в ``app.ask_session``: строка о том, что кто-то
    спрашивал про невидимого клиента, сама по себе была бы утверждением о его
    существовании, и жила бы она в базе, а не в ответе.
    """
    await login(client, domain.manager)
    await client.post(
        "/api/ask", json={"client_id": str(foreign.client_id), "question": "Когда приёмка?"}
    )

    # Считает ВЛАДЕЛЕЦ, то есть мимо RLS: «ноль строк под ролью приложения»
    # было бы выполнено и политикой, которая просто прячет запись от автора.
    # Здесь утверждается, что строки не существует вовсе.
    rows = owner.execute(
        "select count(*) from app.ask_session where client_id = %s", (foreign.client_id,)
    ).fetchone()
    assert rows is not None and int(rows[0]) == 0, (
        "диалог по невидимому клиенту заведён: строка в app.ask_session — это "
        "утверждение о его существовании"
    )


async def test_a_foreign_span_is_invisible_to_the_app_role_itself(
    app_conn: psycopg.Connection[TupleRow], domain: Contour, own: Card, foreign: Card
) -> None:
    """Политика на ``content_span`` — сама по себе, без запроса ленты.

    **Это единственный узел, который краснеет при снятии RESTRICTIVE-политики.**
    Поверхность ленты защищена вторым механизмом (соединением с
    ``history_event``), поэтому проверять политику через HTTP значило бы завести
    узел, зелёный ровно тогда, когда защиты нет.

    Смысл проверки прямой: любой БУДУЩИЙ потребитель таблицы — индексатор фазы 2,
    приёмник почты фазы 3 — получит границу видимости в базе, а не в
    договорённости писать джойн.
    """
    _as(app_conn, domain, domain.manager)

    visible = app_conn.execute(
        "select id from public.content_span where id = any(%s) order by id",
        ([own.span_id, foreign.span_id],),
    ).fetchall()

    assert [row[0] for row in visible] == [own.span_id], (
        "фрагмент невидимого клиента доступен прикладной роли: "
        "RESTRICTIVE-политика visibility на public.content_span не работает"
    )


async def test_the_span_of_a_visible_card_stays_readable_for_its_owner(
    app_conn: psycopg.Connection[TupleRow], domain: Contour, own: Card, foreign: Card
) -> None:
    """Обратная сторона: администратор видит ОБА фрагмента.

    Политика, отказывающая всем, прошла бы предыдущий узел. Здесь проверяется,
    что она отказывает избирательно — по дереву подчинения, а не по факту
    существования.
    """
    _as(app_conn, domain, domain.admin)

    visible = app_conn.execute(
        "select count(*) from public.content_span where id = any(%s)",
        ([own.span_id, foreign.span_id],),
    ).fetchone()

    assert visible is not None and int(visible[0]) == 2, visible


async def test_the_app_role_cannot_write_a_span_into_a_card_it_cannot_see(
    app_conn: psycopg.Connection[TupleRow], domain: Contour, foreign: Card
) -> None:
    """``WITH CHECK`` половина политики: спрятать фрагмент от себя нельзя.

    Без неё приложение могло бы записать строку в чужой скоуп и не увидеть её —
    то есть создать фрагмент, которого для него не существует, но который
    существует для соседа.
    """
    _as(app_conn, domain, domain.manager)

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute(
            "insert into public.content_span"
            " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
            "  record_class, char_from, char_to, quote, text)"
            " values (%s, %s, 'email', %s, 0, 'seed-1', %s, 'observed', 0, 6, %s, %s)",
            (
                uuid.uuid4(),
                domain.tenant_id,
                uuid.uuid4(),
                foreign.client_id,
                "Цитата",
                "Цитата в чужой скоуп",
            ),
        )
    app_conn.rollback()
