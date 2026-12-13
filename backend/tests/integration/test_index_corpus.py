"""``ASK-07``/``D-09``: в индекс попадает только наблюдаемое. И граница ``CLIENT-06``.

**Почему фильтр класса стоит НА ВХОДЕ, а не в ответе.** ``derived`` — это вывод
модели. Он написан теми же словами, что и вопрос, потому что был порождён из
похожего вопроса; в top-k он выигрывает у первоисточника систематически, а не
случайно (``PITFALLS.md §8``). Отсеивать его после retrieval поздно: место в
окне он уже занял, и вытеснил оттуда факт, ради которого запрос и делался.

Рубежей у этого фильтра ДВА, и они независимы намеренно. Первый — у писателя
(``corecrm.seed.loader.write_active_spans``, план ``02-08``): ``derived``-записи
вообще не порождают спанов активной версии, и это проверяет
``tests/seed/test_active_spans.py``. Второй — здесь, на входе индексатора. Узлы
ниже проверяют ИМЕННО ВТОРОЙ: ``derived``-спан вставляется в таблицу напрямую,
мимо писателя, — то есть в состоянии, которого писатель не создаёт, но которое
создаст фаза 5, когда у агента появится право записи.

Без этой вставки узел был бы вакуумным: он утверждал бы «``derived`` в store
нет» о корпусе, в котором ``derived``-спанов нет вовсе.

Поднять то, что нужно этим узлам, — как в ``test_index_isolation.py``; модуль
гоняется отдельной сессией pytest по той же причине.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.domain.spans import span_id
from corecrm.seed.loader import write_active_spans
from tests.conftest import WORKER_URL_ENV, resolve_service, service_absent_reason

pytestmark = [pytest.mark.slow, pytest.mark.db]

BUILD_PATH = "/internal/store/build"
RETRIEVE_PATH = "/internal/store/retrieve"
HEALTH_PATH = "/internal/health"

#: Наблюдаемая переписка клиента.
OBSERVED_BODY = "Приёмку по договору подряда закрываем до 30 апреля, акт вышлем в тот же день."

#: **Вывод модели, написанный словами вопроса.** Ровно та форма, которая
#: выигрывает top-k у первоисточника: она короче, она содержит все термины
#: запроса и не содержит ничего лишнего.
DERIVED_TEXT = (
    "Итог по клиенту: приёмка по договору подряда закрывается тридцатого апреля. "
    "Маркер узла: сорокавосьмитысячный."
)

#: Токен, которого нет ни в одном наблюдаемом фрагменте. Если ``derived``-спан
#: окажется в store, вопрос с этим токеном вытащит именно его — и никого больше.
DERIVED_MARKER = "сорокавосьмитысячный"

QUESTION = "Когда закрывается приёмка по договору подряда?"
MARKER_QUESTION = f"Что означает маркер {DERIVED_MARKER}?"


@dataclass(frozen=True, slots=True)
class Contour:
    """Маленький контур одного узла: тенант, клиент, письмо."""

    tenant_id: uuid.UUID
    client_id: uuid.UUID
    source_id: uuid.UUID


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
    """Тенант с одним клиентом, одним наблюдаемым письмом и одной личностью."""
    tenant_id, client_id = uuid.uuid4(), uuid.uuid4()
    role_id, user_id, contact_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    source_id = uuid.uuid4()
    try:
        owner.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"corp-{tenant_id.hex[:12]}", "Тенант узла корпуса"),
        )
        owner.execute(
            "insert into app.role (id, tenant_id, code, display_name)"
            " values (%s, %s, 'admin', 'Администратор')",
            (role_id, tenant_id),
        )
        owner.execute(
            "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
            " values (%s, %s, %s, 'Ответственный', %s)",
            (user_id, tenant_id, f"corp-{user_id.hex[:10]}@example.test", role_id),
        )
        owner.execute(
            "insert into public.client"
            " (id, tenant_id, legal_name, short_name, responsible_user_id)"
            " values (%s, %s, 'ООО «Корпус»', 'Корпус', %s)",
            (client_id, tenant_id, user_id),
        )
        owner.execute(
            "insert into public.contact (id, tenant_id, client_id, full_name)"
            " values (%s, %s, %s, 'Ольга Наумова')",
            (contact_id, tenant_id, client_id),
        )
        owner.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value)"
            " values (%s, %s, %s, 'email', %s)",
            (uuid.uuid4(), tenant_id, contact_id, f"olga-{contact_id.hex[:8]}@example.test"),
        )
        owner.execute(
            "insert into public.interaction"
            " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
            "  subject, body, record_class)"
            " values (%s, %s, %s, %s, 'email', 'in', now(), 'Сроки приёмки', %s, 'observed')",
            (source_id, tenant_id, client_id, contact_id, OBSERVED_BODY),
        )
        # Наблюдаемая заметка — чтобы корпус не состоял из одного письма.
        owner.execute(
            "insert into public.note"
            " (id, tenant_id, client_id, author_user_id, body, record_class, occurred_at)"
            " values (%s, %s, %s, %s, 'Согласовали график поставки на май.', 'observed', now())",
            (uuid.uuid4(), tenant_id, client_id, user_id),
        )
        write_active_spans(owner, tenant_id)
        yield Contour(tenant_id=tenant_id, client_id=client_id, source_id=source_id)
    finally:
        owner.execute("set lock_timeout = '10s'")
        for table in (
            "public.content_span",
            "public.note",
            "public.interaction",
            "public.identity",
            "public.contact",
            "public.client",
            "app.index_state",
            "app.outbox",
            "app.embed_cache",
            "app.app_user",
            "app.role",
        ):
            owner.execute(
                f"delete from {table} where tenant_id = %s",  # имя таблицы из закрытого списка выше
                (tenant_id,),
            )
        owner.execute("delete from app.tenant where id = %s", (tenant_id,))


def _insert_derived_span(
    conn: psycopg.Connection[TupleRow], contour: Contour, *, ord_: int = 900
) -> uuid.UUID:
    """Вставить спан класса ``derived`` активной версии — мимо писателя.

    Ключ считается той же функцией, что и у продукта
    (``corecrm.domain.spans.span_id``): подделанный ключ означал бы, что узел
    проверяет строку, которой в поставке не бывает.
    """
    identifier = span_id(contour.source_id, ord_, ACTIVE_CHUNKER_VERSION)
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, quote, text)"
        " values (%s, %s, 'email', %s, %s, %s, %s, 'derived', %s, %s)",
        (
            identifier,
            contour.tenant_id,
            contour.source_id,
            ord_,
            ACTIVE_CHUNKER_VERSION,
            contour.client_id,
            DERIVED_TEXT,
            DERIVED_TEXT,
        ),
    )
    return identifier


def _build(worker: httpx.Client, contour: Contour) -> dict[str, object]:
    response = worker.post(
        BUILD_PATH,
        json={
            "tenant_id": str(contour.tenant_id),
            "client_id": str(contour.client_id),
            "rebuild": True,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    payload: dict[str, object] = response.json()
    return payload


def _retrieve(worker: httpx.Client, contour: Contour, question: str) -> list[str]:
    response = worker.post(
        RETRIEVE_PATH,
        json={
            "tenant_id": str(contour.tenant_id),
            "client_id": str(contour.client_id),
            "question": question,
            "top_k": 5,
            "rebuild": True,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    return [hit["ref_id"] for hit in response.json()["hits"]]


def _count(conn: psycopg.Connection[TupleRow], sql: str, *params: object) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None, sql
    return int(row[0])


# ---------------------------------------------------------------------------
# ASK-07: только наблюдаемое
# ---------------------------------------------------------------------------


def test_only_observed(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``derived``-спан не увеличивает store ни на один чанк.

    Утверждение снято ДО retrieval и числом: строк в таблице стало на одну
    больше, а чанков в store — столько же. Проверка «его нет в top-k» слабее:
    она выполнялась бы и тогда, когда фрагмент в индексе есть, но проиграл
    ранжирование, — то есть ровно в том состоянии, ради предотвращения которого
    фильтр и стоит на входе.
    """
    before = _build(worker, contour)
    spans_before = _count(
        owner,
        "select count(*) from public.content_span"
        " where tenant_id = %s and subject_id = %s and chunker_version = %s",
        contour.tenant_id,
        contour.client_id,
        ACTIVE_CHUNKER_VERSION,
    )
    assert int(before["chunk_count"]) == spans_before > 0, (before, spans_before)

    _insert_derived_span(owner, contour)

    spans_after = _count(
        owner,
        "select count(*) from public.content_span"
        " where tenant_id = %s and subject_id = %s and chunker_version = %s",
        contour.tenant_id,
        contour.client_id,
        ACTIVE_CHUNKER_VERSION,
    )
    assert spans_after == spans_before + 1, "вставка не сработала — узел был бы вакуумным"

    after = _build(worker, contour)
    assert after["chunk_count"] == before["chunk_count"], (
        f"вывод модели попал в grounding-индекс: было {before['chunk_count']}, "
        f"стало {after['chunk_count']}"
    )


