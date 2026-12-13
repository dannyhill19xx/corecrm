"""Право сказать «не знаю»: чем оно держится и чем НЕ держится (``ASK-05``).

**Узел живёт здесь, а не в ``backend/tests/unit/test_markers.py``, и место
выбрано предметом.** Канарейке нужен ЖИВОЙ гибридный retrieval, то есть движок, а
движок ставится только в окружение воркера (``D-16``). В сьюте парсера маркеров
её положить негде: там чистые функции без единого обращения к store, и
``pytest tests/unit/test_markers.py`` такой узел не подобрал бы вовсе.

Модель не поднимается: ``embed_fns`` инжектируются подделкой, у которой ВЕКТОРА
устроены так, чтобы сценарий был воспроизводим. Это тот же шов, которым
пользуется продукт (``make_embed_fns`` кэша).

**Абсолютные уровни косинуса взяты не отсюда.** Их мерил прогон на настоящем
эмбеддере и настоящем корпусе (``02-SPIKE-S-Q4.md``); здесь проверяется
МЕХАНИЗМ, и подделка вектора для этого честнее — она делает сценарий
воспроизводимым, а не правдоподобным.
"""

from __future__ import annotations

import math

from corecrm_worker.corpus import CorpusDocument
from corecrm_worker.numbers import DENSE_ABSTAIN_FLOOR
from corecrm_worker.stores import build_client_store, dense_top_score, retrieve_fragments

#: Корпус: три фрагмента про сроки, оплату и ответственного.
CORPUS = [
    CorpusDocument(
        ref_id="span-1",
        kind="email",
        title="Сроки",
        text="Сроки · 12 марта 2025 года · Приёмку по договору закрываем до 30 апреля.",
        quote="Приёмку по договору закрываем до 30 апреля.",
    ),
    CorpusDocument(
        ref_id="span-2",
        kind="email",
        title="Оплата",
        text="Оплата · 3 апреля 2025 года · Счёт на предоплату выставим в понедельник.",
        quote="Счёт на предоплату выставим в понедельник.",
    ),
    CorpusDocument(
        ref_id="span-3",
        kind="note",
        title="",
        text="Заметка · 5 мая 2025 года · Ответственный по проекту теперь Ольга Наумова.",
        quote="Ответственный по проекту теперь Ольга Наумова.",
    ),
]

#: Вопрос, на который ответ в корпусе ЕСТЬ и лексически, и семантически.
ANSWERABLE = "Когда закрываем приёмку по договору?"

#: Вопрос, на который ответа нет, но лексическое совпадение ЕСТЬ.
#:
#: Форма выбрана по замеру, а не для удобства: на корпусе сида у всех 36
#: контрольных неотвечаемых вопросов BM25 top-1 равен 4.82–5.28, нулевых нет ни
#: одного. Неотвечаемый вопрос про клиента почти всегда делит с историей
#: два-три слова — «договор», «оплата», «сроки», — и сценарий, в котором он их
#: не делит, проверял бы то, чего в продукте не бывает.
UNANSWERABLE_WITH_LEXICAL_OVERLAP = "Какой у нас договор на приёмку в Австралии?"


def _unit(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in values)) or 1.0
    return [value / norm for value in values]


def _embed_fns(similarity: float) -> tuple[object, object]:
    """Пара функций, задающая косинус запроса к КАЖДОМУ документу.

    Один и тот же угол ко всем документам — намеренно: узел проверяет ВЕТО по
    магнитуде, и разброс между документами тут только мешал бы читать сценарий.
    """
    document = _unit([1.0, 0.0])
    query = _unit([similarity, math.sqrt(max(0.0, 1.0 - similarity * similarity))])
    return (lambda _text: list(document)), (lambda _text: list(query))


def test_without_a_floor_the_hybrid_cannot_abstain_at_all() -> None:
    """Гибрид БЕЗ порога не отдаёт пустоту ни на одном неотвечаемом вопросе.

    Измеренный факт, не ожидание: RRF считает по РАНГУ, поэтому худший чанк
    корпуса всё равно получает ``w / (k0 + n) > 0``, и фильтр по знаку счёта — тот
    самый, на котором стоит отказ у BM25-only, — под гибридом не срабатывает
    никогда (движок измерил: abstain precision 0.667 → 0.000).
    """
    store = build_client_store(CORPUS, embed_fns=_embed_fns(0.10))

    hits = retrieve_fragments(store, UNANSWERABLE_WITH_LEXICAL_OVERLAP, top_k=3)

    assert hits, "фильтр по знаку внезапно сработал — перечитать min_scores движка"
    assert all(hit["score"] > 0 for hit in hits), hits


