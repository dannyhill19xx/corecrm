"""``ENGINE-05``: индекс — расходуемое производное от Postgres.

Полная пересборка с нуля обязана быть штатной операцией, а не восстановлением
после аварии. Проверяется это НАБЛЮДАЕМЫМ результатом — набором ``ref_id`` в
top-k на том же вопросе, — а не временем и не внутренним состоянием: форма
унаследована от ``tests/seed/test_determinism.py``, где сравнивается
readback-дайджест, а не то, что процесс о себе думает.

Рядом живёт вторая половина ``D-30``: инвалидация. Запись через шину команд
кладёт событие в ``app.outbox``; загрузчик сида, который пишет напрямую, бампит
``epoch`` явным запросом. Оба пути сходятся в ОДНОМ столбце — и узлы ниже
проверяют оба, потому что механизм, работающий на одном пути из двух, хуже
отсутствующего: он создаёт уверенность.

Поднять то, что нужно этим узлам, — как в ``test_index_isolation.py``; модуль
гоняется отдельной сессией pytest по той же причине.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.seed.loader import bump_index_epochs, max_index_epoch, write_active_spans
from tests.conftest import WORKER_URL_ENV, resolve_service, service_absent_reason

pytestmark = [pytest.mark.slow, pytest.mark.db]

BUILD_PATH = "/internal/store/build"
RETRIEVE_PATH = "/internal/store/retrieve"
HEALTH_PATH = "/internal/health"

LETTERS = (
    ("Сроки приёмки", "Приёмку по договору подряда закрываем до 30 апреля."),
    ("Оплата", "Счёт на предоплату выставим в понедельник, реквизиты прежние."),
    ("Контакты", "Ответственный по проекту сменился: теперь это Ольга Наумова."),
)

QUESTION = "Когда закрываем приёмку по договору подряда?"


@dataclass(frozen=True, slots=True)
class Contour:
    tenant_id: uuid.UUID
    client_id: uuid.UUID


@pytest.fixture
def worker_url() -> str:
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    return url.rstrip("/")


@pytest.fixture
def worker(worker_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=worker_url, timeout=300.0) as client:
        health = client.get(HEALTH_PATH)
        assert health.status_code in (200, 503), health.status_code
        yield client


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def contour(owner: psycopg.Connection[TupleRow]) -> Iterator[Contour]:
    """Тенант с одним клиентом и тремя письмами."""
    tenant_id, client_id = uuid.uuid4(), uuid.uuid4()
    role_id, user_id = uuid.uuid4(), uuid.uuid4()
    try:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"reb-{tenant_id.hex[:12]}", "Тенант узла пересборки"),
        )
        owner.execute(
            "insert into app.role (id, tenant_id, code, display_name)"
            " values (%s, %s, 'admin', 'Администратор')",
            (role_id, tenant_id),
        )
        owner.execute(
            "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
            " values (%s, %s, %s, 'Ответственный', %s)",
            (user_id, tenant_id, f"reb-{user_id.hex[:10]}@example.test", role_id),
        )
        owner.execute(
            "insert into public.client"
            " (id, tenant_id, legal_name, short_name, responsible_user_id)"
            " values (%s, %s, 'ООО «Пересборка»', 'Пересборка', %s)",
            (client_id, tenant_id, user_id),
        )
        for subject, body in LETTERS:
            owner.execute(
                "insert into public.interaction"
                " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
                "  record_class)"
                " values (%s, %s, %s, 'email', 'in', now(), %s, %s, 'observed')",
                (uuid.uuid4(), tenant_id, client_id, subject, body),
            )
        write_active_spans(owner, tenant_id)
        yield Contour(tenant_id=tenant_id, client_id=client_id)
    finally:
        owner.execute("set lock_timeout = '10s'")
        for table in (
            "public.content_span",
            "public.interaction",
            "public.client",
            "app.index_state",
            "app.outbox",
            "app.embed_cache",
            "app.app_user",
            "app.role",
        ):
            # имя таблицы приходит из закрытого списка выше, а не снаружи
            owner.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        owner.execute("delete from app.tenant where id = %s", (tenant_id,))


def _retrieve(
    worker: httpx.Client, contour: Contour, *, rebuild: bool = False
) -> dict[str, object]:
    response = worker.post(
        RETRIEVE_PATH,
        json={
            "tenant_id": str(contour.tenant_id),
            "client_id": str(contour.client_id),
            "question": QUESTION,
            "top_k": 5,
            "rebuild": rebuild,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    payload: dict[str, object] = response.json()
    return payload


def _refs(payload: dict[str, object]) -> list[str]:
    hits = payload["hits"]
    assert isinstance(hits, list)
    return [str(hit["ref_id"]) for hit in hits]


def _state(conn: psycopg.Connection[TupleRow], contour: Contour) -> tuple[object, ...] | None:
    row = conn.execute(
        "select epoch, watermark_outbox_id, chunk_count, skipped_without_client, built_at,"
        "       embed_model_version, engine_version, chunker_version"
        "  from app.index_state"
        " where tenant_id = %s and scope_kind = 'client' and scope_id = %s and audience = 'user'",
        (contour.tenant_id, contour.client_id),
    ).fetchone()
    return None if row is None else tuple(row)


def _rewrite_active_spans(conn: psycopg.Connection[TupleRow], contour: Contour) -> None:
    """Перенарезать корпус активной версии после добавления письма.

    ``write_active_spans`` не идемпотентен по построению: ключ спана
    детерминирован (``uuid5(source_id|ord|chunker_version)``), поэтому повторный
    проход по тем же источникам упирается в первичный ключ. Это свойство, а не
    дефект — строки активной версии кладутся один раз, — и в поставке
    повторяемость даёт уборка контура перед загрузкой. Здесь делается то же
    самое, в том же порядке: снести активную версию и положить заново.

    Детерминированность ключа при этом сохраняет ВСЕ прежние ``ref_id``: узел
    ниже сравнивает списки, и если бы они менялись от одной перенарезки, он
    краснел бы по причине, не имеющей отношения к своему предмету.
    """
    conn.execute(
        "delete from public.content_span where tenant_id = %s and chunker_version = %s",
        (contour.tenant_id, ACTIVE_CHUNKER_VERSION),
    )
    write_active_spans(conn, contour.tenant_id)


def _publish(conn: psycopg.Connection[TupleRow], contour: Contour) -> None:
    """Событие в очередь — ровно в той форме, в какой его кладёт шина команд.

    Форма скопирована с ``corecrm.app.bus`` (``subject_kind``/``subject_id`` в
    ``payload``), а не придумана: индексатор читает скоуп события именно оттуда,
    и узел на выдуманной форме проверял бы не тот механизм.
    """
    conn.execute(
        "insert into app.outbox (tenant_id, subject, payload) values (%s, %s, %s::jsonb)",
        (
            contour.tenant_id,
            "client.add_note",
            json.dumps(
                {
                    "action_id": 1,
                    "command": "client.add_note",
                    "subject_kind": "client",
                    "subject_id": str(contour.client_id),
                    "actor_kind": "user",
                    "actor_id": str(uuid.uuid4()),
                },
                ensure_ascii=False,
            ),
        ),
    )


# ---------------------------------------------------------------------------
# ENGINE-05: пересборка ничего не меняет
# ---------------------------------------------------------------------------


def test_a_full_rebuild_does_not_change_the_answer(worker: httpx.Client, contour: Contour) -> None:
    """Полная пересборка с нуля даёт тот же набор ``ref_id`` на том же вопросе.

    Сравнивается СПИСОК, а не множество: порядок top-k это и есть ранжирование,
    и пересборка, переставившая первые два фрагмента местами, поменяла бы ответ
    человеку, оставшись «тем же набором».
    """
    first = _refs(_retrieve(worker, contour, rebuild=True))
    assert first, "top-k пуст — сравнивать было бы нечего"

    second = _refs(_retrieve(worker, contour, rebuild=True))
    third = _refs(_retrieve(worker, contour, rebuild=False))

    assert second == first, (first, second)
    assert third == first, "ответ из кэша разошёлся с ответом после пересборки"


def test_the_rebuild_gate_actually_catches(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """**Проба срывом.** С изменённым корпусом набор ``ref_id`` меняется.

    Без неё «пересборка не меняет ответ» было бы выполнено и store'ом, который
    вообще не пересобирается: сравнение двух одинаковых кэшированных ответов
    зелено всегда.
    """
    before = _refs(_retrieve(worker, contour, rebuild=True))

    letter_id = uuid.uuid4()
    owner.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', now(), 'Приёмка',"
        "         'Приёмку по договору подряда переносим: закрываем не раньше мая.',"
        "         'observed')",
        (letter_id, contour.tenant_id, contour.client_id),
    )
    _rewrite_active_spans(owner, contour)

    after = _refs(_retrieve(worker, contour, rebuild=True))

    assert after != before, (
        "корпус изменился, а top-k нет — значит store не пересобирается, "
        "и предыдущий узел ничего не проверяет"
    )
    assert set(before) <= set(after) or len(after) >= len(before), (before, after)


def test_changing_the_chunker_version_does_not_delete_the_previous_rows(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``D-05``/``ASK-04``. Строки прежних версий живут вечно и не индексируются.

    Уникальности по ``(source_id, ord)`` нет намеренно, ``update`` на таблицу не
    выдан: ранее выданные ссылки обязаны продолжать резолвиться. Узел
    утверждает, что ЭТОТ план не удалил ни строк прежней версии, ни строк
    активной, — и краснеет, если писателя активной версии не было вовсе.
    """
    source_row = owner.execute(
        "select source_id from public.content_span where tenant_id = %s limit 1",
        (contour.tenant_id,),
    ).fetchone()
    assert source_row is not None
    owner.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, quote, text)"
        " values (%s, %s, 'email', %s, 0, 'seed-1', %s, 'observed', %s, %s)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            source_row[0],
            contour.client_id,
            LETTERS[0][1],
            LETTERS[0][1],
        ),
    )

    built = _retrieve(worker, contour, rebuild=True)

    versions = dict(
        (str(row[0]), int(row[1]))
        for row in owner.execute(
            "select chunker_version, count(*) from public.content_span"
            " where tenant_id = %s group by 1 order by 1",
            (contour.tenant_id,),
        ).fetchall()
    )
    assert set(versions) == {"seed-1", ACTIVE_CHUNKER_VERSION}, versions
    assert all(count > 0 for count in versions.values()), versions
    assert built["chunk_count"] == versions[ACTIVE_CHUNKER_VERSION], (built, versions)


