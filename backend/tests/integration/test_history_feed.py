"""Лента истории клиента: класс записи, курсор, дифф и контракт отката.

Данные берутся у **сида**, а не сочиняются в фикстуре. Причина конкретная:
`CLIENT-04` требует, чтобы в ленте были видны обе стороны различия, а «обе
стороны» существуют ровно потому, что сид их порождает (`01-10`: заметки класса
`derived` авторизованы служебной учёткой агента). Тест на самодельных двух
строках был бы зелёным и на наборе, в котором `derived` исчез.

Строки одного клиента сида перетенантируются в тестовый контур: `history_event`
не имеет внешнего ключа на актора (ревизия `0003`), поэтому переносится ровно то,
что читает лента, — карточка и её записи.

Все проверки идут через HTTP настоящего приложения: лента — это **ответ**, и
свойства D-18 (нет счётчиков, невидимое неотличимо от несуществующего) живут в
форме ответа, а не в выборке.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from psycopg.types.json import Json

from corecrm.app.chunking import clean_body
from corecrm.app.queries.history_feed import PREVIEW_LIMIT
from corecrm.seed.generator import Dataset, InteractionRow, SpanRow
from tests.integration import test_auth, test_bus
from tests.seed.test_seed_cli import small_dataset

Contour = test_auth.Contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
send = test_bus.send

pytestmark = [pytest.mark.slow, pytest.mark.db]


@dataclass(frozen=True, slots=True)
class Seeded:
    """Клиент сида, перенесённый в тестовый контур вместе со своей лентой."""

    client_id: uuid.UUID
    events: int
    record_classes: frozenset[str]

    #: Письма и документы этого клиента — ровно те строки ``public.interaction``,
    #: на которые ссылаются записи ленты с ``source_kind='interaction'``. Нужны,
    #: чтобы утверждать про ленту не «что-то непустое», а совпадение с
    #: ИСТОЧНИКОМ: тема, отправитель и сырое тело сверяются со строкой, из
    #: которой они пришли.
    interactions: tuple[InteractionRow, ...] = ()

    #: Фрагменты источников этого клиента. Без них ссылка на фрагмент
    #: (``?span=``) резолвилась бы «в никуда» и узел `ASK-03` проверял бы форму
    #: промаха вместо формы попадания.
    spans: tuple[SpanRow, ...] = ()


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им кладутся данные и им же смотрят в журнал."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _seed_client_with_history(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    dataset: Dataset,
    index: int = 0,
) -> Seeded:
    """Перенести клиента сида и все его записи ленты в контур теста.

    ``index`` существует ради узлов, которым нужны ДВЕ карточки: ссылка на
    фрагмент чужой карточки обязана промахиваться так же, как ссылка на
    несуществующий фрагмент, и проверить это на одной карточке нечем.

    Акторы перевешиваются на людей контура: у ``history_event`` нет внешнего
    ключа на актора, но подпись записи собирается соединением с ``app.app_user``,
    и без живого человека проверка «в ленте видно, КТО это сделал» была бы
    вакуумной.
    """
    source = dataset.clients[index]
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, kpp, ogrn, legal_address,"
        "  responsible_user_id, last_activity_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            client_id,
            contour.tenant_id,
            source.legal_name,
            source.short_name,
            source.inn,
            source.kpp,
            source.ogrn,
            source.legal_address,
            contour.admin.user_id,
            source.last_activity_at,
        ),
    )

    # Контакты и взаимодействия переносятся ВМЕСТЕ с лентой, а не вместо неё:
    # запись ленты про письмо ссылается на строку `public.interaction` своим
    # `source_id`, и без источника узлы про тему, отправителя и сырое тело
    # проверяли бы форму ответа на пустых полях — то есть были бы зелёными на
    # ленте, потерявшей связь с перепиской.
    contacts = [row for row in dataset.contacts if row.client_id == source.id]
    assert contacts, "у первого клиента сида нет ни одного контактного лица"
    for contact in contacts:
        conn.execute(
            "insert into public.contact"
            " (id, tenant_id, client_id, full_name, role_title, created_at)"
            " values (%s, %s, %s, %s, %s, %s)",
            (
                contact.id,
                contour.tenant_id,
                client_id,
                contact.full_name,
                contact.role_title,
                contact.created_at,
            ),
        )

    interactions = tuple(row for row in dataset.interactions if row.client_id == source.id)
    assert interactions, "у первого клиента сида нет ни одного взаимодействия"
    for letter in interactions:
        conn.execute(
            "insert into public.interaction"
            " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
            "  subject, body, record_class, external_id, created_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                letter.id,
                contour.tenant_id,
                client_id,
                letter.contact_id,
                letter.channel,
                letter.direction,
                letter.occurred_at,
                letter.subject,
                letter.body,
                letter.record_class,
                letter.external_id,
                letter.created_at,
            ),
        )

    actors = {
        "human": contour.admin.user_id,
        "agent": contour.manager.user_id,
        "system": None,
    }

    notes = [row for row in dataset.notes if row.client_id == source.id]
    assert notes, "у первого клиента сида нет ни одной заметки"
    for note in notes:
        conn.execute(
            "insert into public.note"
            " (id, tenant_id, client_id, author_user_id, body, record_class,"
            "  occurred_at, created_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                note.id,
                contour.tenant_id,
                client_id,
                actors["human" if note.record_class == "observed" else "agent"],
                note.body,
                note.record_class,
                note.occurred_at,
                note.created_at,
            ),
        )

    # `subject_id` — КАРТОЧКА КОНТУРА, а не клиент сида: ревизия `0008` закрыла
    # `public.content_span` RESTRICTIVE-политикой `app.can_see('client',
    # subject_id, …)`, и фрагмент с пустым или чужим субъектом стал бы невидим
    # прикладной роли. Узлы этого модуля читают фрагменты через HTTP, то есть
    # ровно под ней: пропустить колонку значило бы получить «ссылка не
    # резолвится» вместо «ссылка ведёт в цитату», причём на всех узлах разом.
    sources = {row.id for row in interactions} | {row.id for row in notes}
    spans = tuple(row for row in dataset.spans if row.source_id in sources)
    assert spans, "у первого клиента сида нет ни одного фрагмента"
    for span in spans:
        conn.execute(
            "insert into public.content_span"
            " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
            "  record_class, char_from, char_to, page, quote, text, created_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                span.id,
                contour.tenant_id,
                span.source_kind,
                span.source_id,
                span.ord,
                span.chunker_version,
                client_id,
                span.record_class,
                span.char_from,
                span.char_to,
                span.page,
                span.quote,
                span.text,
                span.created_at,
            ),
        )

    events = [row for row in dataset.history_events if row.client_id == source.id]
    assert events, "у первого клиента сида нет ни одной записи ленты"

    for row in events:
        conn.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, source_kind, source_id,"
            "  actor_kind, actor_id, record_class, title, body, payload)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                uuid.uuid4(),
                contour.tenant_id,
                client_id,
                row.occurred_at,
                row.source_kind,
                row.source_id,
                row.actor_kind,
                actors[row.actor_kind],
                row.record_class,
                row.title,
                row.body,
                Json(dict(row.payload)),
            ),
        )

    return Seeded(
        client_id=client_id,
        events=len(events),
        record_classes=frozenset(row.record_class for row in events),
        interactions=interactions,
        spans=spans,
    )


@pytest.fixture
def seeded(domain: Contour, owner: psycopg.Connection[TupleRow]) -> Seeded:
    return _seed_client_with_history(owner, domain, small_dataset())


@pytest.fixture
def neighbour(domain: Contour, owner: psycopg.Connection[TupleRow]) -> Seeded:
    """Вторая карточка того же контура — источник «чужих» фрагментов."""
    return _seed_client_with_history(owner, domain, small_dataset(), index=1)


async def _feed(http: AsyncClient, client_id: uuid.UUID, **params: Any) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _source(http: AsyncClient, client_id: uuid.UUID, event_id: str) -> dict[str, Any]:
    response = await http.get(f"/api/clients/{client_id}/history/{event_id}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ---------------------------------------------------------------------------
# CLIENT-02 / D-59 / D-63: письмо — запись ТОЙ ЖЕ ленты
# ---------------------------------------------------------------------------


async def test_interaction_in_feed(client: AsyncClient, domain: Contour, seeded: Seeded) -> None:
    """`CLIENT-02`: письма лежат в одной хронологии с заметками и действиями.

    Утверждается не «эндпоинт писем отвечает», а отсутствие второго списка:
    записи `interaction` и `note` приходят вперемешку одной страницей, в одном
    порядке, без параметра вида. Фильтра по каналу нет и быть не может (D-64) —
    вкладки по каналам под другим именем.
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=100)

    kinds = [item["source_kind"] for item in page["items"]]
    assert "interaction" in kinds, "письма сида не доехали до ленты"
    assert "note" in kinds, "в выборке нет заметок — сравнивать не с чем"

    letters = [index for index, kind in enumerate(kinds) if kind == "interaction"]
    notes = [index for index, kind in enumerate(kinds) if kind == "note"]
    assert min(letters) < max(notes) and min(notes) < max(letters), (
        f"письма и заметки идут двумя непересекающимися блоками — это две ленты, а не одна: {kinds}"
    )

    moments = [datetime.fromisoformat(item["occurred_at"]) for item in page["items"]]
    assert moments == sorted(moments, reverse=True), "лента не в обратной хронологии"


