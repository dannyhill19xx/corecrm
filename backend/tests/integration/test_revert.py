"""AUDIT-01: откат действия — generic, аудируемый и сам обратимый.

Три строки требования из ``01-VALIDATION.md`` плюс строка D-13 живут здесь и в
``test_audit.py``. Всё идёт через настоящее ASGI-приложение и настоящий
PostgreSQL: свойства, ради которых откат так устроен, целиком лежат в базе —
before-образы, порядок ``id DESC``, пересечение массивов, append-only-триггеры,
RESTRICTIVE-политика видимости и гранты роли приложения. Тест на моках
подтвердил бы только то, что мы правильно записали собственные ожидания.

**Поверхность D-18 проверяется ЗДЕСЬ, а не в ``test_nonexistence.py``.** Тот файл
принадлежит планам ``01-09`` и ``01-13``, и параллельная запись в него из волны 8
дала бы коллизию слияния на ровном месте.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from psycopg.rows import TupleRow

from corecrm.api.actions import CONFLICT_CODE, CONFLICT_DETAIL
from corecrm.api.clients import NOT_FOUND_DETAIL
from corecrm.app.commands.action_revert import (
    ALREADY_UNDONE,
    FEED_TITLE,
    JOURNAL_OUT_OF_SYNC,
    NOT_REVERSIBLE,
    NOT_REVERSIBLE_HERE,
    REVERT_CHANGED_NOTHING,
    apply_reverse_diff,
    compensations,
)
from corecrm.domain.client import INVALID_TAX_ID
from corecrm.domain.ids import ActionId
from tests.integration import test_auth, test_bus, test_revert_scope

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

pytestmark = [pytest.mark.slow, pytest.mark.db]


# ---------------------------------------------------------------------------
# Инструменты
# ---------------------------------------------------------------------------


async def revert(http: AsyncClient, action_id: int, *, force: bool = False) -> Any:
    """Нажать «Откатить». Ключ идемпотентности — как его шлёт браузер."""
    return await http.post(
        f"/api/actions/{action_id}/revert",
        json={"force": force},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )


async def update_fields(http: AsyncClient, client_id: uuid.UUID, **fields: Any) -> Any:
    return await send(http, "client.update_fields", {"client_id": str(client_id), "fields": fields})


def client_row(
    conn: psycopg.Connection[TupleRow], client_id: uuid.UUID, *columns: str
) -> tuple[Any, ...]:
    row = conn.execute(
        f"select {', '.join(columns)} from public.client where id = %s", (client_id,)
    ).fetchone()
    assert row is not None, "карточка исчезла из таблицы"
    return tuple(row)


def journal(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Снимок журнала действий целиком — все колонки, которые обязаны быть вечными."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, tenant_id, actor_kind, actor_id, command, params, subject_kind,"
            "       subject_id, reversibility, idempotency_key, started_at"
            "  from app.action_log where tenant_id = %s order by id",
            (tenant_id,),
        )
    ]


def changes_of(conn: psycopg.Connection[TupleRow], action_id: int) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in conn.execute(
            "select id, table_name, row_id, op, changed_cols, before, after"
            "  from audit.change_log where action_id = %s order by id",
            (action_id,),
        )
    ]


class _Rows:
    """Курсор psycopg, притворяющийся асинхронным.

    Нужен ровно одному месту — property-тесту и проверке составного ключа, где
    обратный дифф применяется напрямую, без HTTP и без пула. Обёртка не
    имитирует асинхронность: она возвращает уже готовый результат, поэтому
    ``asyncio.run`` вокруг вызова остаётся честным.
    """

    def __init__(self, cursor: psycopg.Cursor[TupleRow]) -> None:
        self._cursor = cursor

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self._cursor.fetchone()

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return self._cursor.fetchall()

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount


class _OwnerUow:
    """``UnitOfWork`` поверх соединения владельца.

    Владелец, а не роль приложения, **намеренно**: `app.role_capability` роль
    приложения только читает, и проверять на ней предикат составного ключа под
    прикладной ролью было бы нечем. Тот же приём, что у ``test_db_guards``.
    """

    def __init__(self, conn: psycopg.Connection[TupleRow]) -> None:
        self._conn = conn

    async def execute(self, query: str, params: Any = None) -> _Rows:
        return _Rows(self._conn.execute(query, params))


def start_action(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    command: str,
    subject_id: uuid.UUID,
    *,
    reversibility: str = "reversible",
) -> int:
    """Завести действие так, как это делает шина: через ``app.begin_action``.

    Соединение обязано быть НЕ autocommit: ``set_config(..., is_local => true)``
    действует до конца транзакции, а в autocommit транзакция заканчивается на том
    же запросе — GUC не дожил бы до вызова функции (урок плана ``01-08``).
    """
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_kind', 'human', true),"
        "       set_config('app.actor_id', %s, true)",
        (str(tenant_id), str(actor_id)),
    )
    row = conn.execute(
        "select app.begin_action(%s, %s::jsonb, %s, %s::uuid, %s, %s)",
        (command, "{}", "client", str(subject_id), reversibility, None),
    ).fetchone()
    assert row is not None
    action_id = int(row[0])
    conn.execute(
        "update app.action_log set outcome = 'ok', finished_at = now() where id = %s",
        (action_id,),
    )
    return action_id


# ---------------------------------------------------------------------------
# Откат без конфликта: сразу, целиком, без подтверждения (D-12)
# ---------------------------------------------------------------------------


async def test_an_action_that_touched_three_fields_is_reverted_whole(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Единица отката — действие, а не поле (D-12).

    Три реквизита, изменённые одной командой, возвращаются одним откатом и с
    ПЕРВОГО вызова: подтверждения у обычного отката нет (§ Деструктивные действия
    фазы 1) — он сам обратим и сам попадает в аудит, а подтверждать всё это
    rubber-stamping, прямо запрещённый anti-feature.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    before = client_row(owner, client_id, "short_name", "kpp", "legal_address")

    changed = await update_fields(
        client,
        client_id,
        short_name="Северный",
        kpp="770701001",
        legal_address="127015, Москва, ул. Новодмитровская, д. 2",
    )
    assert changed.status_code == 200, changed.text
    action_id = changed.json()["action_id"]

    assert client_row(owner, client_id, "short_name", "kpp", "legal_address") != before

    undone = await revert(client, action_id)
    assert undone.status_code == 200, undone.text
    assert undone.json()["outcome"] == "ok"

    assert client_row(owner, client_id, "short_name", "kpp", "legal_address") == before


async def test_a_revert_marks_the_feed_row_and_the_feed_shows_it(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``history_event.undone_by_action_id`` заполнен, а лента отдаёт ``undone_at``.

    Колонка объявлена ревизией ``0003``, читается лентой с плана ``01-11`` и до
    этого плана не имела писателя вовсе. Без неё интерфейс не может отличить
    откатанное действие от живого и нарисовал бы «Откатить» второй раз.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    changed = await update_fields(client, client_id, short_name="Северный")
    action_id = changed.json()["action_id"]

    undone = await revert(client, action_id)
    assert undone.status_code == 200, undone.text
    revert_action_id = undone.json()["action_id"]

    marks = owner.execute(
        "select undone_by_action_id from public.history_event where action_id = %s",
        (action_id,),
    ).fetchall()
    assert marks, "у откатанного действия не оказалось строк ленты"
    assert all(mark[0] == revert_action_id for mark in marks), marks

    feed = await client.get(f"/api/clients/{client_id}/history")
    assert feed.status_code == 200, feed.text
    items = {item["action_id"]: item for item in feed.json()["items"]}

    assert items[action_id]["undone_by_action_id"] == revert_action_id
    assert items[action_id]["undone_at"] is not None
    # Сам откат стоит в ленте ТОЙ ЖЕ карточки — иначе его нечем было бы откатить.
    assert items[revert_action_id]["title"] == FEED_TITLE
    assert items[revert_action_id]["undone_by_action_id"] is None


# ---------------------------------------------------------------------------
# D-13: конфликт разрешается диалогом — не молча и не запретом
# ---------------------------------------------------------------------------


async def test_conflict_dialog_payload(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка AUDIT-01/02 (D-13): 409 с «кто/когда/поле», ``force=true`` применяет.

    Второй правкой ходит РУКОВОДИТЕЛЬ карточки — тот же администратор, но правка
    делается вторым действием: конфликт определяется по журналу, а не по автору,
    и «поверх правил я сам» тоже обязано быть конфликтом. Тихий откат затирает
    чужую работу независимо от того, чья она.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    first = await update_fields(client, client_id, inn="7707654321")
    assert first.status_code == 200, first.text
    action_id = first.json()["action_id"]

    later = await update_fields(client, client_id, inn="7701234560")
    assert later.status_code == 200, later.text

    refused = await revert(client, action_id)
    assert refused.status_code == 409, refused.text
    assert refused.headers["X-Error-Code"] == CONFLICT_CODE
    body = refused.json()
    assert body["detail"] == CONFLICT_DETAIL

    conflicts = body["conflicts"]
    assert len(conflicts) == 1, conflicts
    conflict = conflicts[0]
    # Кто, когда, какое поле, что там сейчас — ровно четыре колонки Экрана 5.
    assert conflict["display_name"] == f"Человек {domain.admin.role_code}"
    assert conflict["actor_kind"] == "human"
    assert conflict["changed_at"] is not None
    assert conflict["overlapping_cols"] == ["inn"]
    assert conflict["value_now"] == {"inn": "7701234560"}
    assert conflict["table_name"] == "public.client"
    assert conflict["row_id"] == str(client_id)

    # Пока не подтвердили — значение осталось чужим, а не «наполовину откатилось».
    assert client_row(owner, client_id, "inn") == ("7701234560",)

    forced = await revert(client, action_id, force=True)
    assert forced.status_code == 200, forced.text
    assert client_row(owner, client_id, "inn") == ("7707083893",)

    # Факт перезаписи чужой правки записан: `force` — в параметрах действия,
    # перечень затёртого — в append-only строке ленты.
    params = owner.execute(
        "select params from app.action_log where id = %s", (forced.json()["action_id"],)
    ).fetchone()
    assert params is not None and params[0]["force"] is True, params

    payload = owner.execute(
        "select payload from public.history_event where action_id = %s",
        (forced.json()["action_id"],),
    ).fetchone()
    assert payload is not None
    assert payload[0]["forced"] is True
    assert payload[0]["overwrote"][0]["cols"] == ["inn"]


async def test_a_later_edit_of_another_field_is_not_a_conflict(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ложного конфликта по бухгалтерским колонкам нет — и это проверяется, а не заявляется.

    ``updated_at`` меняется при КАЖДОЙ правке. Если бы она попадала в
    ``changed_cols``, пересечение массивов было бы непустым всегда, и Экран 5
    появлялся бы на каждом откате — то есть `force` стал бы рефлексом. План
    ``01-08`` вырезал её на уровне триггера; здесь проверяется следствие.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    first = await update_fields(client, client_id, short_name="Северный")
    action_id = first.json()["action_id"]

    later = await update_fields(client, client_id, kpp="770701001")
    assert later.status_code == 200, later.text

    # Обе правки тронули `updated_at`; пересечение по существу пусто.
    touched = owner.execute(
        "select changed_cols from audit.change_log"
        " where tenant_id = %s and table_name = 'public.client' and op = 'U' order by id",
        (domain.tenant_id,),
    ).fetchall()
    assert [list(row[0]) for row in touched] == [["short_name"], ["kpp"]], touched

    undone = await revert(client, action_id)
    assert undone.status_code == 200, undone.text
    # Откат вернул своё поле и НЕ тронул чужое.
    assert client_row(owner, client_id, "short_name", "kpp") == (
        "Северный Стандарт",
        "770701001",
    )


# ---------------------------------------------------------------------------
# AUDIT-01, строка 3: откат виден в аудите и сам обратим
# ---------------------------------------------------------------------------


async def test_revert_is_audited_and_reversible(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка AUDIT-01: откат — своё действие, свои образы, и его самого откатывают.

    Четыре утверждения плюс пятое, без которого остальные ничего не стоят: ни
    одна строка журнала не изменена сверх ``outcome``/``finished_at``/``undone_by``
    и ни одна не удалена. Снимок сравнивается ДО и ПОСЛЕ.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    original = client_row(owner, client_id, "short_name")
    changed = await update_fields(client, client_id, short_name="Северный")
    action_id = changed.json()["action_id"]

    snapshot = journal(owner, domain.tenant_id)

    undone = await revert(client, action_id)
    assert undone.status_code == 200, undone.text
    revert_id = undone.json()["action_id"]

    # (1) появилась новая строка журнала со своим номером
    rows = owner.execute(
        "select command, outcome, subject_kind, subject_id, reversibility, actor_id"
        "  from app.action_log where id = %s",
        (revert_id,),
    ).fetchone()
    assert rows is not None
    assert rows[0] == "action.revert"
    assert rows[1] == "ok"
    assert (rows[2], rows[3]) == ("client", client_id)
    assert rows[4] == "reversible"
    assert rows[5] == domain.admin.user_id

    # (2) у откатанного действия проставлен undone_by
    marked = owner.execute(
        "select undone_by from app.action_log where id = %s", (action_id,)
    ).fetchone()
    assert marked is not None and marked[0] == revert_id

    # (3) новые образы привязаны к НОВОМУ действию
    produced = changes_of(owner, revert_id)
    assert produced, "откат не оставил ни одного before-образа — он не аудируется"
    assert all(row[1] == "public.client" for row in produced), produced
    assert [list(row[4]) for row in produced] == [["short_name"]], produced
    assert client_row(owner, client_id, "short_name") == original

    # (4) откат отката возвращает состояние до первого отката
    again = await revert(client, revert_id)
    assert again.status_code == 200, again.text
    assert client_row(owner, client_id, "short_name") == ("Северный",)

    third = owner.execute(
        "select command from app.action_log where id = %s", (again.json()["action_id"],)
    ).fetchone()
    assert third is not None and third[0] == "action.revert"

    # (5) прошлое не переписано: вечные колонки прежних строк совпадают побайтово
    after = {row[0]: row for row in journal(owner, domain.tenant_id)}
    for row in snapshot:
        assert row[0] in after, f"строка журнала {row[0]} исчезла"
        assert after[row[0]] == row, f"строка журнала {row[0]} переписана: {after[row[0]]} != {row}"


async def test_a_second_revert_of_the_same_action_is_refused(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``undone_by is null`` — условие, а не пожелание (``T-01-14-06``)."""
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    changed = await update_fields(client, client_id, short_name="Северный")
    action_id = changed.json()["action_id"]

    assert (await revert(client, action_id)).status_code == 200
    repeated = await revert(client, action_id)
    assert repeated.status_code == 400, repeated.text
    assert repeated.json()["detail"] == ALREADY_UNDONE