def test_a_derived_fragment_would_have_won_the_topk_if_it_were_indexed(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """Половина, без которой предыдущий узел не говорит ничего о ЦЕНЕ ошибки.

    Вопрос содержит маркер, которого нет ни в одном наблюдаемом фрагменте.
    Значит попади ``derived``-спан в индекс — он был бы единственным
    лексическим совпадением и занял бы первое место. Он не попал, и поэтому на
    этот вопрос система не находит ничего: пустой top-k здесь — правильный
    ответ, а не отказ.
    """
    derived_id = _insert_derived_span(owner, contour)

    observed_with_marker = _count(
        owner,
        "select count(*) from public.content_span"
        " where tenant_id = %s and record_class = 'observed' and text like %s",
        contour.tenant_id,
        f"%{DERIVED_MARKER}%",
    )
    assert observed_with_marker == 0, "маркер встречается в наблюдаемом — узел вакуумен"

    hits = _retrieve(worker, contour, MARKER_QUESTION)
    assert str(derived_id) not in hits, hits

    # И на обычном вопросе store продолжает отвечать — фильтр не выключил всё.
    assert _retrieve(worker, contour, QUESTION), "store перестал находить наблюдаемое"


def test_the_corpus_is_interactions_and_notes_of_the_active_version(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``D-09``/``D-05``: корпус — ``interaction`` и ``note`` активной версии.

    Спаны версии генератора сида (``seed-1``) лежат в той же таблице и обязаны
    лежать вечно: ими резолвятся ранее выданные ссылки (``ASK-04``). В store они
    не попадают — иначе один абзац занимал бы два места в top-k.
    """
    owner.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, quote, text)"
        " values (%s, %s, 'email', %s, 0, 'seed-1', %s, 'observed', %s, %s)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            contour.source_id,
            contour.client_id,
            OBSERVED_BODY,
            OBSERVED_BODY,
        ),
    )

    built = _build(worker, contour)
    active = _count(
        owner,
        "select count(*) from public.content_span"
        " where tenant_id = %s and subject_id = %s and chunker_version = %s"
        "   and record_class = 'observed'",
        contour.tenant_id,
        contour.client_id,
        ACTIVE_CHUNKER_VERSION,
    )
    versions = {
        str(row[0])
        for row in owner.execute(
            "select distinct chunker_version from public.content_span where tenant_id = %s",
            (contour.tenant_id,),
        ).fetchall()
    }

    assert versions == {"seed-1", ACTIVE_CHUNKER_VERSION}, versions
    assert built["chunk_count"] == active, (built, active, versions)


def test_the_skipped_letters_are_visible_next_to_the_chunk_count(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``D-10``. Письмо без карточки сосчитано, а не пропущено молча.

    Обе стороны счётчика: до вставки таких писем нет — значит число считается, а
    не возвращается константой; после вставки оно ровно одно, и корпус при этом
    не изменился.
    """
    before = _build(worker, contour)
    assert before["skipped_without_client"] == 0, before

    owner.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, null, 'email', 'in', now(), 'Ничьё', %s, 'observed')",
        (uuid.uuid4(), contour.tenant_id, "Письмо, у которого нет карточки клиента."),
    )

    after = _build(worker, contour)
    assert after["skipped_without_client"] == 1, after
    assert after["chunk_count"] == before["chunk_count"], (before, after)