async def test_a_letter_carries_subject_sender_direction_and_a_clean_preview(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`D-63`: набор полей свёрнутой строки письма — тот же, что у augmentation.

    Превью считается по ЧИСТОМУ телу: цитирование треда и подпись в него не
    попадают. Без этого человек в ленте видел бы одно, а модель получала бы
    другое, и «почему это нашлось» осталось бы загадкой.
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=100)

    letters = [item for item in page["items"] if item["source_kind"] == "interaction"]
    assert letters, "в ленте нет ни одного письма"

    subjects = {row.subject for row in seeded.interactions}
    directions = {row.direction for row in seeded.interactions}
    assert len(directions) > 1, "у сида одно направление — различать нечего"

    for item in letters:
        assert item["subject"] in subjects, item
        assert item["direction"] in directions, item
        assert item["sender"], f"у письма нет отправителя: {item}"

        preview = item["body"]
        assert preview, f"у письма пустое превью: {item}"
        assert "\n" not in preview, "превью не однострочное"
        assert not preview.lstrip().startswith(">"), f"превью из цитаты треда: {preview}"
        assert "С уважением," not in preview, f"превью из подписи: {preview}"

    # Направление отдаётся ЗНАЧЕНИЕМ домена: строку интерфейса подставляет
    # `lib/copy.ts`, второго источника строк в бэкенде не заводится.
    assert {item["direction"] for item in letters} <= {"in", "out", "internal"}
    assert not any(item["direction"] in {"входящее", "исходящее"} for item in letters), (
        "бэкенд отдал строку интерфейса вместо значения домена"
    )