# ---------------------------------------------------------------------------
# Три разных вида действия, один механизм
# ---------------------------------------------------------------------------


async def test_reverting_an_added_note_removes_it(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``op = 'I'`` откатывается удалением строки — второй из трёх путей механизма.

    Строка ленты при этом НЕ исчезает: она append-only, и удалить её нельзя ни
    откатом, ни чем-либо ещё. Вместо этого она получает отметку «откатано» —
    ровно то поведение, ради которого колонка ``undone_by_action_id`` заведена.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    written = await send(
        client,
        "client.add_note",
        {"client_id": str(client_id), "body": "Созвонились по срокам этапа 2."},
        key=f"note-{uuid.uuid4()}",
    )
    assert written.status_code == 200, written.text
    action_id = written.json()["action_id"]
    assert test_bus.count(owner, "public.note", domain.tenant_id) == 1

    undone = await revert(client, action_id)
    assert undone.status_code == 200, undone.text

    assert test_bus.count(owner, "public.note", domain.tenant_id) == 0
    assert test_bus.count(owner, "public.history_event", domain.tenant_id) == 2
    marks = owner.execute(
        "select undone_by_action_id from public.history_event where action_id = %s",
        (action_id,),
    ).fetchall()
    assert [mark[0] for mark in marks] == [undone.json()["action_id"]]


async def test_reverting_an_archive_brings_the_client_back(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат архивации возвращает карточку — объявленной компенсацией, не диффом.

    ``client.delete`` объявлен ``compensatable``: обратный дифф вернул бы одну
    колонку и выглядел бы работающим откатом, а «вернуть в работу» — утверждение
    продукта. Компенсация объявлена в модуле самой команды, поэтому механизм
    остаётся generic: откатчик не знает ни одного имени команды.

    Это же **единственный** путь назад для архивной записи: убранная карточка
    невидима на обеих поверхностях чтения, а экрана «архив» в фазе 1 нет.
    """
    assert "client.delete" in compensations(), "компенсация архивации не объявлена"

    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    archived = await send(client, "client.delete", {"client_id": str(client_id)})
    assert archived.status_code == 200, archived.text
    action_id = archived.json()["action_id"]

    gone = await client.get(f"/api/clients/{client_id}")
    assert gone.status_code == 404, gone.text

    undone = await revert(client, action_id)
    assert undone.status_code == 200, undone.text

    back = await client.get(f"/api/clients/{client_id}")
    assert back.status_code == 200, back.text
    assert client_row(owner, client_id, "archived_at") == (None,)

    # Компенсация — обычное изменение в той же транзакции, поэтому её видит
    # generic-триггер аудита, и «откатить откат» работает тем же механизмом.
    produced = changes_of(owner, undone.json()["action_id"])
    assert [list(row[4]) for row in produced] == [["archived_at"]], produced

    reverted_again = await revert(client, undone.json()["action_id"])
    assert reverted_again.status_code == 200, reverted_again.text
    assert client_row(owner, client_id, "archived_at") != (None,)


async def test_a_compensatable_action_without_a_compensation_is_refused(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """У ``access.grant`` компенсации нет — и откат отказывает, а не падает.

    Обратный дифф свёлся бы к ``DELETE`` на ``app.record_grant``, где ``delete``
    прикладной роли не выдан намеренно: выданный доступ обязан дожить в аудите до
    конца истории записи. Компенсация у выдачи продуктовая — «Отозвать».
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    try:
        granted = await send(
            client,
            "access.grant",
            {
                "subject_id": str(client_id),
                "grantee_user_id": str(domain.manager.user_id),
                "valid_to": "2099-01-01T00:00:00+00:00",
                "reason": "разбор обращения клиента",
            },
            key=f"grant-{uuid.uuid4()}",
        )
        assert granted.status_code == 200, granted.text

        refused = await revert(client, granted.json()["action_id"])
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == NOT_REVERSIBLE
        assert test_bus.count(owner, "app.record_grant", domain.tenant_id) == 1
    finally:
        # `app.record_grant` не входит в `wipe_domain`: у прикладной роли DELETE
        # на неё не выдан вовсе, и убрать её может только владелец. Уборка здесь,
        # а не в фикстуре, потому что таблицу трогает ровно этот узел.
        owner.execute("delete from app.record_grant where tenant_id = %s", (domain.tenant_id,))


# ---------------------------------------------------------------------------
# Границы: видимость, права, исчезнувшая запись
# ---------------------------------------------------------------------------


async def test_revert_of_an_invisible_subject_is_indistinguishable_from_missing_action(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """D-18, правило 4: откат чужого действия отвечает как несуществующий номер.

    Сравниваются **статус, тело и заголовок кода** — побайтово. Иначе откат
    становится оракулом: подставляя номера действий, можно перечислить контур, не
    увидев ни одной записи (``T-01-14-01``).
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)
    changed = await update_fields(client, client_id, short_name="Северный")
    action_id = changed.json()["action_id"]

    # Менеджер подчинён администратору, а не наоборот: карточка администратора
    # ему не видна, хотя `action:revert` у него есть.
    await login(client, domain.manager)
    invisible = await revert(client, action_id)
    missing = await revert(client, 10**9)

    assert invisible.status_code == missing.status_code == 404
    assert invisible.content == missing.content
    assert invisible.json()["detail"] == NOT_FOUND_DETAIL
    assert invisible.headers.get("X-Error-Code") == missing.headers.get("X-Error-Code")

    # И правка не применилась: отказ обязан быть отказом, а не тихим успехом.
    assert client_row(owner, client_id, "short_name") == ("Северный",)


async def test_reverting_needs_the_capability_of_the_original_command(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``action:revert`` даёт право отменять ЧУЖИЕ действия, а не чужие права.

    У менеджера нет ``client:delete``: разрушающие операции — не его. Если бы
    откат требовал только ``action:revert``, менеджер выполнил бы откатом ровно
    то, чего не может выполнить командой, — то есть право обходилось бы через
    ленту истории (``T-01-14-05``).

    **Этот узел покрывает ПОЛОВИНУ принципа — capability.** Вторая половина
    («объявленный предикат команды») с плана ``01-23`` покрыта узлом
    ``tests/integration/test_responsible.py::test_a_grantee_cannot_take_the_record_by_reverting_a_past_handover``:
    там право откатываемой команды к capability не сводится, и до ``01-23``
    обратный путь его не спрашивал вовсе (``01-REVIEW § CR-01``). Вместе два
    узла и есть принцип из докстроки ``action_revert._requires``.
    """
    client_id = test_bus.seed_client(owner, domain)
    owner.execute(
        "update public.client set responsible_user_id = %s where id = %s",
        (domain.manager.user_id, client_id),
    )

    await login(client, domain.admin)
    archived = await send(client, "client.delete", {"client_id": str(client_id)})
    assert archived.status_code == 200, archived.text

    await login(client, domain.manager)
    refused = await revert(client, archived.json()["action_id"])
    assert refused.status_code == 403, refused.text
    assert client_row(owner, client_id, "archived_at") != (None,)


async def test_a_journal_row_pointing_at_a_removed_record_fails_gracefully(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """D-15: журнал переживает запись, которую описывает, — и откат это выдерживает.

    Повторный сид стирает домен и не трогает ``app.action_log`` (у журнала нет
    внешнего ключа на тенант — ревизия ``0004``). Значит ``subject_id`` может
    указывать на строку, которой больше нет. Ответ обязан быть тем же 404, что у
    несуществующего действия, а не 500.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)
    changed = await update_fields(client, client_id, short_name="Северный")
    action_id = changed.json()["action_id"]

    # Ровно то, что делает повторный сид: домен стёрт, журнал остался.
    test_bus.wipe_domain(owner, domain.tenant_id)
    orphans = owner.execute(
        "select count(*) from app.action_log where id = %s", (action_id,)
    ).fetchone()
    assert orphans is not None and orphans[0] == 1, "журнал исчез вместе с доменом"

    orphaned = await revert(client, action_id)
    missing = await revert(client, 10**9)
    assert orphaned.status_code == 404, orphaned.text
    assert orphaned.content == missing.content


async def test_a_unique_violation_on_revert_is_neutral(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Откат уважает инварианты БД, но текст отказа — нейтральный (§ Экран 8, п. 8).

    Возврат ИНН на значение, которое уже занято другой карточкой, обязан упереться
    в уникальный индекс: иначе откат ломал бы целостность. Но «такой ИНН уже у
    клиента X» превращает откат в оракул существования чужой записи — поэтому
    текст ДОСЛОВНО тот же, что у не сошедшейся контрольной суммы.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    freed = await update_fields(client, client_id, inn="7707654321")
    assert freed.status_code == 200, freed.text
    action_id = freed.json()["action_id"]

    # Другая карточка заняла освободившийся ИНН.
    rival = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (rival, domain.tenant_id, "ООО «Соседнее»", "Соседнее", "7707083893", domain.admin.user_id),
    )

    refused = await revert(client, action_id)
    assert refused.status_code == 400, refused.text
    detail = refused.json()["detail"]
    assert detail == INVALID_TAX_ID, detail
    assert "клиент" not in detail.lower(), "текст отказа называет владельца значения"
    assert str(rival) not in refused.text

    assert client_row(owner, client_id, "inn") == ("7707654321",)


async def test_a_change_the_app_role_cannot_undo_is_refused_not_crashed(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Таблица без права на запись даёт объяснимый отказ, а не 500.

    ``app.role_capability`` роль приложения только читает — это решение модели
    прав (выдать себе право не должно быть технически возможно). Откат обязан
    сказать «этого откатить нельзя» ДО попытки, а не отдать пользователю сбой.
    """
    client_id = test_bus.seed_client(owner, domain)

    with psycopg.connect(migrated_db) as writer:
        action_id = start_action(
            writer,
            domain.tenant_id,
            domain.admin.user_id,
            "client.update_fields",
            client_id,
        )
        writer.execute(
            "update app.role_capability set capability = 'canary:probe'"
            " where tenant_id = %s and capability = 'note:create'"
            "   and role_id = (select id from app.role"
            "                   where tenant_id = %s and code = 'manager')",
            (domain.tenant_id, domain.tenant_id),
        )
        writer.commit()

    await login(client, domain.admin)
    refused = await revert(client, action_id)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == NOT_REVERSIBLE_HERE

    owner.execute(
        "update app.role_capability set capability = 'note:create'"
        " where tenant_id = %s and capability = 'canary:probe'",
        (domain.tenant_id,),
    )


# ---------------------------------------------------------------------------
# 01-REVIEW § WR-01…WR-03: три класса отказа, каждый со своим исходом
# ---------------------------------------------------------------------------


def undone_by_of(conn: psycopg.Connection[TupleRow], action_id: int) -> int | None:
    row = conn.execute(
        "select undone_by from app.action_log where id = %s", (action_id,)
    ).fetchone()
    assert row is not None, "действие исчезло из журнала"
    return None if row[0] is None else int(row[0])


async def test_a_privilege_denial_raised_by_a_trigger_stays_loud(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``01-REVIEW § WR-01``: дефект развёртывания не выдаётся за отказ политики.

    ``42501`` поднимают два разных мира: ``with check`` RESTRICTIVE-политики (то
    есть «строку увело из-под вашей видимости» — законный пользовательский
    случай) и сломанный контур (триггер, пробел в грантах). До правки их
    разделял только предикат «у таблицы есть RESTRICTIVE-политика И операция
    проходит через ``with check``». У ``public.client`` он истинен ВСЕГДА, потому
    что политика есть, а откат реквизитов — это ``op = 'U'``: любой
    ``insufficient_privilege`` из триггера превращался в «Прежнее значение сейчас
    не подходит», то есть пользователь получал неправду про свои данные вместо
    сигнала о поломке.

    Триггер здесь — не имитация «какой-нибудь ошибки», а точное воспроизведение
    второго из двух классов, названных ревью поимённо. Разделяет их теперь
    диагностика: у отказа из тела PL/pgSQL непуст ``context``, у отказа политики
    он пуст, а текст имеет форму ``new row violates row-level security policy``.

    Предмет узла — что наружу уходит **ошибка**, а не 400 с пользовательским
    текстом. Это осознанные 500: «тихий отказ по ним хуже 500» — формулировка
    самого ревью.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    changed = await update_fields(client, client_id, short_name="Северный")
    assert changed.status_code == 200, changed.text
    action_id = changed.json()["action_id"]

    owner.execute(
        """
        create function public.canary_denial() returns trigger language plpgsql as $$
        begin
          raise exception 'проба дефекта развёртывания'
            using errcode = 'insufficient_privilege';
        end $$
        """
    )
    owner.execute(
        "create trigger zz_canary_denial before update on public.client"
        " for each row execute function public.canary_denial()"
    )
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await revert(client, action_id)
    finally:
        owner.execute("drop trigger zz_canary_denial on public.client")
        owner.execute("drop function public.canary_denial()")

    # Ничего не применилось и ничего не помечено откатанным.
    assert client_row(owner, client_id, "short_name") == ("Северный",)
    assert undone_by_of(owner, action_id) is None


async def test_a_reverse_diff_that_changed_no_rows_is_refused_not_marked_undone(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """``01-REVIEW § WR-02``: «откатано» без единого изменения — ложь в вечном журнале.

    RLS распадается на две половины, и кричит только одна: ``with check``
    поднимает ``42501``, а строка, не прошедшая ``using``, **молча не
    обновляется**. Раньше ``apply_reverse_diff`` возвращал число строк ЖУРНАЛА, а
    не число изменённых строк домена, поэтому такой откат отвечал успехом, ставил
    ``undone_by`` и не менял ничего.

    Постановка воспроизводит именно тихую половину: действие числится за видимой
    карточкой (иначе откат отдал бы 404 и до диффа не дошёл), а его строка
    журнала указывает на карточку, которой откатывающий НЕ видит. Ровно эта форма
    — «обратимая команда тронула строку, чья видимость не совпадает с видимостью
    субъекта» — и станет обычной в фазе 2.
    """
    mine = test_bus.seed_client(owner, domain)
    owner.execute(
        "update public.client set responsible_user_id = %s where id = %s",
        (domain.manager.user_id, mine),
    )
    hidden = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (hidden, domain.tenant_id, "ООО «Чужое»", "Чужое", domain.admin.user_id),
    )

    with psycopg.connect(migrated_db) as writer:
        action_id = start_action(
            writer, domain.tenant_id, domain.manager.user_id, "client.update_fields", mine
        )
        writer.execute(
            "update public.client set short_name = %s where id = %s", ("Подменённое", hidden)
        )
        writer.commit()

    await login(client, domain.manager)
    # Действие видно (субъект — его карточка), а строка журнала указывает на чужую.
    assert (await client.get(f"/api/clients/{hidden}")).status_code == 404

    refused = await revert(client, action_id)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == REVERT_CHANGED_NOTHING

    # Чужая строка не тронута, и действие НЕ помечено откатанным.
    assert client_row(owner, hidden, "short_name") == ("Подменённое",)
    assert undone_by_of(owner, action_id) is None

    marks = owner.execute(
        "select undone_by_action_id from public.history_event where action_id = %s",
        (action_id,),
    ).fetchall()
    assert all(mark[0] is None for mark in marks), marks


async def test_a_journal_out_of_sync_with_the_schema_names_nothing(
    client: AsyncClient, domain: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """``01-REVIEW § WR-03``: имя таблицы и имя колонки не выходят в тело отказа.

    Политика была объявлена в самом ``action_revert`` для ``NOT_REVERSIBLE_HERE``
    («текст не называет ни таблицу, ни право») и не исполнялась: шесть отказов
    интерполировали в текст имя схемного объекта, а ``api/commands.py`` отдаёт
    ``str(rejected)`` телом 400 дословно.

    Две пробы, а не одна: расхождение по ТАБЛИЦЕ и расхождение по КОЛОНКЕ идут
    разными ветками кода, и заткнуть одну, оставив вторую, — самый вероятный
    способ починить это наполовину. Тела обоих отказов сравниваются побайтово:
    два разных текста сами по себе рассказали бы, какая половина схемы уехала.
    """
    client_id = test_bus.seed_client(owner, domain)
    await login(client, domain.admin)

    vanished_table = "public.vanished_relation"
    vanished_column = "vanished_column"

    async def drift(column: str, value: Any) -> Any:
        """Развести журнал со схемой в одной колонке и нажать «Откатить».

        Каждая проба правит поле НОВЫМ значением: правка, вернувшая полю
        прежнее, строк журнала не создаёт вовсе (триггер ревизии ``0004``
        отбрасывает пустой UPDATE), и вторая проба разводила бы со схемой пустой
        журнал — то есть проверяла бы ``NOTHING_TO_REVERT``, а не себя.
        """
        changed = await update_fields(client, client_id, short_name=f"Северный-{column}")
        assert changed.status_code == 200, changed.text
        action_id = int(changed.json()["action_id"])
        owner.execute(
            f"update audit.change_log set {column} = %s"
            " where action_id = %s and table_name = 'public.client'",
            (value, action_id),
        )
        response = await revert(client, action_id)
        assert undone_by_of(owner, action_id) is None
        return response

    gone_table = await drift("table_name", vanished_table)
    gone_column = await drift("changed_cols", ["short_name", vanished_column])

    for response, leaked in (
        (gone_table, vanished_table),
        (gone_column, vanished_column),
    ):
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == JOURNAL_OUT_OF_SYNC
        assert leaked not in response.text, response.text
        assert "public." not in response.text, response.text

    # Две разные поломки схемы отвечают ОДНИМ телом: разница текстов сама была бы
    # рассказом о внутреннем устройстве контура.
    assert gone_table.content == gone_column.content


def test_a_composite_key_is_reverted_by_its_pk(
    domain: Contour, owner: psycopg.Connection[TupleRow], migrated_db: str
) -> None:
    """Предикат строится из ``pk``, когда ``row_id`` пуст.

    У ``app.role_capability`` первичный ключ составной, поэтому триггер аудита
    оставляет ``row_id`` пустым (план ``01-08``), а полный ключ кладёт в ``pk``.
    Откат по ``row_id`` не нашёл бы такую строку **никогда** — то есть весь класс
    таблиц с составным ключом оказался бы неоткатываемым, и обнаружилось бы это
    на первой же попытке вернуть чью-то роль.

    Дифф применяется соединением ВЛАДЕЛЬЦА: у прикладной роли на эту таблицу
    только ``SELECT``, и узел выше (`…is_refused_not_crashed`) проверяет как раз
    отказ. Здесь проверяется другое свойство — форма предиката.
    """
    client_id = test_bus.seed_client(owner, domain)

    with psycopg.connect(migrated_db) as writer:
        action_id = start_action(
            writer,
            domain.tenant_id,
            domain.admin.user_id,
            "client.update_fields",
            client_id,
        )
        writer.execute(
            "update app.role_capability set capability = 'canary:probe'"
            " where tenant_id = %s and capability = 'note:create'"
            "   and role_id = (select id from app.role"
            "                   where tenant_id = %s and code = 'manager')",
            (domain.tenant_id, domain.tenant_id),
        )
        writer.commit()

    recorded = owner.execute(
        "select row_id, pk, changed_cols from audit.change_log"
        " where action_id = %s and table_name = 'app.role_capability'",
        (action_id,),
    ).fetchone()
    assert recorded is not None, "правка составного ключа не попала в журнал"
    assert recorded[0] is None, "у составного ключа row_id обязан быть пуст"
    assert set(recorded[1]) == {"tenant_id", "role_id", "capability"}, recorded[1]

    asyncio.run(apply_reverse_diff(_OwnerUow(owner), ActionId(action_id)))

    restored = owner.execute(
        "select capability from app.role_capability"
        " where tenant_id = %s"
        "   and role_id = (select id from app.role where tenant_id = %s and code = 'manager')"
        " order by capability",
        (domain.tenant_id, domain.tenant_id),
    ).fetchall()
    capabilities = [row[0] for row in restored]
    assert "note:create" in capabilities, "строка составного ключа не вернулась"
    assert "canary:probe" not in capabilities, "подменённая строка осталась"


def test_a_generated_column_does_not_break_the_reverse_diff(
    domain: Contour, owner: psycopg.Connection[TupleRow], migrated_db: str
) -> None:
    """Генерируемая колонка в образе строки не ломает ни один из трёх путей.

    ``public.note`` аудируется с ревизии ``0004`` и с ревизии ``0009`` несёт
    ``fts`` — колонку ``generated always as … stored``. Она приезжает в образ
    строки наравне с остальными и попадает в ``changed_cols`` вместе со своим
    источником, потому что триггер сравнивает ``to_jsonb(new)`` с
    ``to_jsonb(old)`` целиком. Записать в неё нельзя ничего, включая то же самое
    значение: PostgreSQL отвечает ``428C9``.

    Оба пути обратного диффа образ ПИШУТ, поэтому без разделения колонок на
    «есть» и «можно записать» откат правки заметки и откат её удаления
    отвечали бы ``500``. Узел проверяет оба, и проверяет их на живой строке, а
    не на форме SQL: замер (``428C9``) снят прямо на этой схеме.
    """
    client_id = test_bus.seed_client(owner, domain)
    note_id = uuid.uuid4()
    owner.execute(
        "insert into public.note (id, tenant_id, client_id, author_user_id, body, record_class)"
        " values (%s, %s, %s, %s, %s, 'observed')",
        (note_id, domain.tenant_id, client_id, domain.admin.user_id, "Первое тело заметки"),
    )

    # `fts` действительно в образе и действительно в списке изменённых колонок —
    # иначе узел был бы зелёным на схеме без генерируемой колонки вообще.
    with psycopg.connect(migrated_db) as writer:
        edited = start_action(
            writer, domain.tenant_id, domain.admin.user_id, "client.update_fields", client_id
        )
        writer.execute(
            "update public.note set body = %s where id = %s", ("Второе тело заметки", note_id)
        )
        writer.commit()

    recorded = owner.execute(
        "select changed_cols from audit.change_log"
        " where action_id = %s and table_name = 'public.note'",
        (edited,),
    ).fetchone()
    assert recorded is not None, "правка заметки не попала в журнал"
    assert "fts" in recorded[0], (
        "генерируемой колонки нет в changed_cols — узел проверял бы отсутствующее свойство"
    )

    asyncio.run(apply_reverse_diff(_OwnerUow(owner), ActionId(edited)))
    body = owner.execute("select body from public.note where id = %s", (note_id,)).fetchone()
    assert body is not None and body[0] == "Первое тело заметки", body

    # Второй путь: строка удалена, образ полный, возврат идёт INSERT'ом.
    with psycopg.connect(migrated_db) as writer:
        removed = start_action(
            writer, domain.tenant_id, domain.admin.user_id, "client.update_fields", client_id
        )
        writer.execute("delete from public.note where id = %s", (note_id,))
        writer.commit()

    assert test_bus.count(owner, "public.note", domain.tenant_id) == 0

    asyncio.run(apply_reverse_diff(_OwnerUow(owner), ActionId(removed)))
    returned = owner.execute(
        "select body, fts is not null from public.note where id = %s", (note_id,)
    ).fetchone()
    assert returned is not None, "удалённая заметка не вернулась"
    assert returned[0] == "Первое тело заметки", returned
    assert returned[1], "вернувшаяся строка осталась без пересчитанного вектора"


# ---------------------------------------------------------------------------
# Property: откат применяется в порядке id DESC и не задевает чужих полей
# ---------------------------------------------------------------------------

#: Поля карточки, которыми играет property-тест. Все — простые текстовые
#: реквизиты без доменных инвариантов: проверяется механика отката, а не домен.
_FIELDS = ("short_name", "kpp", "ogrn", "legal_address")


def _make_contour(conn: psycopg.Connection[TupleRow]) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    tenant_id, user_id, client_id = (uuid.uuid4() for _ in range(3))
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур property-теста"),
    )
    conn.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", "Человек"),
    )
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, tenant_id, "ООО «Проба»", "Проба", user_id),
    )
    return tenant_id, user_id, client_id


def _drop_contour(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    test_bus.wipe_domain(conn, tenant_id)
    conn.execute("delete from audit.change_log where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.app_user where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.tenant where id = %s", (tenant_id,))


@pytest.fixture(scope="module")
def property_conn(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Одно соединение на весь property-тест.

    Модульная область намеренно: `hypothesis` прогоняет тело много раз, и
    функциональная фикстура заставила бы его переоткрывать соединение на каждом
    примере (плюс `HealthCheck.function_scoped_fixture`, который существует ровно
    затем, чтобы это заметить).
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    edits=st.lists(st.sampled_from(_FIELDS), min_size=2, max_size=5),
    victim=st.integers(min_value=0, max_value=4),
)
def test_reverting_applies_its_changes_newest_first(
    property_conn: psycopg.Connection[TupleRow],
    migrated_db: str,
    edits: list[str],
    victim: int,
) -> None:
    """Откат k-го действия возвращает ровно его поля и применяет образы с конца.

    Каждое действие правит своё поле **дважды** — и это разница между работающим
    откатом и тихо сломанным. Применённые в прямом порядке, два образа одного
    действия оставят промежуточное значение (`a{i}`), которого не было ни до, ни
    после действия; применённые в порядке `id DESC` — исходное. На действиях с
    одной правкой обе версии дают одинаковый результат, поэтому ошибку порядка
    ловит именно последовательность.

    Действия, правившие то же поле ПОСЛЕ откатываемого, из примера исключаются:
    это конфликт (D-13), и он разрешается диалогом, а не тихим применением.
    """
    victim = victim % len(edits)
    # `assume`, а не `pytest.skip`: `skip` внутри `@given` уносит ВЕСЬ узел, и
    # property-тест оказывается зелёным, не выполнив ни одного примера. Ровно это
    # и случилось при первом прогоне — узел «прошёл» как SKIPPED.
    assume(edits[victim] not in edits[victim + 1 :])

    tenant_id, user_id, client_id = _make_contour(property_conn)
    try:
        history: list[tuple[int, str, str | None]] = []
        current: dict[str, str | None] = dict.fromkeys(_FIELDS)
        current["short_name"] = "Проба"

        for index, field in enumerate(edits):
            was = current[field]
            with psycopg.connect(migrated_db) as writer:
                action_id = start_action(
                    writer, tenant_id, user_id, "client.update_fields", client_id
                )
                for stage in ("a", "b"):
                    writer.execute(
                        f"update public.client set {field} = %s, updated_at = now() where id = %s",
                        (f"{stage}{index}", client_id),
                    )
                writer.commit()
            current[field] = f"b{index}"
            history.append((action_id, field, was))

        target_action, target_field, target_before = history[victim]
        expected = dict(current)
        expected[target_field] = target_before

        asyncio.run(apply_reverse_diff(_OwnerUow(property_conn), ActionId(target_action)))

        actual = client_row(property_conn, client_id, *_FIELDS)
        assert dict(zip(_FIELDS, actual, strict=True)) == expected, (
            f"откат действия {victim} из {len(edits)} по полю {target_field}"
        )
    finally:
        _drop_contour(property_conn, tenant_id)


def test_the_conflict_query_reads_the_arrays_and_not_a_python_diff() -> None:
    """Пересечение массивов считает БД, а не приложение.

    Утверждение о РЕАЛИЗАЦИИ, и оно здесь намеренно: дифф, посчитанный в Python,
    даёт тот же ответ на трёх строках и полный проход по бессрочному журналу на
    трёхлетнем контуре — то есть ломается не в тесте, а у заказчика. GIN-индекс
    ``change_log_changed_cols_gin`` заведён ревизией ``0004`` ровно под эту
    операцию.
    """
    from corecrm.app.queries import revert_conflict

    source = json.dumps(revert_conflict._CONFLICTS_SQL)
    assert "changed_cols &&" in revert_conflict._CONFLICTS_SQL, source
    assert "intersect" in revert_conflict._CONFLICTS_SQL, source


# ---------------------------------------------------------------------------
# AUDIT-04: откат сам стоит строкой в журнале — УЗЛОМ, а не по построению
# ---------------------------------------------------------------------------


async def test_a_run_revert_is_itself_a_row_in_the_journal(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
) -> None:
    """Откат уровня 2 оставляет свою строку журнала и метит откатанное.

    **Это утверждение проверяется, а не принимается по построению.** «Откат — это
    команда, значит строка будет» — рассуждение, а не доказательство: ровно так
    же «по построению» был верен сторож ``canRevert`` фазы 5, и он оказался
    неверен. Узел утверждает ТРИ вещи, и каждая ломается отдельно:

    1. строка журнала у отката есть, и у неё правильные команда и актор;
    2. каждое действие хода помечено ``undone_by``;
    3. помечено номером ИМЕННО этого действия отката, а не любым непустым.

    Третье — не придирка: ``undone_by``, проставленный чужим номером, проходит
    проверку на непустоту, а «откатить откат» после него адресует не то
    действие.
    """
    client_id = test_bus.seed_client(owner, domain)
    run_id = test_revert_scope.seed_run(owner, domain.tenant_id, domain.admin.user_id, client_id)

    with psycopg.connect(migrated_db) as writer:
        first = test_revert_scope.act(
            writer, domain.tenant_id, domain.admin.user_id, client_id, run_id=run_id
        )
        writer.execute(
            "update public.client set kpp = %s, updated_at = now() where id = %s",
            ("770701001", client_id),
        )
        second = test_revert_scope.act(
            writer, domain.tenant_id, domain.admin.user_id, client_id, run_id=run_id
        )
        writer.execute(
            "update public.client set legal_address = %s, updated_at = now() where id = %s",
            ("Москва, Тверская, 1", client_id),
        )
        writer.commit()

    await login(client, domain.admin)
    undone = await send(
        client,
        "action.revert_run",
        {"run_id": str(run_id), "client_id": str(client_id)},
        key=f"revert-run-{uuid.uuid4()}",
    )
    assert undone.status_code == 200, undone.text
    revert_action_id = undone.json()["action_id"]

    row = owner.execute(
        "select command, actor_kind, actor_id, outcome, subject_id"
        "  from app.action_log where id = %s",
        (revert_action_id,),
    ).fetchone()
    assert row is not None, "у отката хода нет строки журнала — след действия потерян"
    assert row[0] == "action.revert_run", f"команда в журнале записана как {row[0]!r}"
    assert row[1] == "human", f"откат приписан актору {row[1]!r}"
    assert row[2] == domain.admin.user_id
    assert row[3] == "ok"
    assert row[4] == client_id, "откат встал в журнал не над той карточкой"

    marks = owner.execute(
        "select id, undone_by from app.action_log where id = any(%s) order by id",
        ([first, second],),
    ).fetchall()
    assert [(int(mark[0]), mark[1]) for mark in marks] == [
        (first, revert_action_id),
        (second, revert_action_id),
    ], f"откатанные действия помечены неверно: {marks}"

    # И сам откат откатанным не считается: «откатить откат» обязано быть
    # доступно тем же механизмом.
    assert owner.execute(
        "select undone_by from app.action_log where id = %s", (revert_action_id,)
    ).fetchone() == (None,)
