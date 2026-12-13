"""``D-25``: retrieval меряется БЕЗ генерации — быстро и детерминированно.

Эвал в этой фазе в два уровня, и это разделение несущее. Здесь — первый:
нашёлся ли ожидаемый фрагмент и не вытеснил ли его дистрактор. Метрика считается
без единого обращения к модели, поэтому она быстрая, воспроизводимая и краснеет
по причине, которую видно. Второй уровень — полный ASK-эвал с генерацией и
grounding — живёт отдельной полосой (``-m eval``) и приезжает планом ``02-18``.

**Эталон матчится по ``quote`` ПОДСТРОКОЙ в ``span.text``** (``D-04``, Pitfall
13). ``span_id`` манифеста при этом остаётся справочным: сид фазы 1 не запускал
настоящего чанкера, его ``ord`` — порядок абзацев генератора. Матч по
идентификатору сделал бы retrieval-метрику функцией ЧАНКЕРА: она краснела бы при
каждой смене ``chunker_version``, а golden-дайджест манифеста пришлось бы
пересчитывать вслед за ней.

**Ноль обращений к модели проверяется СЧЁТЧИКОМ, а не намерением.** Счётчик
живёт в процессе воркера (``corecrm_worker.stores.RetrievalCounters``) и растёт
на каждом вызове шва генерации; что он не сломан, доказывает узел воркера
``test_the_generation_seam_is_counted``. Без этой пары «модель не звалась» было
бы утверждением без наблюдения — тем самым, которым однажды окажется закрыт
несделанный эвал.

Узел ``slow`` и в быструю полосу не входит: бюджет обратной связи 19 с, а здесь
поднимается ONNX-рантайм и грузится корпус.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.seed import anchors as anchors_module
from corecrm.seed import loader
from corecrm.seed.generator import Dataset, generated_block
from tests.conftest import WORKER_URL_ENV, resolve_service, service_absent_reason
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import small_test_dataset

pytestmark = [pytest.mark.slow, pytest.mark.db]

RETRIEVE_PATH = "/internal/store/retrieve"
COUNTERS_PATH = "/internal/counters"
HEALTH_PATH = "/internal/health"

#: Сколько фрагментов спрашивать. Пять — то же число, что стоит умолчанием
#: ``rerank_top`` у движка: метрика обязана мериться на том окне, которое
#: реально доедет до промпта в плане ``02-14``.
TOP_K = 5


@dataclass(frozen=True, slots=True)
class Seeded:
    dsn: str
    dataset: Dataset
    manifest: dict[str, Any]


@pytest.fixture(scope="module")
def seeded(migrated_db: str) -> Iterator[Seeded]:
    """Одна настоящая загрузка сида на модуль — как в ``tests/seed/test_active_spans.py``.

    Манифест собирается теми же двумя вызовами, что делает ``cli._cmd_seed``:
    эталон обязан приехать из того же прогона, что и данные, иначе «вопрос →
    ожидаемый фрагмент» разъедется с тем, что лежит в базе.
    """
    dataset = small_test_dataset()
    manifest = anchors_module.build_manifest(
        generated=generated_block(dataset), anchors=dataset.anchors
    )
    loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
    try:
        yield Seeded(dsn=migrated_db, dataset=dataset, manifest=manifest)
    finally:
        _wipe_seed_tenant(migrated_db, dataset.tenant.id)


@pytest.fixture
def worker_url() -> str:
    mode, url = resolve_service(WORKER_URL_ENV)
    if mode == "absent" or url is None:
        pytest.skip(service_absent_reason(WORKER_URL_ENV))
    return url.rstrip("/")


@pytest.fixture
def worker(worker_url: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=worker_url, timeout=600.0) as client:
        health = client.get(HEALTH_PATH)
        assert health.status_code in (200, 503), health.status_code
        yield client


@pytest.fixture
def owner(seeded: Seeded) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(seeded.dsn, autocommit=True) as conn:
        yield conn


def _answerable(seeded: Seeded) -> list[dict[str, Any]]:
    """Отвечаемые якоря манифеста. Пустой список — отказ, а не пустая метрика."""
    rows = [item for item in seeded.manifest["anchors"] if not item["unanswerable"]]
    assert rows, "в манифесте нет отвечаемых якорей — мерить было бы нечего"
    return rows


def _client_of(conn: psycopg.Connection[TupleRow], source_id: str) -> uuid.UUID:
    """Карточка, на которой лежит источник якоря."""
    row = conn.execute(
        "select subject_id from public.content_span"
        " where source_id = %s and chunker_version = %s limit 1",
        (uuid.UUID(source_id), ACTIVE_CHUNKER_VERSION),
    ).fetchone()
    assert row is not None, f"источник якоря {source_id} не нарезан активной версией"
    return uuid.UUID(str(row[0]))


def _retrieve(
    worker: httpx.Client, seeded: Seeded, client_id: uuid.UUID, question: str
) -> list[str]:
    response = worker.post(
        RETRIEVE_PATH,
        json={
            "tenant_id": str(seeded.dataset.tenant.id),
            "client_id": str(client_id),
            "question": question,
            "top_k": TOP_K,
        },
    )
    assert response.status_code == 200, (response.status_code, response.text[:400])
    return [hit["ref_id"] for hit in response.json()["hits"]]


def _texts_of(conn: psycopg.Connection[TupleRow], refs: list[str]) -> dict[str, str]:
    """Тексты фрагментов ПО ИДЕНТИФИКАТОРАМ — запросом отсюда, а не из воркера.

    Поверхность воркера отдаёт числа и идентификаторы; текст переписки через неё
    не ходит. Резолв делает тот, у кого есть база.
    """
    if not refs:
        return {}
    rows = conn.execute(
        "select id, text from public.content_span where id = any(%s)",
        ([uuid.UUID(ref) for ref in refs],),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def _rank_of_quote(ordered: list[str], texts: dict[str, str], quote: str) -> int | None:
    """Ранг (с единицы) первого фрагмента, чей текст СОДЕРЖИТ цитату. ``None`` — нет."""
    for position, ref in enumerate(ordered, start=1):
        if quote in texts.get(ref, ""):
            return position
    return None


def _counters(worker: httpx.Client) -> dict[str, int]:
    payload: dict[str, int] = worker.get(COUNTERS_PATH).json()
    return payload


# ---------------------------------------------------------------------------
# Метрика
# ---------------------------------------------------------------------------


def test_every_answerable_anchor_is_found(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> None:
    """По каждому отвечаемому якорю ожидаемый фрагмент попадает в top-k.

    Это и есть Core Value, снятое числом: «любой вопрос о клиенте получает
    точный ответ по всей его истории — со ссылками на источники». Пока здесь
    меряется только половина «нашёлся ли источник»; вторая половина (ответ
    собран ИЗ него) приезжает планом 02-18.
    """
    missed: list[tuple[str, str]] = []
    for anchor in _answerable(seeded):
        for source in anchor["expected_sources"]:
            client_id = _client_of(owner, source["source_id"])
            refs = _retrieve(worker, seeded, client_id, anchor["question_ru"])
            rank = _rank_of_quote(refs, _texts_of(owner, refs), source["quote"])
            if rank is None:
                missed.append((anchor["id"], source["quote"][:60]))

    assert missed == [], f"ожидаемый фрагмент не найден: {missed}"


def _ranks_against_distractors(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> list[tuple[str, str, int | None, int | None]]:
    """``(id якоря, kind, ранг ожидаемого, лучший ранг дистрактора)`` по всем якорям.

    Один проход на два узла ниже: они смотрят на РАЗНЫЕ свойства одной и той же
    выдачи, и два независимых прогона стоили бы вдвое дороже, а сравнивать
    пришлось бы числа из разных retrieval.
    """
    rows: list[tuple[str, str, int | None, int | None]] = []
    for anchor in _answerable(seeded):
        if not anchor["distractors"]:
            continue
        for source in anchor["expected_sources"]:
            client_id = _client_of(owner, source["source_id"])
            refs = _retrieve(worker, seeded, client_id, anchor["question_ru"])
            texts = _texts_of(owner, refs)
            expected = _rank_of_quote(refs, texts, source["quote"])
            intruders = [
                rank
                for rank in (
                    _rank_of_quote(refs, texts, distractor["quote"])
                    for distractor in anchor["distractors"]
                )
                if rank is not None
            ]
            rows.append((anchor["id"], anchor["kind"], expected, min(intruders, default=None)))
    assert rows, "в манифесте нет якорей с дистракторами — узлы ниже были бы вакуумны"
    return rows


def test_a_distractor_does_not_displace_the_expected_fragment(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> None:
    """Дистрактор не ВЫТЕСНЯЕТ ожидаемый фрагмент из top-k.

    Дистракторы генератора — не случайный шум: у каждого есть поле ``why``, и
    каждый похож на правильный ответ ровно тем, чем ошибается человек (прежняя
    цена, тот же срок у другого договора). Метрика «нашёлся» без этой половины
    зелена и тогда, когда правильный фрагмент вытеснен из окна четырьмя
    правдоподобными неправильными — то есть в промпт он не попадёт вовсе.

    **«Вытеснил» здесь означает «выбил из top-k», а не «встал выше».** Порядок
    внутри окна — предмет соседнего узла, и там он оказался ХУЖЕ ожидаемого;
    разделены они потому, что это два разных отказа: из первого следует, что
    ответить нечем, из второго — что модель прочитает свежий факт вторым.

    Не вакуумно: проверяется, что дистракторы вообще доезжают до top-k. Узел, у
    которого их там нет, ничего не проверяет.
    """
    rows = _ranks_against_distractors(worker, owner, seeded)

    assert any(intruder is not None for _id, _kind, _expected, intruder in rows), (
        "ни один дистрактор не попал в top-k — вытеснять было бы некому"
    )
    displaced = [(anchor_id, kind) for anchor_id, kind, expected, _ in rows if expected is None]
    assert displaced == [], f"ожидаемый фрагмент вытеснен из top-k: {displaced}"


def test_a_stale_fact_outranks_the_current_one_and_that_is_measured(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> None:
    """**Измеренный дефект ранжирования, а не ожидание.** Прежняя цена стоит ПЕРВОЙ.

    На вопрос «какая СЕЙЧАС ставка специалиста в час?» первым приезжает
    фрагмент с прежней ставкой, а актуальный — вторым. Причина видна в самих
    текстах: дистрактор — «Ставка специалиста составляет 2000 рублей в час», а
    правильный ответ — «С этого месяца ставка специалиста составляет 2600 рублей
    в час». Дистрактор короче и совпадает с вопросом ПОЛНОСТЬЮ, а BM25
    нормирует по длине документа, поэтому он и выигрывает.

    **Свежести в ранжировании нет вовсе, и это надо назвать.** Дата словами
    едет в augmentation (``D-03``), но как обычный термин: «сейчас» с ней не
    сопоставляется. У движка есть шов ``retrieve_and_pack(fresh=...)``, но его
    буст выбирает чанки по ``kind in ("event", "post")`` — вокабуляр чужого
    корпуса, которого у нас нет, то есть шов инертен по построению.

    **Владельцы названы, и оба ответили. Узел остаётся утверждать РАНГ.**

    ``02-14`` (порядок внутри окна, упаковка, промпт) от узла отказался с
    причиной: узел про РАНГ, а тот план ранжирование не менял. Свою половину он
    закрыл числом — на всех шести якорях ``price_change`` большого профиля
    модель ответила по ТЕКУЩЕЙ ставке, а дистрактор, будучи в окне в шести
    случаях из восемнадцати, процитирован НОЛЬ раз.

    ``02-18`` (измерение с генерацией) — тоже. Тот план не трогает ни
    ретривер, ни упаковку, ни промпт: он измеряет. Значит утверждение узла
    остаётся истинным по построению, и переписать его было бы подгонкой.
    Вторая половина владения закрыта там же и тем же способом: полоса ``eval``
    считает по каждому ответу, процитирован ли ожидаемый фрагмент и верен ли
    ответ по ``answer_normalized``, и печатает это распределением.

    **Два факта не спорят, а описывают РАЗНЫЕ СЛОИ, и владельцу это нужно
    видеть вместе:** retrieval ставит устаревший факт выше актуального, а
    генерация всё равно отвечает по актуальному. Запас прочности здесь даёт
    ПРОМПТ, а не ранжирование, — и он исчезнет молча, если однажды окно
    сузится до одного фрагмента или порядок начнёт влиять сильнее.

    Узел утверждает ТЕКУЩЕЕ состояние и краснеет, когда оно изменится: красный
    здесь означает «дефект закрыт, перепишите узел под новое поведение», и это
    правильный способ передать факт следующему плану. Молчание читалось бы как
    «свежесть учитывается».

    Ответить при этом всё ещё можно: правильный фрагмент в окне есть всегда
    (соседний узел), то есть grounding не сломан — сломан порядок.
    """
    rows = _ranks_against_distractors(worker, owner, seeded)

    outranked = [
        (anchor_id, kind, expected, intruder)
        for anchor_id, kind, expected, intruder in rows
        if expected is not None and intruder is not None and intruder < expected
    ]

    assert outranked, (
        "ни один дистрактор больше не стоит выше ожидаемого фрагмента. Это ХОРОШАЯ "
        "новость: порядок внутри окна исправлен. Перепишите узел под новое "
        "поведение и снимите ограничение из SUMMARY плана 02-13"
    )
    assert {kind for _id, kind, _e, _i in outranked} == {"price_change"}, (
        "дефект порядка расползся за пределы якорей «смена цены»: "
        f"{sorted({kind for _id, kind, _e, _i in outranked})}"
    )


def test_the_metric_is_computed_without_calling_the_model(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> None:
    """``D-25``. Ноль обращений к модели за весь прогон метрики.

    Счётчик накопительный на процесс, поэтому сравнивается ПРИРОСТ. Что он
    вообще способен вырасти, доказывает узел воркера
    ``tests/test_stores.py::test_the_generation_seam_is_counted`` — иначе «ноль»
    было бы выполнено сломанным счётчиком.

    Рядом проверяется, что retrieval ВООБЩЕ случился: ноль обращений к модели
    при нуле извлечений — это не метрика без генерации, это отсутствие метрики.
    """
    before = _counters(worker)

    anchor = _answerable(seeded)[0]
    source = anchor["expected_sources"][0]
    client_id = _client_of(owner, source["source_id"])
    refs = _retrieve(worker, seeded, client_id, anchor["question_ru"])

    after = _counters(worker)

    assert refs, "top-k пуст — измерять было бы нечего"
    assert after["generation_calls"] - before["generation_calls"] == 0, (
        f"модель звалась {after['generation_calls'] - before['generation_calls']} раз"
    )
    assert after["retrievals"] > before["retrievals"], "извлечения не случилось"


def test_an_unanswerable_anchor_is_refused_on_the_product_path(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> None:
    """``ASK-05``: контрольный неотвечаемый вопрос получает ПУСТОЙ top-k.

    **Узел переписан планом 02-14, и это его назначение, а не регрессия.** Он
    заводился планом 02-13 под именем
    ``test_an_unanswerable_anchor_is_not_yet_refused_and_that_is_recorded`` и
    утверждал ТОГДАШНЕЕ состояние: отказа у гибрида нет вовсе, потому что RRF
    даёт каждому чанку положительный счёт. В докстроке было записано, что
    красный здесь означает «ограничение снято, перепишите узел», и владелец был
    назван поимённо — план 02-14. Ограничение снято; узел утверждает новую
    правду.

    **Чем именно оно снято — важно, потому что это НЕ то, что планировалось.**
    ``dense_abstain_floor``, переданный движку, отказа не восстанавливает:
    ``HybridRetriever`` считает вето конъюнкцией «ни одна компонента не набрала
    порога», а у неотвечаемого вопроса о клиенте BM25 набирает всегда (замер:
    top-1 4.82–5.28 у всех 36 контрольных, нулевых — ноль). Работает вето по
    dense-магнитуде в ``corecrm_worker.stores.retrieve_fragments``, порог —
    ``numbers.DENSE_ABSTAIN_FLOOR = 0.61``, подобранный по кривой на измеренном
    разрыве ``[0.5329, 0.6963]`` (``02-SPIKE-S-Q4.md``).
    """
    unanswerable = [item for item in seeded.manifest["anchors"] if item["unanswerable"]]
    assert unanswerable, "в манифесте нет контрольных неотвечаемых — ASK-05 нечем мерить"

    row = owner.execute(
        "select id from public.client where tenant_id = %s order by id limit 1",
        (seeded.dataset.tenant.id,),
    ).fetchone()
    assert row is not None
    client_id = uuid.UUID(str(row[0]))

    answered = [
        anchor["id"]
        for anchor in unanswerable
        if _retrieve(worker, seeded, client_id, anchor["question_ru"])
    ]

    assert answered == [], (
        "неотвечаемый вопрос получил непустой top-k — то есть система снова "
        f"отвечает там, где ответа нет: {answered}"
    )


def test_the_refusal_gate_actually_catches(
    worker: httpx.Client, owner: psycopg.Connection[TupleRow], seeded: Seeded
) -> None:
    """Канарейка к отказу: ОТВЕЧАЕМЫЙ вопрос порог не роняет.

    Без неё «система умеет отказывать» было бы неотличимо от «система не
    отвечает никогда» — а это ровно тот способ получить идеальную метрику
    ``ASK-05`` у системы, которая бесполезна. Проверяется на тех же якорях того
    же клиента и тем же путём.
    """
    answerable = [
        item
        for item in seeded.manifest["anchors"]
        if not item["unanswerable"] and item["expected_sources"]
    ]
    assert answerable, "в манифесте нет отвечаемых якорей — канарейка была бы вакуумной"

    refused: list[str] = []
    for anchor in answerable:
        client_id = _client_of(owner, anchor["expected_sources"][0]["source_id"])
        if not _retrieve(worker, seeded, client_id, anchor["question_ru"]):
            refused.append(anchor["id"])

    assert refused == [], (
        "порог отказа съел отвечаемые вопросы — доля ложных отказов измеряется "
        f"(D-20), но не на своём же эталоне: {refused}"
    )