#: Письмо, на котором ДВЕ реализации очистки расходятся.
#:
#: Первая непустая строка — разделитель Outlook, то есть маркер шума, который
#: прежняя форма (только `^\\s*>`) не распознавала вовсе: она отдала бы этот
#: разделитель превью. Общий ``clean_body`` обрывается на нём, и чистого тела у
#: письма нет — как не будет и спанов в индексе. Цитата ниже стоит намеренно:
#: без неё письмо не различало бы две реализации по второй строке.
DIVERGING_BODY = (
    "-----Исходное сообщение-----\n"
    "От: Иван Петров <ivan@example.test>\n"
    "\n"
    "> Подтвердите, пожалуйста, срок приёмки этапа 2.\n"
)


def _expected_preview(raw: str) -> str | None:
    """Каким обязано быть превью письма — посчитано ОБЩИМ ``clean_body``.

    Правило не повторяется здесь текстом: повторённое, оно разошлось бы с
    оригиналом на первой правке, и узел продолжал бы зеленеть, проверяя свою
    копию. Повторён только СОСТАВ превью — «первая непустая строка чистого
    тела», — то есть ровно то утверждение, которое узел и делает.
    """
    clean = clean_body(raw)
    first = next((line for line in clean.splitlines() if line.strip()), "")
    return first.strip()[:PREVIEW_LIMIT] or None


