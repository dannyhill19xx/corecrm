"""Корпус активной версии существует ПО ПОСТРОЕНИЮ, а не по намерению (D-11).

Индексатор фазы 2 читает ``content_span`` строго по активной версии нарезки
(D-05). Если этой версии в таблице нет ни одной строки, он соберёт пустой store,
и «модель не нашла» станет неотличимо от «нечего было искать» — самый дорогой
класс отказа для продукта, у которого Core Value это «ответ по всей истории».

Поэтому у активной версии назван писатель, и здесь проверяется, что он
действительно пишет: ``group by chunker_version`` после сида обязан показать
ровно две версии, и обе непустые. Утверждение о ФАКТЕ, а не о намерении.

Писатель — загрузчик сида, а не индексатор, и это следствие топологии: индексатор
по D-16 живёт в ``corecrm_worker``, который не может импортировать ``corecrm``
(колесо движка пиннит ``fastapi`` и ``httpx`` против версий бэкенда). Аннотация
D-11 в ``02-CONTEXT.md`` называет его поимённо, и один из узлов ниже сверяет эту
аннотацию с тем, кто реально вставляет строки.

**Строки прежней версии не трогаются.** Уникальности по ``(source_id, ord)`` нет
намеренно, ``update`` на таблицу не выдан: ранее выданные ссылки обязаны
продолжать резолвиться (D-05, ASK-04). Отдельный узел считает строки версии сида
до и после прохода.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, clean_body
from corecrm.app.messenger.channels import CHANNELS
from corecrm.app.telephony.ingest import CALL_CHANNEL
from corecrm.cli import main
from corecrm.seed import anchors, loader
from corecrm.seed.generator import Dataset, generated_block
from corecrm.seed.loader import LoadReport
from corecrm.seed.profiles import CHUNKER_VERSION as SEED_CHUNKER_VERSION
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import TEST_MASTER_SEED, small_test_dataset

pytestmark = [pytest.mark.slow, pytest.mark.db]

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTEXT_DOC = REPO_ROOT / ".planning" / "phases" / "02-core-value-span" / "02-CONTEXT.md"

#: Ключи мессенджерных каналов — СПРОШЕНЫ у реестра, а не выписаны: выписанный
#: список совпадает с реестром ровно до третьего канала и разойдётся молча,
#: потому что предикат ``<> all(...)`` не падает от того, что стал шире.
MESSENGER_CHANNELS: tuple[str, ...] = tuple(CHANNELS)

#: Вид источника у фрагмента ЗВОНКА. Спрошен у приёмника телефонии, а не набран
#: литералом: ключ канала живёт одним домом, и прибитый здесь разошёлся бы с
#: реестром молча — предикат ``<> %s`` не падает от того, что перестал что-либо
#: исключать, он просто снова начинает краснеть на всех 645 спанах разговора.
CALL_SPAN_KIND: str = CALL_CHANNEL


@dataclass(frozen=True, slots=True)
class Loaded:
    """Контур сида, загруженный один раз на модуль."""

    dsn: str
    dataset: Dataset
    manifest: dict[str, Any]
    report: LoadReport


@pytest.fixture(scope="module")
def loaded(migrated_db: str) -> Iterator[Loaded]:
    """Одна настоящая загрузка сида на весь модуль.

    Модульная область видимости, а не функциональная: загрузка малого профиля
    стоит секунды, а все узлы ниже читают одно и то же состояние и ничего в нём
    не меняют.

    Зовётся ``loader.load``, а не CLI: узлам нужен ОТЧЁТ — числа спанов активной
    версии и пропущенных писем (D-10), — а команда возвращает код возврата.
    Путь через CLI при этом покрыт: его гоняет ``test_determinism`` и
    ``test_seed_cli``, и они падают, если команда перестанет звать этот же
    загрузчик. Манифест собирается ровно теми же двумя вызовами, что делает
    ``cli._cmd_seed``.
    """
    dataset = small_test_dataset()
    manifest = anchors.build_manifest(generated=generated_block(dataset), anchors=dataset.anchors)
    report = loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
    try:
        yield Loaded(dsn=migrated_db, dataset=dataset, manifest=manifest, report=report)
    finally:
        _wipe_seed_tenant(migrated_db, dataset.tenant.id)


@pytest.fixture
def conn(loaded: Loaded) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(loaded.dsn, autocommit=True) as connection:
        yield connection


def _rows(conn: psycopg.Connection[TupleRow], sql: str, *params: object) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute(sql, params).fetchall()]


def _one(conn: psycopg.Connection[TupleRow], sql: str, *params: object) -> Any:
    row = conn.execute(sql, params).fetchone()
    assert row is not None, sql
    return row[0]


# ---------------------------------------------------------------------------
# Две версии в таблице, и обе непустые
# ---------------------------------------------------------------------------


def test_the_table_carries_exactly_two_chunker_versions(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """``group by chunker_version`` — ровно две версии, обе непустые (D-11).

    Это тот самый узел, ради которого писатель вообще появился: без него план
    02-13 собрал бы пустой store, а обнаружилось бы это на вопросе пользователя.
    """
    counts = dict(
        _rows(
            conn,
            "select chunker_version, count(*) from public.content_span"
            " where tenant_id = %s group by 1 order by 1",
            loaded.dataset.tenant.id,
        )
    )

    assert set(counts) == {SEED_CHUNKER_VERSION, ACTIVE_CHUNKER_VERSION}, counts
    assert counts[SEED_CHUNKER_VERSION] > 0, counts
    assert counts[ACTIVE_CHUNKER_VERSION] > 0, counts


def test_the_previous_version_is_not_touched(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Строк версии сида ровно столько, сколько породил генератор (D-05).

    Проход активной версии кладёт строки РЯДОМ, а не вместо: ``update`` на
    таблицу не выдан, уникальности по ``(source_id, ord)`` нет, и ранее выданные
    ссылки обязаны продолжать резолвиться.
    """
    seeded = _one(
        conn,
        "select count(*) from public.content_span where tenant_id = %s and chunker_version = %s",
        loaded.dataset.tenant.id,
        SEED_CHUNKER_VERSION,
    )
    assert int(seeded) == len(loaded.dataset.spans)

    # И сами строки те же: идентификаторы совпадают целиком, а не только числом.
    ids = {
        row[0]
        for row in _rows(
            conn,
            "select id from public.content_span where tenant_id = %s and chunker_version = %s",
            loaded.dataset.tenant.id,
            SEED_CHUNKER_VERSION,
        )
    }
    assert ids == {span.id for span in loaded.dataset.spans}