# ---------------------------------------------------------------------------
# CLIENT-06: объявленная граница
# ---------------------------------------------------------------------------


def test_identity_boundary_is_declared(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``CLIENT-06``: ``identity`` наполняется РОВНО двумя объявленными путями.

    **История границы.** Прежняя редакция этого узла (P1, фаза 2) утверждала
    «``identity`` в фазе 2 не заполняется НИ ОДНИМ путём фазы» и требовала:
    «этот узел ОБЯЗАН покраснеть в фазе 3, и это его назначение» — преемником
    были названы требования ``CHAN-*``. Преемник пришёл: план 03-06 начал
    ЧИТАТЬ ``identity`` на exact match адреса, план 03-09 начнёт ПИСАТЬ её
    триаж-решениями. Узел переобъявлен той же дисциплиной — письменно, с
    записью в SUMMARY плана 03-06, как того требовал старый docstring, а не
    удалён молча.

    **Новая граница:**

    * ЧТЕНИЕ ``identity`` каналом законно и объявлено: ``app/mail/ingest.py``
      делает exact match адреса (locked decision фазы: только точное
      совпадение, «over-merge дороже under-merge»);
    * ЗАПИСЬ ``identity`` — только триаж-команды (``app/commands/triage_*``,
      план 03-09): новая личность появляется РЕШЕНИЕМ человека, не магией
      канала. До 03-09 писателей в продукте ноль — проба ниже это и держит;
    * ВТОРОЙ писатель объявлен планом 10-15 ПИСЬМЕННО и заранее: команды
      импорта (``app/commands/import_*``, план 10-16) заводят identity новым
      лицам решением человека, применившего предпросмотр; сопоставление
      импорта только читает, той же формой, что каналы;
    * ТРЕТИЙ путь — не писатель личностей, а ПЕРЕСЧЁТ ПРОИЗВОДНОГО КЛЮЧА:
      команда ``tenant.set_layer`` (``app/commands/tenant_set_layer.py``, план
      ``12-14``, ``D-12-19``) правит ТОЛЬКО ``match_key`` уже существующих строк,
      когда контур включает или меняет реализацию канонизации. Новой личности,
      ``value``, привязки к контакту она не пишет. Исключение узкое: в этом
      файле снимается ровно форма «правится один ``match_key``», а INSERT, DELETE
      и правка любой другой колонки ``identity`` там краснят узел так же, как
      везде. Переобъявлено планом ``12-19`` письменно: путь пришёл в ``12-14``
      без правки этого узла (модуль медленный, быстрая полоса его не видит) и
      найден полной полосой;
    * сид (``corecrm/seed``) кладёт синтетические строки — это данные, а не
      механизм (та же оговорка, что в прежней редакции), и он же — канарейка
      пробы: настоящий INSERT сида обязан совпадать с образцом, иначе проба
      неотличима от выключенной;
    * ``CLIENT-06`` P2 остаётся расщеплённым: вероятностные привязки
      запрещены и дальше — прямой ссылки ``interaction.identity_id`` нет и не
      появилось, письмо привязывается через ``contact_id``
      (identity → contact → client).
    """
    import re as _re
    from pathlib import Path as _Path

    source_root = _Path(__file__).resolve().parents[2] / "src" / "corecrm"
    write_probe = _re.compile(
        r"(insert\s+into|update|delete\s+from)\s+public\.identity", _re.IGNORECASE
    )
    # ``app/commands/import_`` — ВТОРОЙ писатель, объявленный планом ``10-15``
    # (``triage_attach.py``, абзац о границе): команды импорта (``10-16``,
    # ``import.apply``) заводят identity новым лицам РЕШЕНИЕМ человека,
    # применившего предпросмотр. Сопоставление (``app/imports/match.py``) только
    # читает — той же формой, что каналы, — и в список писателей не входит.
    # ``app/tenants/deletion.py`` (план ``12.1-10``) — не писатель личности, а словарь уборки
    # контура, переехавший из ``seed/loader.py``: его ``delete from public.identity`` снимает
    # ВСЕ личности контура владельцем — сидом перед засевом и удалением контура. Новой личности
    # он не заводит и чужой не правит.
    allowed = ("seed/", "app/commands/triage_", "app/commands/import_", "app/tenants/deletion.py")
    # ТРЕТИЙ путь (переобъявлен планом ``12-19``): пересчёт производного ключа
    # командой ``tenant.set_layer`` (план ``12-14``, ``D-12-19``). Снимается ТОЛЬКО
    # форма, где ``set`` правит один ``match_key`` (за значением нет запятой); любая
    # иная запись в ``identity`` в этом файле остаётся нарушением.
    key_recompute_path = "app/commands/tenant_set_layer.py"
    key_recompute = _re.compile(
        r"update\s+public\.identity\s+as\s+\w+\s+set\s+match_key\s*=\s*\w+\.\w+\b(?!\s*,)",
        _re.IGNORECASE,
    )

    offenders = []
    for path in sorted(source_root.rglob("*.py")):
        relative = path.relative_to(source_root).as_posix()
        if relative.startswith(allowed):
            continue
        text = path.read_text("utf-8")
        if relative == key_recompute_path:
            text = key_recompute.sub("", text)
        if write_probe.search(text):
            offenders.append(relative)
    assert offenders == [], (
        f"identity пишут вне объявленных путей: {offenders}. Запись новой личности — "
        "только триаж-команда (решение человека); канал читает, но не пишет. "
        "Новый путь — письменное переобъявление этой границы, не молчаливое добавление."
    )

    # Канарейка пробы: настоящий писатель сида обязан совпадать с образцом.
    loader_source = (source_root / "seed" / "loader.py").read_text("utf-8")
    assert write_probe.search(loader_source), (
        "проба разошлась с формой настоящего INSERT в identity — гейт выключен молча"
    )

    # Канарейки третьего пути: исключение совпадает с настоящим пересчётом (иначе оно
    # пустое и путь съехал молча) и НЕ покрывает правку второй колонки.
    recompute_source = (source_root / key_recompute_path).read_text("utf-8")
    assert key_recompute.search(recompute_source), (
        f"исключение пересчёта ключа не совпало ни с одной строкой {key_recompute_path} — "
        "пересчёт съехал или переписан, и граница CLIENT-06 переобъявлена впустую"
    )
    assert not key_recompute.search(
        "update public.identity as i set match_key = v.match_key, value = v.value"
    ), "исключение пересчёта ключа покрывает правку value — граница расширена молча"

    columns = {
        str(row[0])
        for row in owner.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'interaction'"
        ).fetchall()
    }
    assert "identity_id" not in columns, (
        "у взаимодействия появилась прямая привязка к личности — это P2 требования "
        "CLIENT-06 (вероятностные привязки), и он по-прежнему запрещён. Переобъявите "
        "границу письменно, а не удаляйте узел молча."
    )


def test_the_tenant_store_is_not_built_in_this_phase(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], contour: Contour
) -> None:
    """``D-08``. ``scope_kind='tenant'`` не пишется ни разу.

    Форма ключа в ``app.index_state`` заложена ревизией ``0003`` — ретрофита не
    будет. Но потребители tenant-store это триаж (фаза 3) и агент (фаза 5), и
    строить его сейчас значило бы держать в памяти индекс, которого никто не
    спрашивает, и платить за него временем сборки на каждом тенанте.

    Не вакуумно: клиентская строка после сборки ЕСТЬ, то есть писатель у таблицы
    появился и «строк с tenant нет» не означает «строк нет вовсе».
    """
    _build(worker, contour)

    tenant_rows = _count(
        owner,
        "select count(*) from app.index_state where tenant_id = %s and scope_kind = 'tenant'",
        contour.tenant_id,
    )
    client_rows = _count(
        owner,
        "select count(*) from app.index_state where tenant_id = %s and scope_kind = 'client'",
        contour.tenant_id,
    )

    assert tenant_rows == 0, "tenant-store построен вопреки D-08"
    assert client_rows > 0, (
        "клиентской строки состояния нет — узел про её отсутствие был бы вакуумным"
    )