async def test_the_preview_is_the_first_line_of_the_shared_clean_body(
    client: AsyncClient,
    domain: Contour,
    seeded: Seeded,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """`D-63`: правило очистки тела в продукте ОДНО.

    Ожидание считается тем же ``clean_body``, которым режет спаны индексатор, —
    не повторено здесь текстом. Повторённое правило разошлось бы с оригиналом на
    первой правке, и узел продолжал бы зеленеть, проверяя свою копию.

    В контур подсажено письмо, на котором прежняя форма (обрыв только по
    ``^\\s*>``) и общий ``clean_body`` дают РАЗНОЕ: первая непустая строка —
    разделитель Outlook. Без него узел был бы зелёным и на прежней реализации,
    то есть не проверял бы того, ради чего заведён.
    """
    diverging = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(days=3)
    owner.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (
            diverging,
            domain.tenant_id,
            seeded.client_id,
            occurred_at,
            "Пересланное письмо",
            DIVERGING_BODY,
        ),
    )
    owner.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', %s, %s)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            seeded.client_id,
            occurred_at,
            diverging,
            "Пересланное письмо",
            DIVERGING_BODY,
        ),
    )

    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=100)
    letters = [item for item in page["items"] if item["source_kind"] == "interaction"]
    assert letters

    bodies = {row.id: row.body for row in seeded.interactions}
    bodies[diverging] = DIVERGING_BODY

    checked = 0
    for item in letters:
        source = await _source(client, seeded.client_id, item["id"])
        raw = source["raw_body"]
        assert raw is not None
        assert item["body"] == _expected_preview(raw), (
            item["subject"],
            item["body"],
            _expected_preview(raw),
        )
        checked += 1

    assert checked == len(letters)

    # Расхождение действительно наблюдаемо: у подсаженного письма чистого тела
    # нет, а прежняя форма показала бы разделитель Outlook.
    forwarded = [item for item in letters if item["subject"] == "Пересланное письмо"]
    assert len(forwarded) == 1, forwarded
    assert forwarded[0]["body"] is None, forwarded[0]
    assert clean_body(DIVERGING_BODY) == "", "письмо-канарейка перестало различать реализации"