def test_the_engine_floor_alone_does_not_restore_the_refusal() -> None:
    """**Порог, переданный движку, отказа НЕ восстанавливает — это замер.**

    Узел заменяет прежнее утверждение (`02-13`:
    «``dense_abstain_floor`` — рычаг, который возвращает отказ»), и заменяет по
    измеренной причине, а не по вкусу. Прежний узел был зелёным на сценарии,
    которого в продукте не бывает: он спрашивал store бессмысленным набором букв
    без единого лексического совпадения.

    Механизм: ``service/rag.py`` ставит ``min_scores = [1e-9, floor]``, а
    ``HybridRetriever`` считает вето КОНЪЮНКЦИЕЙ — «ни одна компонента не
    набрала своего порога». Значит достаточно ОДНОГО общего слова с историей,
    чтобы BM25 набрал больше ``1e-9``, и порог dense перестал что-либо решать.
    На корпусе сида таких вопросов 36 из 36.
    """
    store = build_client_store(
        CORPUS, embed_fns=_embed_fns(0.10), dense_abstain_floor=DENSE_ABSTAIN_FLOOR
    )

    hits = retrieve_fragments(store, UNANSWERABLE_WITH_LEXICAL_OVERLAP, top_k=3)

    assert hits, (
        "вето движка внезапно сработало при непустом BM25 — перечитать "
        "HybridRetriever.scores: конъюнкция могла стать дизъюнкцией"
    )


def test_the_engine_floor_still_works_where_it_was_designed_to() -> None:
    """Обратная сторона: там, где лексического совпадения НЕТ, вето движка живо.

    Половина, без которой предыдущий узел читался бы как «шов сломан». Он не
    сломан — он рассчитан на другое условие, и это условие названо: ноль
    совпадений у BM25.
    """
    store = build_client_store(
        CORPUS, embed_fns=_embed_fns(0.10), dense_abstain_floor=DENSE_ABSTAIN_FLOOR
    )

    assert retrieve_fragments(store, "zzzz qqqq wwww", top_k=3) == []


def test_floor_is_what_makes_abstain_possible() -> None:
    """``ASK-05``: с подобранным порогом система отказывает, без него — нет.

    Узел, который называет карта валидации (строка ``ASK-05``). Проверяются обе
    половины утверждения на ОДНОМ И ТОМ ЖЕ вопросе — иначе «система умеет
    отказывать» было бы неотличимо от «мы проверяли на разных входах».

    Порог берётся из реестра, а не пишется здесь литералом: узел обязан
    краснеть, если число уедет за границы измеренного разрыва, а не проверять
    свою собственную копию.
    """
    store = build_client_store(CORPUS, embed_fns=_embed_fns(0.10))

    assert retrieve_fragments(store, UNANSWERABLE_WITH_LEXICAL_OVERLAP, top_k=3) != []
    assert (
        retrieve_fragments(
            store,
            UNANSWERABLE_WITH_LEXICAL_OVERLAP,
            top_k=3,
            dense_floor=DENSE_ABSTAIN_FLOOR,
        )
        == []
    )


def test_the_floor_does_not_refuse_a_question_that_has_an_answer() -> None:
    """Вторая половина кривой: порог не роняет отвечаемый вопрос.

    Без неё «отказывает на всё» было бы неотличимо от «отказывает правильно» —
    и это ровно тот способ получить идеальную метрику ASK-05 у системы, которая
    не отвечает никогда.
    """
    store = build_client_store(CORPUS, embed_fns=_embed_fns(0.80))

    hits = retrieve_fragments(store, ANSWERABLE, top_k=3, dense_floor=DENSE_ABSTAIN_FLOOR)

    assert hits, "порог съел отвечаемый вопрос"
    assert {hit["ref_id"] for hit in hits} <= {"span-1", "span-2", "span-3"}


def test_the_veto_reads_the_same_retriever_the_engine_compares() -> None:
    """Магнитуда берётся у ТОГО ЖЕ объекта, который сравнивает с порогом движок.

    Второй расчёт косинуса рядом означал бы, что вето меряет не то, чем
    ранжирует продукт: любая правка нормировки в движке разошлась бы с нашей
    копией молча, и порог, подобранный на одних числах, применялся бы к другим.
    """
    store = build_client_store(CORPUS, embed_fns=_embed_fns(0.80))

    top = dense_top_score(store)

    assert top is not None
    assert top(ANSWERABLE) == max(store.retriever.parts[1][0].scores(ANSWERABLE))


def test_a_bm25_only_store_has_no_dense_magnitude_to_veto_on() -> None:
    """У store без ``embed_fns`` вето не за что взяться — и это не отказ.

    BM25-only отказывает сам, по знаку счёта. Вето, применённое к нему «на
    всякий случай», отвергало бы вопросы по числу, которого у него нет.
    """
    store = build_client_store(CORPUS)

    assert dense_top_score(store) is None
    assert retrieve_fragments(store, ANSWERABLE, top_k=3, dense_floor=DENSE_ABSTAIN_FLOOR)
    assert retrieve_fragments(store, "zzzz qqqq wwww", top_k=3) == []