# ---------------------------------------------------------------------------
# D-30: одна инвалидация на оба пути записи
# ---------------------------------------------------------------------------


def test_the_index_state_carries_the_numbers_of_the_build(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """После сборки строка состояния заполнена, и ни одно из чисел не ``NULL``.

    До этого плана у ``app.index_state`` не было писателя вовсе: таблица
    существовала с фазы 1 и была пуста. «Форма ключа заложена» и «состояние
    пишется» — разные факты, и второй проверяется здесь.
    """
    assert _state(owner, contour) is None, "строка состояния существует до первой сборки"

    _retrieve(worker, contour, rebuild=True)

    state = _state(owner, contour)
    assert state is not None, "сборка не записала состояние индекса"
    epoch, watermark, chunks, skipped, built_at, embed, engine, chunker = state

    assert int(epoch) >= 1, epoch
    assert watermark is None, "событий не было — отметка обязана быть пустой, а не нулевой"
    assert chunks is not None and int(chunks) > 0, chunks
    assert skipped is not None and int(skipped) == 0, skipped
    assert built_at is not None
    assert str(chunker) == ACTIVE_CHUNKER_VERSION, chunker
    assert "@" in str(embed), f"версия эмбеддера без геометрии: {embed}"
    assert str(engine) and "недоступна" not in str(engine), engine


def test_an_event_on_the_bus_raises_the_epoch(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Первый путь записи: событие в ``app.outbox`` поднимает ``epoch`` и двигает отметку.

    Числа берутся из БАЗЫ, а не из ответа воркера: ответ мог бы отдавать своё
    представление о свежести, и узел проверял бы согласие процесса с самим
    собой.
    """
    _retrieve(worker, contour, rebuild=True)
    before = _state(owner, contour)
    assert before is not None

    _publish(owner, contour)
    _retrieve(worker, contour)

    after = _state(owner, contour)
    assert after is not None
    assert int(after[0]) > int(before[0]), f"epoch не поднялся: {before[0]} → {after[0]}"
    assert after[1] is not None, "отметка очереди не сдвинулась"


def test_a_second_question_after_the_same_event_does_not_raise_the_epoch_again(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Отметка делает инвалидацию идемпотентной.

    Без неё каждый вопрос поднимал бы epoch заново, и store пересобирался бы
    ВСЕГДА — то есть ленивая сборка (D-28) превратилась бы в сборку на каждый
    вопрос, а первое ожидание — в постоянное.
    """
    _retrieve(worker, contour, rebuild=True)
    _publish(owner, contour)
    _retrieve(worker, contour)
    after_first = _state(owner, contour)
    assert after_first is not None

    _retrieve(worker, contour)
    after_second = _state(owner, contour)
    assert after_second is not None

    assert int(after_second[0]) == int(after_first[0]), (after_first[0], after_second[0])


def test_a_direct_write_raises_the_epoch_through_an_explicit_bump(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Второй путь записи: загрузчик сида бампит ``epoch`` ЯВНО, а не подделывает событие.

    Подделанное событие неотличимо от настоящего в журнале, который существует
    ради достоверности, — поэтому загрузчик правит тот же столбец напрямую.
    Проверяется здесь ровно продуктовая функция
    (``corecrm.seed.loader.bump_index_epochs``), а не её копия.

    Заодно проверяется свойство, ради которого максимум читается ДО уборки:
    новый epoch строго больше прежнего максимума. Без него пересид обнулял бы
    счётчик, и store, собранный до него, выглядел бы свежим после.
    """
    _retrieve(worker, contour, rebuild=True)
    before = _state(owner, contour)
    assert before is not None
    base = max_index_epoch(owner, contour.tenant_id)
    assert base == int(before[0])

    # Как в загрузчике: уборка сносит состояние, максимум снят заранее.
    owner.execute("delete from app.index_state where tenant_id = %s", (contour.tenant_id,))
    touched = bump_index_epochs(owner, contour.tenant_id, base_epoch=base)

    assert touched == 1, touched
    after = _state(owner, contour)
    assert after is not None
    assert int(after[0]) == base + 1 > int(before[0]), (before[0], after[0], base)
    assert int(after[0]) > int(before[0]), (
        "epoch после пересида не больше прежнего — store, собранный до, останется выглядеть свежим"
    )
    assert after[2] is None, "бамп записал число чанков, которого у него нет"
    assert str(after[7]) == ACTIVE_CHUNKER_VERSION, after[7]


def test_a_stale_store_is_rebuilt_before_the_answer(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Устаревший store не отдаётся: он пересобирается ПЕРЕД ответом.

    Наблюдается это по составу ответа: письмо, добавленное после сборки,
    появляется в top-k только потому, что epoch поднялся и store пересобрался.
    Флаг ``rebuild`` при этом НЕ используется — иначе узел проверял бы ручную
    пересборку вместо автоматической инвалидации.
    """
    before = _refs(_retrieve(worker, contour, rebuild=True))

    owner.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', now(), 'Приёмка',"
        "         'Приёмку по договору подряда переносим на май, акт позже.', 'observed')",
        (uuid.uuid4(), contour.tenant_id, contour.client_id),
    )
    _rewrite_active_spans(owner, contour)

    # Без события store остаётся свежим по построению: прямая запись в БД
    # событий не порождает, и это ровно та дыра, которую закрывает явный бамп.
    unchanged = _refs(_retrieve(worker, contour))
    assert unchanged == before, "store пересобрался без единого признака устаревания"

    _publish(owner, contour)
    changed = _refs(_retrieve(worker, contour))

    assert changed != before, (before, changed)