async def test_a_letter_keeps_a_system_actor(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """Отправитель — отдельное поле, а не подмена актора (`UI-SPEC` § Экран 10).

    Письмо, приехавшее каналом, человека-АКТОРА за собой не имеет. Выдать
    отправителя за актора значило бы сказать, что кто-то из CRM это сделал.
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=100)

    letters = [item for item in page["items"] if item["source_kind"] == "interaction"]
    assert letters
    assert all(item["actor"]["kind"] == "system" for item in letters), letters
    assert all(item["actor"]["name"] is None for item in letters), letters
    assert all(item["sender"] for item in letters), "отправитель потерян вместе с актором"


async def test_the_source_of_a_letter_is_the_raw_body_in_full(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`CLIENT-03`: раскрытие отдаёт исходник ЦЕЛИКОМ.

    Утверждается совпадение с источником побайтово, а не «в ответе что-то
    длинное»: обрезка исходника противоречит сути аудита, а «длинное» осталось
    бы зелёным на теле, у которого срезали подпись.

    Отдельно утверждается, что в наборе есть письмо с цитированием треда и
    письмо с подписью — иначе первое утверждение выполнялось бы на данных, у
    которых нечего терять.
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=100)

    letters = [item for item in page["items"] if item["source_kind"] == "interaction"]
    assert letters

    seen: list[str] = []
    for item in letters:
        source = await _source(client, seeded.client_id, item["id"])
        assert source["source_kind"] == "interaction"
        assert source["subject"] == item["subject"]
        assert source["sender"] == item["sender"]
        assert source["direction"] == item["direction"]
        assert source["raw_body"], f"исходник письма пуст: {source}"
        # Чистое тело — ПРЕФИКС сырого (`02-RESEARCH` § Pattern 4). Инвариант
        # проверяется здесь, потому что именно на нём держится подсветка по
        # `char_from`/`char_to` без второй копии текста.
        assert source["raw_body"].startswith(item["body"]), (source["raw_body"][:120], item["body"])
        seen.append(source["raw_body"])

    assert sorted(seen) == sorted(row.body for row in seeded.interactions), (
        "исходники ленты разошлись со строками public.interaction"
    )
    assert any("\n> " in body or body.startswith("> ") for body in seen), (
        "ни в одном исходнике нет цитирования треда — обрезать было бы нечего"
    )
    assert any("С уважением," in body for body in seen), (
        "ни в одном исходнике нет подписи — обрезать было бы нечего"
    )


async def test_a_source_that_is_not_visible_looks_exactly_like_one_that_never_existed(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`D-18`, правило 4: одна форма отказа на обе причины.

    Запись чужого (невидимого) клиента и запись, которой никогда не было, дают
    побайтово одинаковый ответ. Различие формулировок стало бы оракулом
    существования.
    """
    await login(client, domain.admin)

    never = await client.get(f"/api/clients/{seeded.client_id}/history/{uuid.uuid4()}")
    # Тот же идентификатор записи, но спрошенный у ДРУГОЙ карточки: строка
    # существует, но этой карточке не принадлежит.
    page = await _feed(client, seeded.client_id, limit=1)
    elsewhere = await client.get(f"/api/clients/{uuid.uuid4()}/history/{page['items'][0]['id']}")

    assert never.status_code == elsewhere.status_code == 404
    assert never.content == elsewhere.content, (never.text, elsewhere.text)


# ---------------------------------------------------------------------------
# CLIENT-04: класс записи присутствует, и обе стороны различия существуют
# ---------------------------------------------------------------------------


def test_the_seed_itself_carries_both_record_classes() -> None:
    """Половина `CLIENT-04`, которую нельзя проверить через ленту.

    Лента честно отдаёт то, что лежит в таблице. Если сид перестанет порождать
    `derived`, узел ниже останется зелёным на одном классе — а различие,
    невидимое в демонстрационном контуре, эквивалентно его отсутствию
    (`01-UI-SPEC § Класс записи`: «оба состояния обязаны быть отрисованы и видимы
    в сиде — иначе CLIENT-04 останется декларацией»).
    """
    classes = {row.record_class for row in small_dataset().history_events}
    assert classes == {"observed", "derived"}, classes


async def test_record_class_present(client: AsyncClient, domain: Contour, seeded: Seeded) -> None:
    """Строка `CLIENT-04`: класс есть у КАЖДОГО элемента, и в выборке оба значения."""
    await login(client, domain.admin)

    page = await _feed(client, seeded.client_id, limit=100)

    assert page["items"], "лента клиента сида оказалась пустой"
    assert all("record_class" in item for item in page["items"])
    assert all(item["record_class"] in {"observed", "derived"} for item in page["items"])
    assert {item["record_class"] for item in page["items"]} == {"observed", "derived"}
    assert seeded.record_classes == {"observed", "derived"}


async def test_the_feed_says_who_made_the_record(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """У каждой записи есть актор, и у записи человека есть имя человека.

    Атрибуция объявлена пропом уже сейчас (D-14): в фазе 6 тот же элемент ленты
    получает агентский вариант, а не форк.
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=100)

    kinds = {item["actor"]["kind"] for item in page["items"]}
    assert kinds <= {"human", "agent", "system"}, kinds

    human = [item for item in page["items"] if item["actor"]["kind"] == "human"]
    assert human, "в ленте сида нет ни одной записи человека"
    assert all(item["actor"]["name"] == "Человек admin" for item in human)

    system = [item for item in page["items"] if item["actor"]["kind"] == "system"]
    assert all(item["actor"]["name"] is None for item in system), (
        "у системной записи придумано имя человека, которого не существует"
    )


# ---------------------------------------------------------------------------
# D-18: ни одного счётчика, курсор вместо смещения
# ---------------------------------------------------------------------------


async def test_the_page_carries_items_a_cursor_and_never_a_total(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """У страницы шесть полей, и ни одно из них не считает невидимое.

    Три поля добавила фаза 2 (`newer_cursor`, `target_index`, `span`) — форма
    ленты, открытой окном вокруг цели. Ни одно из них не является счётчиком:
    `target_index` — позиция в выданном окне, а не «сколько ещё осталось».

    Набор проверяется ЦЕЛИКОМ, а не «нет поля total»: счётчик добавляют по
    привычке, и «показано N из M» приезжает не под своим именем.
    """
    await login(client, domain.admin)
    page = await _feed(client, seeded.client_id, limit=2)

    assert set(page) == {
        "items",
        "next_cursor",
        "newer_cursor",
        "oldest_at",
        "target_index",
        "span",
    }, sorted(page)
    assert len(page["items"]) == 2
    assert page["next_cursor"] is not None
    assert page["oldest_at"] is not None

    # Лента, открытая с начала, — не окно: выше неё ничего нет, цели нет,
    # цитаты нет. Пустые значения здесь несут смысл «спрашивали без адреса», и
    # ровно те же значения приходят при промахе (D-18).
    assert page["newer_cursor"] is None
    assert page["target_index"] is None
    assert page["span"] is None


async def test_the_cursor_walks_the_whole_feed_without_repeats(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """Курсор описывает позицию в порядке, а не количество пропущенного."""
    await login(client, domain.admin)

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(50):
        page = await _feed(
            client, seeded.client_id, limit=5, **({} if cursor is None else {"cursor": cursor})
        )
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert cursor is None, "лента не закончилась за 50 страниц по 5 — курсор не двигается"
    assert len(seen) == seeded.events, (len(seen), seeded.events)
    assert len(set(seen)) == len(seen), "курсор выдал одну и ту же запись дважды"

    moments = [
        datetime.fromisoformat(item) for item in await _occurred_at(client, seeded.client_id)
    ]
    assert moments == sorted(moments, reverse=True), "лента не в обратной хронологии"


async def _occurred_at(http: AsyncClient, client_id: uuid.UUID) -> list[str]:
    page = await _feed(http, client_id, limit=100)
    return [str(item["occurred_at"]) for item in page["items"]]


async def test_a_broken_cursor_is_rejected_rather_than_ignored(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """Молча проигнорированный курсор — это лента, которая никогда не кончается."""
    await login(client, domain.admin)

    for broken in ("не-base64", "0J3QtdCy0LXRgNC90YvQuQ", "|", "!!!"):
        response = await client.get(
            f"/api/clients/{seeded.client_id}/history", params={"cursor": broken}
        )
        assert response.status_code == 400, (broken, response.text)


# ---------------------------------------------------------------------------
# Скраббер времени: перемотка к дате одним запросом
# ---------------------------------------------------------------------------


async def test_the_feed_can_be_rewound_to_a_date(
    client: AsyncClient, domain: Contour, seeded: Seeded
) -> None:
    """`before` — это то, чем скраббер доводит до сентября 2023 за одно действие.

    Курсор умеет только продолжать текущую страницу, а прокрутка по индексу на
    ленте с динамической высотой строки промахивается мимо даты.
    """
    await login(client, domain.admin)

    whole = await _feed(client, seeded.client_id, limit=100)
    oldest = datetime.fromisoformat(whole["oldest_at"])
    boundary = oldest + timedelta(days=1)

    rewound = await _feed(client, seeded.client_id, limit=100, before=boundary.isoformat())
    assert rewound["items"], "перемотка к дате не нашла ни одной записи"
    assert all(datetime.fromisoformat(item["occurred_at"]) < boundary for item in rewound["items"])
    assert len(rewound["items"]) < len(whole["items"]), "перемотка ничего не отсекла"


# ---------------------------------------------------------------------------
# Контракт отката: план 01-14 обязан иметь чем отрисовать кнопку
# ---------------------------------------------------------------------------


async def test_a_field_change_arrives_as_before_and_after(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """«было → стало» собирается из `audit.change_log`, а не из `payload` команды.

    Дифф обязан быть тем же, из которого строится откат (план `01-14`): иначе
    лента показывает одно, а откат возвращает другое. Побочно это утверждает, что
    `updated_at` в списке изменений НЕ появляется — триггер ревизии `0004`
    вырезает бухгалтерские колонки, и без этого человек видел бы её при каждой
    правке.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    changed = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"short_name": "Северный"}},
    )
    assert changed.status_code == 200, changed.text

    page = await _feed(client, client_id)
    assert len(page["items"]) == 1, page
    item = page["items"][0]

    assert item["source_kind"] == "action"
    assert item["tool"] == "client.update_fields"
    assert item["action_id"] == changed.json()["action_id"]
    assert item["reversibility"] == "reversible"
    assert item["undone_by_action_id"] is None
    assert item["undone_at"] is None
    assert item["changes"] == [
        {"field": "short_name", "before": "Северный Стандарт", "after": "Северный"}
    ]