# ---------------------------------------------------------------------------
# Состав корпуса: кто получает спаны активной версии, а кто нет
# ---------------------------------------------------------------------------


def test_every_observed_record_with_a_body_has_active_spans(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """У каждого ``observed``-письма и каждой ``observed``-заметки спаны есть.

    Считается по ИСТОЧНИКАМ, а не по числу строк: «спанов много» выполнялось бы
    и тогда, когда половина переписки не попала в корпус вовсе.
    """
    missing = _rows(
        conn,
        "select i.id from public.interaction i"
        " where i.tenant_id = %s and i.record_class = 'observed'"
        "   and i.client_id is not null and btrim(i.body) <> ''"
        "   and not exists (select 1 from public.content_span s"
        "                    where s.tenant_id = i.tenant_id and s.source_id = i.id"
        "                      and s.chunker_version = %s)",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
    )
    assert missing == [], f"письма без спанов активной версии: {missing[:5]}"

    missing_notes = _rows(
        conn,
        "select n.id from public.note n"
        " where n.tenant_id = %s and n.record_class = 'observed'"
        "   and btrim(n.body) <> ''"
        "   and not exists (select 1 from public.content_span s"
        "                    where s.tenant_id = n.tenant_id and s.source_id = n.id"
        "                      and s.chunker_version = %s)",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
    )
    assert missing_notes == [], f"заметки без спанов активной версии: {missing_notes[:5]}"


def test_a_derived_record_gets_no_active_span_at_all(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Вывод модели в grounding-корпус не попадает (D-09, ASK-07).

    Фильтр стоит на входе ПИСАТЕЛЯ, а не только на входе индексатора: не
    порождать такие строки надёжнее, чем отсеивать их вторым рубежом. Рубеж в
    плане 02-13 остаётся, но как канарейка.

    Обратная половина — в наборе ``derived``-записи ЕСТЬ: иначе «ни одной» было
    бы выполнено пустотой, а не фильтром.
    """
    derived_notes = _one(
        conn,
        "select count(*) from public.note where tenant_id = %s and record_class = 'derived'",
        loaded.dataset.tenant.id,
    )
    assert int(derived_notes) > 0, "в наборе нет derived-записей — узел был бы вакуумным"

    leaked = _rows(
        conn,
        "select s.id, s.source_id from public.content_span s"
        "  join public.note n on n.tenant_id = s.tenant_id and n.id = s.source_id"
        " where s.tenant_id = %s and s.chunker_version = %s and n.record_class = 'derived'",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
    )
    assert leaked == [], f"вывод модели попал в корпус активной версии: {leaked[:5]}"

    # То же по классу самой строки спана: писатель обязан ставить класс явно,
    # а не полагаться на умолчание `observed` ревизии 0003.
    classes = {
        row[0]
        for row in _rows(
            conn,
            "select distinct record_class from public.content_span"
            " where tenant_id = %s and chunker_version = %s",
            loaded.dataset.tenant.id,
            ACTIVE_CHUNKER_VERSION,
        )
    }
    assert classes == {"observed"}, classes


def test_an_interaction_without_a_client_is_counted_not_dropped_silently(
    migrated_db: str, loaded: Loaded
) -> None:
    """D-10: пропущенное считается и возвращается ЧИСЛОМ.

    Класть такую запись некуда — tenant-store в этой фазе не строится (D-08), —
    но молчаливый пропуск это ровно тот дефект, где «дырявая история»
    неотличима от «модель не нашла».

    Проверяются ОБЕ стороны счётчика: на профиле сида пропущенных ноль (значит
    число считается, а не возвращается константой), а на своём контуре из двух
    писем — ровно одно, и корпус при этом непуст.

    Контур свой, а не сидовый: :func:`write_active_spans` не идемпотентен по
    построению — ключ спана детерминирован, поэтому повторный проход по тем же
    источникам упирается в первичный ключ. Это свойство, а не дефект: строки
    активной версии кладутся один раз, а повторяемость даёт уборка контура перед
    загрузкой.
    """
    from corecrm.seed import loader as seed_loader

    assert loaded.report.skipped_without_client == 0, (
        "в профиле сида уже есть письма без карточки — число ниже ничего не покажет"
    )
    assert loaded.report.active_spans > 0, loaded.report.active_spans

    tenant_id = uuid.uuid4()
    client_id = uuid.uuid4()
    role_id = uuid.uuid4()
    user_id = uuid.uuid4()
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        try:
            conn.execute(
                "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
                (tenant_id, f"orphan-{tenant_id.hex[:10]}", "Контур одного узла"),
            )
            conn.execute(
                "insert into app.role (id, tenant_id, code, display_name)"
                " values (%s, %s, 'admin', 'Администратор')",
                (role_id, tenant_id),
            )
            conn.execute(
                "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
                " values (%s, %s, %s, 'Ответственный', %s)",
                (user_id, tenant_id, f"orphan-{user_id.hex[:8]}@example.test", role_id),
            )
            conn.execute(
                "insert into public.client"
                " (id, tenant_id, legal_name, short_name, responsible_user_id)"
                " values (%s, %s, 'ООО «Своя»', 'Своя', %s)",
                (client_id, tenant_id, user_id),
            )
            for holder in (client_id, None):
                conn.execute(
                    "insert into public.interaction"
                    " (id, tenant_id, client_id, channel, direction, occurred_at, subject,"
                    "  body, record_class)"
                    " values (%s, %s, %s, 'email', 'in', now(), 'Сроки',"
                    "         'Подтверждаем срок поставки.', 'observed')",
                    (uuid.uuid4(), tenant_id, holder),
                )

            skipped, written = seed_loader.write_active_spans(conn, tenant_id)

            assert skipped == 1, skipped
            assert written > 0, "письмо с карточкой не попало в корпус"
            orphaned = _one(
                conn,
                "select count(*) from public.content_span"
                " where tenant_id = %s and subject_id is null",
                tenant_id,
            )
            assert int(orphaned) == 0, "письмо без карточки всё же попало в корпус"
        finally:
            for table in (
                "public.content_span",
                "public.interaction",
                "public.client",
                "app.app_user",
                "app.role",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
            conn.execute("delete from app.tenant where id = %s", (tenant_id,))


# ---------------------------------------------------------------------------
# Форма строки активной версии
# ---------------------------------------------------------------------------


def test_the_scope_of_an_active_span_is_the_client(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """``subject_id`` — карточка источника, тот же, что проставила задача 3.

    Иначе RESTRICTIVE-политика ревизии ``0008`` молча отказала бы всем: она
    спрашивает ``app.can_see('client', subject_id, …)``.
    """
    wrong = _rows(
        conn,
        "select s.id from public.content_span s"
        "  left join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        "  left join public.note n on n.tenant_id = s.tenant_id and n.id = s.source_id"
        " where s.tenant_id = %s"
        "   and s.subject_id is distinct from coalesce(i.client_id, n.client_id)",
        loaded.dataset.tenant.id,
    )
    assert wrong == [], f"спаны с чужим или пустым скоупом: {wrong[:5]}"

    empty = _one(
        conn,
        "select count(*) from public.content_span where tenant_id = %s and subject_id is null",
        loaded.dataset.tenant.id,
    )
    assert int(empty) == 0


def test_the_bounds_of_an_active_span_cut_the_raw_body_back_to_the_quote(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Прямое следствие инварианта префикса, проверенное на СЫРЫХ телах базы.

    Узел в ``tests/unit/test_chunking.py`` проверяет то же свойство на чистой
    функции. Здесь оно проверяется на данных, прошедших через загрузчик: между
    «функция считает координаты правильно» и «в базе лежат правильные
    координаты» помещается весь writer.

    **Утверждение сужено планом ``09-21`` до записей, у которых тело ЛЕЖИТ В
    ``interaction.body``.** С появлением звонков в сиде узел покраснел, и
    покраснел ПРАВИЛЬНО предъявив устройство телефонии: у звонка
    ``interaction.body`` ПУСТ ПО ПОСТРОЕНИЮ приёмника
    (``telephony/ingest._INSERT_INTERACTION_SQL`` пишет ``''`` литералом —
    «текста в момент приёма НЕТ, а строка-заглушка вроде „Звонок“ уехала бы в
    превью ленты как слова, которых никто не говорил»), а координаты спана
    отсчитываются в СКЛЕЙКЕ реплик, которая никуда не пишется
    (``transcript.PlacedReply``). То есть ``substring('' …)`` не равен цитате ни
    при какой исправной реализации: 645 расхождений из 645 спанов звонка на
    малом профиле — это не дефект writer'а, а вопрос, заданный не той таблице.

    Телефонная половина утверждения стоит ОТДЕЛЬНЫМ узлом ниже
    (:func:`test_a_call_span_is_a_slice_of_its_own_reply`), а не отброшена: без
    неё сужение было бы отказом от проверки. Форма сужения и форма второй
    половины перенесены у плана ``07-18`` дословно — там то же самое случилось с
    мессенджерными сессиями.
    """
    mismatched = _rows(
        conn,
        "select s.id, s.quote, substring(i.body from s.char_from + 1"
        "                                for s.char_to - s.char_from)"
        "  from public.content_span s"
        "  join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        " where s.tenant_id = %s and s.chunker_version = %s"
        "   and s.source_kind <> %s"
        "   and substring(i.body from s.char_from + 1 for s.char_to - s.char_from)"
        "       is distinct from s.quote",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
        CALL_SPAN_KIND,
    )
    assert mismatched == [], f"координаты не режут сырое тело в цитату: {mismatched[:3]}"


def test_a_call_span_is_a_slice_of_its_own_reply(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Телефонная половина того же утверждения: координаты режут РЕПЛИКУ в цитату.

    Тело разговора не лежит ни в одной колонке: писатель расшифровки склеивает
    реплики в ленту, раздаёт координаты в склейке и склейку выбрасывает
    (``transcript.place_replies``). Единственная запись, относительно которой
    координата спана осмысленна, — строка ``app.call_reply``, и её собственные
    ``char_from``/``char_to`` продукт хранит ровно затем, что искать реплику по
    подстроке нельзя: в разговоре «Хорошо» и «Спасибо» повторяются десятками, и
    совпадение нашло бы не ту.

    Узел непустой по построению профиля: носители телефонии объявлены числом
    (``Profile.call_clients``), а состояния с текстом стоят в объявленном цикле
    (``generator._CALL_TRANSCRIPT_STATES``). Пустая выборка означала бы, что
    расшифровок в контуре не появилось вовсе, — то есть ровно то состояние, ради
    выхода из которого план ``09-21`` и написан.
    """
    mismatched = _rows(
        conn,
        "select s.id, s.quote,"
        "       substring(r.text from s.char_from - r.char_from + 1"
        "                 for s.char_to - s.char_from)"
        "  from public.content_span s"
        "  join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        "  join app.call c on c.tenant_id = i.tenant_id and c.interaction_id = i.id"
        "  join app.call_transcript t on t.tenant_id = c.tenant_id and t.call_uuid = c.id"
        "  join app.call_reply r on r.tenant_id = t.tenant_id and r.transcript_id = t.id"
        "                       and s.char_from >= r.char_from and s.char_from < r.char_to"
        " where s.tenant_id = %s and s.chunker_version = %s and s.source_kind = %s"
        "   and substring(r.text from s.char_from - r.char_from + 1"
        "                 for s.char_to - s.char_from) is distinct from s.quote",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
        CALL_SPAN_KIND,
    )
    assert mismatched == [], f"координаты спана звонка не режут реплику в цитату: {mismatched[:3]}"

    covered = _rows(
        conn,
        "select count(*) from public.content_span s"
        "  join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        "  join app.call c on c.tenant_id = i.tenant_id and c.interaction_id = i.id"
        "  join app.call_transcript t on t.tenant_id = c.tenant_id and t.call_uuid = c.id"
        "  join app.call_reply r on r.tenant_id = t.tenant_id and r.transcript_id = t.id"
        "                       and s.char_from >= r.char_from and s.char_from < r.char_to"
        " where s.tenant_id = %s and s.chunker_version = %s and s.source_kind = %s",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
        CALL_SPAN_KIND,
    )
    assert int(covered[0][0]) > 0, (
        "ни один спан звонка не сопоставился своей реплике — узел выше был бы вакуумным, "
        "то есть зелёным и на контуре без единой расшифровки"
    )


def test_the_active_quote_is_a_prefix_slice_of_the_clean_body(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Ни один спан активной версии не начинается в отрезанной части тела.

    Обратная половина к предыдущему узлу: координаты могли бы совпадать с сырым
    телом и при этом указывать в подпись — то есть шум попал бы в корпус,
    оставаясь «правильным» по всем проверкам координат.

    **Утверждение сужено планом ``07-18`` до записей, у которых тело ОДНО.**
    Дословный прежний текст — ``git show 8aec79b:backend/tests/seed/test_active_spans.py``.
    С появлением мессенджерных сессий в сиде узел покраснел, и покраснел ПРАВИЛЬНО
    предъявив ловушку фазы 7: тело сессии СКЛЕЕНО из реплик, а ``clean_body``
    возвращает ПРЕФИКС, оборванный на первой строке-маркере. У сессии, где
    клиент простился в первой реплике, «чистое тело» кончается до второй — и
    требование ``char_to <= len(clean_body(body))`` означало бы, что вторая
    реплика не имеет права попасть в индекс. Ровно это цепочка приёма и не
    делает: она чанкует РЕПЛИКУ, где правило очистки осмысленно.
    Мессенджерная половина утверждения стоит отдельным узлом ниже, а не
    ослаблена: без неё сужение было бы отказом от проверки.
    """
    rows = _rows(
        conn,
        "select s.char_to, i.body from public.content_span s"
        "  join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        " where s.tenant_id = %s and s.chunker_version = %s"
        "   and i.channel <> all(%s)",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
        list(MESSENGER_CHANNELS),
    )
    assert rows, "спанов активной версии у писем нет — узел был бы вакуумным"
    for char_to, body in rows:
        assert int(char_to) <= len(clean_body(str(body))), (char_to, str(body)[:80])


def test_a_session_span_is_a_prefix_slice_of_its_own_reply(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Мессенджерная половина того же утверждения: очистка работает ВНУТРИ реплики.

    Граница реплики берётся не из текста, а из координаты, которую положил сам
    продукт: ``app.messenger_message.body_offset`` — смещение начала реплики в
    теле сессии (ревизия ``0026``). Искать реплику по подстроке нельзя: в
    диалоге «Спасибо» и «Хорошо» повторяются десятками, и совпадение нашло бы не
    ту.

    Узел непустой по построению профиля: носители мессенджера объявлены числом
    (``Profile.messenger_clients``), и пустая выборка означала бы, что сессий в
    контуре не появилось вовсе.
    """
    rows = _rows(
        conn,
        "select s.char_from, s.char_to, m.body_offset, m.body_text"
        "  from public.content_span s"
        "  join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        "  join app.messenger_message m"
        "    on m.tenant_id = s.tenant_id and m.interaction_id = i.id"
        " where s.tenant_id = %s and s.chunker_version = %s and i.channel = any(%s)"
        "   and s.char_from >= m.body_offset"
        "   and s.char_from < m.body_offset + length(m.body_text)",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
        list(MESSENGER_CHANNELS),
    )
    assert rows, "спанов мессенджерных сессий нет — сессий в контуре не появилось"
    for char_from, char_to, body_offset, body_text in rows:
        limit = int(body_offset) + len(clean_body(str(body_text)))
        assert int(char_to) <= limit, (char_from, char_to, body_offset, str(body_text)[:80])


def test_the_seed_carries_a_session_whose_glued_body_would_lose_a_reply_to_cleaning(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """В сиде есть сессия, на которой ловушка ``clean_body`` РАЗЛИЧИМА.

    Без такой сессии два узла выше зелены оба и при реализации, чанкующей
    склеенное тело: разница между «чанкуем реплику» и «чанкуем тело сессии»
    видна только там, где очистка тела что-то отрезает. Поэтому сессия с
    прощанием в ПЕРВОЙ реплике и фактом во второй — объявленная часть набора
    (``generator._MESSENGER_TRAP_OPENER``), а не случайность текстов.

    Узел утверждает саму ловушку: у такой сессии чистое тело КОРОЧЕ сырого, и
    при этом есть фрагмент, начинающийся за границей чистого, — то есть
    реализация, применившая очистку к телу сессии, потеряла бы его молча.
    """
    rows = _rows(
        conn,
        "select i.id, i.body, max(s.char_to) from public.content_span s"
        "  join public.interaction i on i.tenant_id = s.tenant_id and i.id = s.source_id"
        " where s.tenant_id = %s and s.chunker_version = %s and i.channel = any(%s)"
        " group by i.id, i.body",
        loaded.dataset.tenant.id,
        ACTIVE_CHUNKER_VERSION,
        list(MESSENGER_CHANNELS),
    )
    assert rows, "мессенджерных сессий в контуре нет"
    trapped = [
        (session_id, body)
        for session_id, body, reach in rows
        if len(clean_body(str(body))) < len(str(body).rstrip())
        and int(reach) > len(clean_body(str(body)))
    ]
    assert trapped, (
        "ни одна сессия сида не теряет реплику при очистке склеенного тела — "
        "значит различие «чанкуем реплику» против «чанкуем тело сессии» набором "
        "не предъявляется, и оба узла выше зелены у неверной реализации"
    )


def test_every_anchor_of_the_manifest_is_covered_by_an_active_span(
    conn: psycopg.Connection[TupleRow], loaded: Loaded
) -> None:
    """Для каждого якоря есть спан активной версии с ``anchor.quote in span.text``.

    Владелец этого утверждения ровно один — этот модуль: якоря матчатся на
    профиле сида, а не на чистой функции (D-04, Pitfall 13). Если очистка или
    augmentation однажды разорвут подстроку, узел покажет это на настоящем
    наборе, а не на придуманном письме.
    """
    anchors = [anchor for anchor in loaded.manifest["anchors"] if not anchor["unanswerable"]]
    assert anchors, "в манифесте нет ни одного отвечаемого якоря"

    uncovered: list[tuple[str, str]] = []
    for anchor in anchors:
        for source in anchor["expected_sources"]:
            texts = [
                str(row[0])
                for row in _rows(
                    conn,
                    "select text from public.content_span"
                    " where tenant_id = %s and source_id = %s and chunker_version = %s",
                    loaded.dataset.tenant.id,
                    uuid.UUID(source["source_id"]),
                    ACTIVE_CHUNKER_VERSION,
                )
            ]
            if not any(source["quote"] in text for text in texts):
                uncovered.append((anchor["id"], source["quote"][:60]))
    assert uncovered == [], f"якоря без покрытия активной версией: {uncovered[:5]}"


# ---------------------------------------------------------------------------
# Детерминизм и аннотация решения
# ---------------------------------------------------------------------------


def test_two_loads_give_the_same_set_of_active_span_ids(migrated_db: str, tmp_path: Path) -> None:
    """Ключ активной версии детерминирован по ``(source_id, ord, chunker_version)``.

    Недетерминированный ключ означал бы, что после переиндексации все выданные
    ссылки указывают в пустоту, — то есть ASK-04 нарушен самим фактом повторной
    загрузки.
    """
    dataset = small_test_dataset()
    sets: list[frozenset[uuid.UUID]] = []
    try:
        for run in (1, 2):
            assert (
                main(
                    [
                        "--database-url",
                        migrated_db,
                        "seed",
                        "--profile",
                        "small",
                        "--master-seed",
                        str(TEST_MASTER_SEED),
                        "--out-manifest",
                        str(tmp_path / f"m{run}.json"),
                    ]
                )
                == 0
            )
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                sets.append(
                    frozenset(
                        row[0]
                        for row in _rows(
                            conn,
                            "select id from public.content_span"
                            " where tenant_id = %s and chunker_version = %s",
                            dataset.tenant.id,
                            ACTIVE_CHUNKER_VERSION,
                        )
                    )
                )
        assert sets[0] == sets[1]
        assert sets[0], "активной версии не оказалось ни в одном прогоне"
    finally:
        _wipe_seed_tenant(migrated_db, dataset.tenant.id)


def test_the_context_annotation_names_the_writer_that_actually_writes() -> None:
    """Аннотация D-11 сверяется с фактом, а не с намерением.

    ``02-CONTEXT.md`` называет писателя спанов активной версии поимённо. Фаза 3
    добавит второго писателя (приёмник почты) и прочитает именно это решение, а
    не отчёт плана — поэтому расхождение закрывается правкой аннотации, а не
    критерия.
    """
    text = CONTEXT_DOC.read_text("utf-8")
    assert text.count("ПРАВЛЕН ТОПОЛОГИЕЙ") == 1, text.count("ПРАВЛЕН ТОПОЛОГИЕЙ")
    assert "seed/loader.py" in text

    writer = (
        Path(__file__).resolve().parents[2] / "src" / "corecrm" / "seed" / "loader.py"
    ).read_text("utf-8")
    assert "corecrm.app.chunking" in writer, (
        "аннотация называет загрузчик писателем, а он не зовёт чанкер"
    )