async def test_an_undone_action_is_marked_in_the_feed(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """`undone_by_action_id` и `undone_at` читаются, хотя пишет их план `01-14`.

    Колонку заполняет откат; здесь она проставляется владельцем, потому что
    проверяется ЧТЕНИЕ. Без этого узла отсутствие писателя было бы неотличимо от
    неработающего чтения, и план `01-14` обнаружил бы это на своей стороне.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    first = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"short_name": "Первый"}},
    )
    second = await send(
        client,
        "client.update_fields",
        {"client_id": str(client_id), "fields": {"short_name": "Второй"}},
    )
    assert second.status_code == 200, second.text

    undoing = int(second.json()["action_id"])
    owner.execute(
        "update public.history_event set undone_by_action_id = %s"
        " where tenant_id = %s and action_id = %s",
        (undoing, domain.tenant_id, int(first.json()["action_id"])),
    )

    page = await _feed(client, client_id)
    marked = [item for item in page["items"] if item["action_id"] == first.json()["action_id"]]
    assert len(marked) == 1, page
    assert marked[0]["undone_by_action_id"] == undoing
    assert marked[0]["undone_at"] is not None
    assert datetime.fromisoformat(marked[0]["undone_at"]) <= datetime.now(UTC) + timedelta(
        minutes=5
    )


# ---------------------------------------------------------------------------
# Проекция «было → стало» доски задач (план 12.2-06) не трогает чужие строки
# ---------------------------------------------------------------------------


async def test_merge_and_pre_revision_close_rows_keep_their_lines(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Проекция ``app.task`` ведётся по КОМАНДЕ строки, а не по таблице — две чужие строки целы.

    Решение координатора (``12.2-PATTERNS.md`` § 0, факт 5): подзапрос ``changes`` общий для
    ВСЕХ строк ленты, и фильтр «у ``app.task`` — только ``stage_id``» по одной таблице снял бы
    две законные строки:

    * ``client.merge`` переводит задачи поглощённой карточки — его образ ``app.task`` несёт
      ``client_id``, и человек обязан видеть, что задача переехала;
    * ``task.close``, сделанный ДО ревизии ``0055``, оставил образ с одним ``closed_at`` —
      строка «Задача закрыта» без этого блока потеряла бы единственное, что сообщает.

    Дорелизный образ собирается настоящим триггером аудита: задача закрыта командой, затем
    владелец под ``app.action_id`` отдельного действия ``task.close`` сдвигает ``closed_at`` —
    образ ``U`` с ``changed_cols = {closed_at}``, ровно форма дорелизного закрытия (рубеж
    ``task_stage_fits`` не задет: задача остаётся закрытой на финальном этапе). Узел зелен и до
    проекции, и после.
    """
    keep = uuid.uuid4()
    absorb = uuid.uuid4()
    for client_id, name in ((keep, "Сохраняемая"), (absorb, "Поглощаемая")):
        owner.execute(
            "insert into public.client (id, tenant_id, legal_name, short_name,"
            " responsible_user_id) values (%s, %s, %s, %s, %s)",
            (client_id, domain.tenant_id, f"ООО «{name}»", name, domain.admin.user_id),
        )
    await login(client, domain.admin)

    created = await send(
        client,
        "task.create",
        {
            "client_id": str(absorb),
            "title": "Задача поглощаемой карточки",
            "due_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "assignee_user_id": str(domain.admin.user_id),
        },
        key=f"task-{uuid.uuid4()}",
    )
    assert created.status_code == 200, created.text
    task_row = owner.execute(
        "select id from app.task where tenant_id = %s and client_id = %s",
        (domain.tenant_id, absorb),
    ).fetchone()
    assert task_row is not None
    task_id = uuid.UUID(str(task_row[0]))

    merged = await send(
        client,
        "client.merge",
        {"keep_id": str(keep), "absorb_id": str(absorb)},
        key=f"merge-{uuid.uuid4()}",
    )
    assert merged.status_code == 200, merged.text

    closed = await send(
        client,
        "task.close",
        {"client_id": str(keep), "task_id": str(task_id)},
        key=f"close-{uuid.uuid4()}",
    )
    assert closed.status_code == 200, closed.text

    with owner.transaction():
        action = owner.execute(
            "insert into app.action_log (tenant_id, actor_kind, actor_id, command, params,"
            " subject_kind, subject_id, reversibility, idempotency_key, outcome, finished_at)"
            " values (%s, 'human', %s, 'task.close', %s::jsonb, 'client', %s, 'reversible',"
            " %s, 'ok', now()) returning id",
            (
                domain.tenant_id,
                domain.admin.user_id,
                Json({"client_id": str(keep), "task_id": str(task_id)}),
                keep,
                f"old-close-{task_id.hex[:16]}",
            ),
        ).fetchone()
        assert action is not None
        old_close = int(action[0])
        owner.execute("select set_config('app.action_id', %s, true)", (str(old_close),))
        owner.execute(
            "update app.task set closed_at = closed_at - interval '1 day' where id = %s",
            (task_id,),
        )
        owner.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, source_kind, action_id, actor_kind,"
            "  actor_id, record_class, title, body, tool, payload)"
            " values (%s, %s, %s, now(), 'action', %s, 'human', %s, 'observed',"
            "  'Задача закрыта', 'Задача поглощаемой карточки', 'task.close', %s)",
            (
                uuid.uuid4(),
                domain.tenant_id,
                keep,
                old_close,
                domain.admin.user_id,
                Json({"task_id": str(task_id)}),
            ),
        )
    image = [
        (str(row[0]), list(row[1]))
        for row in owner.execute(
            "select op, changed_cols from audit.change_log where action_id = %s", (old_close,)
        )
    ]
    assert image == [("U", ["closed_at"])], f"образ дорелизного закрытия не той формы: {image}"

    page = await _feed(client, keep)
    by_action = {item["action_id"]: item for item in page["items"]}

    merge_lines = by_action[merged.json()["action_id"]]["changes"]
    assert {"field": "client_id", "before": str(absorb), "after": str(keep)} in merge_lines, (
        f"строка client.merge потеряла переезд задачи: {merge_lines}"
    )
    old_lines = by_action[old_close]["changes"]
    assert [line["field"] for line in old_lines] == ["closed_at"], (
        f"дорелизная строка task.close потеряла момент закрытия: {old_lines}"
    )
