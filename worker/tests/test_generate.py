"""Сборка промпта: нумерация блоков, бюджет в токенах, потолок ответа.

Модель не поднимается ни в одном узле: генерация идёт через объявленный шов
``injected=``, а бюджет считается подставленным счётчиком. Это не упрощение —
это тот же шов, которым пользуется продукт, и узел, поднимающий модель ради
проверки нумерации, мерил бы не то.
"""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing

import pytest

from corecrm_worker.corpus import CorpusDocument
from corecrm_worker.generate import (
    BLOCK_SEPARATOR,
    answer_stream,
    closeable_stream,
    context_budget,
    fit_history,
    number_blocks,
    pack_for_question,
    prefill_tokens,
    retrieve_for_answer,
    system_with_history,
)
from corecrm_worker.numbers import (
    CONTEXT_BUDGET_TOKENS,
    DENSE_ABSTAIN_FLOOR,
    HISTORY_BUDGET_SHARE,
    HISTORY_WINDOW_TURNS,
    MAX_ANSWER_TOKENS,
)
from corecrm_worker.stores import RETRIEVAL_COUNTERS, build_client_store, retrieve_fragments
from tests.test_stores import CORPUS, FAKE_EMBED_FNS


#: Счётчик токенов для узлов: слово = токен. Форма ровно та, что у
#: ``make_token_counter`` (``fn(text) -> int``), поэтому подмена законна; а вот
#: ЧИСЛА этого счётчика к русскому не имеют отношения, и ни один узел здесь не
#: утверждает ничего про реальный размер prefill. Это делает узел контура
#: ``backend/tests/integration/test_ttft_budget.py`` — на настоящем словаре.
def _words(text: str) -> int:
    return len(text.split())


def _links(*ref_ids: str) -> list[dict[str, str]]:
    return [{"ref_id": ref_id, "kind": "email", "title": "Сроки"} for ref_id in ref_ids]


def test_blocks_are_numbered_from_one_and_mapped_to_fragments() -> None:
    """Номер маркера — ПОЗИЦИЯ блока, карта ведёт на ``ref_id`` того же места."""
    context = BLOCK_SEPARATOR.join(["первый фрагмент", "второй фрагмент", "третий"])

    numbered = number_blocks(context, _links("s-1", "s-2", "s-3"))

    assert numbered.text.startswith("[1] первый фрагмент")
    assert "[2] второй фрагмент" in numbered.text
    assert "[3] третий" in numbered.text
    assert numbered.by_marker == {1: "s-1", 2: "s-2", 3: "s-3"}
    assert numbered.blocks == 3


def test_the_marker_map_does_not_depend_on_the_answer() -> None:
    """Карта строится по контексту, а не по тексту ответа.

    Модель может выдумать номер, не поставить ни одного или процитировать один
    и тот же дважды. Карта, построенная по ответу, в каждом из этих случаев
    молча меняла бы адресацию — то есть маркер вёл бы туда, куда «получилось».
    """
    context = BLOCK_SEPARATOR.join(["a", "b"])

    first = number_blocks(context, _links("s-1", "s-2"))
    second = number_blocks(context, _links("s-1", "s-2"))

    assert first.by_marker == second.by_marker == {1: "s-1", 2: "s-2"}


def test_an_empty_context_gives_no_blocks_and_no_markers() -> None:
    """Пустой контекст — это ноль блоков, а не один пустой.

    ``"".split("\\n\\n")`` даёт ``[""]``, то есть без явной ветки отказ ASK-05
    («не знаю») породил бы фрагмент-пустышку с маркером ``[1]``, ведущим в
    никуда.
    """
    numbered = number_blocks("", [])

    assert numbered.text == ""
    assert numbered.by_marker == {}
    assert numbered.blocks == 0


def test_an_extra_block_is_a_loud_refusal_not_a_shifted_map() -> None:
    """Канарейка контракта: блоков больше, чем ссылок — отказ.

    Проверяется ОБЕ стороны расхождения. Молчаливый сдвиг здесь означал бы
    ответ, который ссылается на чужой фрагмент, и заметил бы это только тот, кто
    открыл источник и не узнал его.
    """
    context = BLOCK_SEPARATOR.join(["a", "b", "c"])

    with pytest.raises(ValueError, match="блоков контекста 3, а ссылок 2"):
        number_blocks(context, _links("s-1", "s-2"))

    with pytest.raises(ValueError, match="блоков контекста 2, а ссылок 3"):
        number_blocks(BLOCK_SEPARATOR.join(["a", "b"]), _links("s-1", "s-2", "s-3"))


def test_a_fragment_without_a_ref_id_is_a_loud_refusal() -> None:
    """Маркер без адресата — ссылка, которая никуда не ведёт.

    В ответе она неотличима от рабочей: человек кликает и попадает в никуда, а
    grounding засчитывает предложение подтверждённым.
    """
    context = BLOCK_SEPARATOR.join(["a", "b"])
    links = [{"ref_id": "s-1", "kind": "email"}, {"ref_id": "", "kind": "email"}]

    with pytest.raises(ValueError, match="нет ref_id"):
        number_blocks(context, links)


def test_packing_goes_through_the_engine_and_respects_the_budget() -> None:
    """Упаковка зовёт движок с бюджетом из реестра и нумерует результат."""
    store = build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS)

    numbered = pack_for_question(store, "Когда закрываем приёмку?", token_count_fn=_words)

    assert numbered.blocks >= 1
    assert numbered.text.startswith("[1] ")
    assert all(ref_id for ref_id in numbered.by_marker.values())
    assert _words(numbered.text) <= CONTEXT_BUDGET_TOKENS


def test_a_tiny_budget_shrinks_the_context_and_the_map_together() -> None:
    """Бюджет режет контекст, и карта маркеров едет вместе с ним.

    Половина, из-за которой канарейка вообще нужна: бюджет — это ещё один
    механизм, который меняет ЧИСЛО блоков уже после retrieval. Карта, собранная
    до укладки, разошлась бы с текстом ровно здесь.
    """
    store = build_client_store(CORPUS, embed_fns=FAKE_EMBED_FNS)

    wide = pack_for_question(store, "Когда закрываем приёмку?", token_count_fn=_words)
    narrow = pack_for_question(
        store, "Когда закрываем приёмку?", token_count_fn=_words, budget_tokens=12
    )

    assert narrow.blocks <= wide.blocks
    assert narrow.blocks == len(narrow.by_marker)
    assert narrow.text.count("[") == narrow.blocks


# ---------------------------------------------------------------------------
# Одна последовательность на весь путь: маркер [N] у модели и N-й источник у
# человека (CR-01 код-ревью, разрыв 1 верификации)
# ---------------------------------------------------------------------------
#
# **Форма корпуса взята из МЕХАНИЗМА, а не из вкуса.** ``retrieve_and_pack``
# присваивает кандидатам ``pack_score = n - idx`` (5, 4, 3, 2, 1 в порядке
# релевантности), а ``KnapsackPolicy.select`` ранжирует их по ПЛОТНОСТИ
# ``pack_score / tokens`` (``ramcrusher/policy.py:62-64``). Значит короткий
# фрагмент низкого ранга обгоняет длинный фрагмент высокого ровно тогда, когда
# длинный больше короткого более чем во столько раз, во сколько выше его ранг.
# Здесь: длинный имеет ранг 1 (``pack_score`` 2.0) и ~501 слово, короткий —
# ранг 2 (``pack_score`` 1.0) и ~87 слов; плотности 0.0040 против 0.0115, то
# есть блоком ``[1]`` промпта становится КОРОТКИЙ, а первым источником у
# человека — ДЛИННЫЙ.
#
# **Почему подделка счётчика токенов не влияет на порядок.** Порядок плотностей
# ``score / (k · words)`` инвариантен к постоянному множителю ``k``, поэтому
# любая монотонно-линейная функция длины даёт ту же перестановку. Это не
# рассуждение, а замер: `02-ASK02-DIAGNOSIS.md § 3` прогнал тот же путь с
# четырьмя множителями токенов-на-слово (1.0, 1.60, 1.722, 1.85), и
# перестановки не изменились ни разу. Настоящий словарь GigaChat3.1 в узлах не
# поднимается (``llama-cpp-python`` сужен маркером до linux), и здесь он не
# нужен: предмет узла — ПОРЯДОК, а не размер prefill.

#: Слова, по которым узнаётся длинный фрагмент. Повторяются: BM25 обязан
#: поставить его первым, иначе узел проверял бы не перестановку рюкзака, а
#: случайный порядок гибрида.
_LONG_MARKER = "приёмку второго этапа закрываем в срок"

#: ДЛИННЫЙ фрагмент высокой релевантности. Ранг 1 у ретривала, блок ``[2]`` у
#: рюкзака.
_LONG_RELEVANT = CorpusDocument(
    ref_id="span-long-relevant",
    kind="email",
    title="Сроки приёмки второго этапа",
    text="Сроки приёмки второго этапа · 7 августа 2025 года · " + " ".join([_LONG_MARKER] * 82),
    quote="Приёмку второго этапа закрываем в срок.",
)

#: КОРОТКИЙ фрагмент низкой релевантности. Ранг 2 у ретривала, блок ``[1]`` у
#: рюкзака — потому что дешевле.
_SHORT_ASIDE = CorpusDocument(
    ref_id="span-short-aside",
    kind="note",
    title="",
    text="Заметка · 3 марта 2025 года · " + " ".join(["реквизиты прежние приёмка по графику"] * 16),
    quote="Реквизиты прежние.",
)

_ORDER_CORPUS = [_LONG_RELEVANT, _SHORT_ASIDE]

_ORDER_QUESTION = "Когда закрываем приёмку второго этапа?"


def _query_vector(_text: str) -> list[float]:
    """Вектор запроса. Один и тот же: разброс задаётся на стороне документов."""
    return [1.0, 0.0]


def _document_vector(text: str) -> list[float]:
    """Косинус запроса к документу — ПОИМЁННО, а не хэшем.

    Единичные вектора: косинус к ``[1, 0]`` равен первой координате. Длинный
    фрагмент получает 0.92 — выше ``DENSE_ABSTAIN_FLOOR``, иначе продуктовое
    вето вернуло бы пустоту, и узел проверял бы отказ вместо порядка.
    """
    similarity = 0.92 if _LONG_MARKER in text else 0.30
    return [similarity, math.sqrt(1.0 - similarity * similarity)]


_ORDER_EMBED_FNS = (_document_vector, _query_vector)


def _order_store() -> object:
    return build_client_store(_ORDER_CORPUS, embed_fns=_ORDER_EMBED_FNS)


def _refs_of_the_second_retrieval(store: object) -> list[str]:
    """Порядок РЕЛЕВАНТНОСТИ: тот, из которого продукт собирал ссылки ДО правки.

    Композиция повторена здесь намеренно и ровно затем, чтобы «две разные
    последовательности» осталось наблюдаемым свойством корпуса. Адресом ссылки
    этот список больше не является ни в одном месте продукта — он остался вето
    отказа и счётчиком (``stores.retrieve_fragments``).
    """
    hits = retrieve_fragments(store, _ORDER_QUESTION, top_k=5, dense_floor=DENSE_ABSTAIN_FLOOR)
    return [str(hit["ref_id"]) for hit in hits]


def _refs_the_product_sends(store: object) -> list[str]:
    """Что уедет событием ``sources`` — ПРОДУКТОВОЙ функцией, а не копией её.

    Зовётся ``retrieve_for_answer``, а не повторяется её композиция: узел,
    собравший карту сам, зеленел бы и в тот день, когда продукт снова начнёт
    собирать её из другой выборки.
    """
    prepared = retrieve_for_answer(
        store,
        _ORDER_QUESTION,
        token_count_fn=_words,
        dense_floor=DENSE_ABSTAIN_FLOOR,
    )
    return list(prepared.refs)


def test_the_knapsack_really_reorders_the_blocks_on_this_corpus() -> None:
    """**Перестановка ЕСТЬ** — и это наблюдение, а не надежда.

    Первое утверждение секции, и без него следующее было бы вакуумным: диагноз
    измерил, что порядки совпадают на 2 якорях из 12, то есть «совпало» —
    рабочий исход. Узел, проверяющий равенство на корпусе, где переставлять
    нечего, зеленел бы при полностью сломанной адресации.

    Проверяется и вторая половина: НАБОР фрагментов один и тот же. Именно
    поэтому расхождение невозможно поймать счётом — ровно эту слепоту и прожила
    вся фаза (см. соседний узел про число блоков).
    """
    store = _order_store()

    relevance = _refs_of_the_second_retrieval(store)
    prompt = _refs_the_product_sends(store)

    assert set(relevance) == set(prompt), (
        f"наборы фрагментов разошлись: релевантность {relevance}, промпт {prompt}. "
        "Узел про порядок на таком корпусе мерил бы состав окна, а не адрес ссылки"
    )
    assert relevance != prompt, (
        f"рюкзак не переставил блоки: релевантность {relevance}, промпт {prompt}. "
        "Корпус перестал быть тем, ради чего он собран (длинный фрагмент высокого "
        "ранга против короткого низкого) — перечитать KnapsackPolicy.select"
    )


def test_the_number_of_blocks_matches_while_the_order_does_not() -> None:
    """Совпадение ЧИСЕЛ при разном порядке — тот самый зелёный цвет фазы.

    Канарейка ``number_blocks`` сверяет число блоков с числом ссылок ВНУТРИ
    одного вызова движка, а узел эвала
    ``test_the_markers_the_human_sees_number_the_blocks_the_model_saw`` сверял
    ЧИСЛО блоков ручки prefill с длиной списка источников. Оба зелены здесь — и
    оба останутся зелёными при любой перестановке. Узел утверждает эту слепоту
    прямо, чтобы её нельзя было принять за покрытие.
    """
    store = _order_store()

    relevance = _refs_of_the_second_retrieval(store)
    prompt = _refs_the_product_sends(store)

    assert len(relevance) == len(prompt) == len(_ORDER_CORPUS)
    assert relevance != prompt, "на этом корпусе порядки обязаны различаться — иначе узел вакуумен"


def test_the_human_sees_the_numbers_the_model_saw() -> None:
    """``ASK-03``, ``CR-01``. ``refs[i]`` обязан быть блоком ``[i + 1]`` промпта.

    **Это несущее свойство ядра ценности фазы**: «ответ по всей истории СО
    ССЫЛКАМИ на источники». Маркер ``[2]`` в прозе ответа — единственная связь
    утверждения с первоисточником, и если он ведёт на чужой фрагмент, ответ
    выглядит подтверждённым, а человек читает не то письмо. Замер первого
    реального прогона: набор из пяти ``ref_id`` совпал 12 из 12, ПОРЯДОК — 2 из
    12, ожидаемый фрагмент процитирован 0 из 12.

    **Узел был написан ДО правки продукта и прогнан КРАСНЫМ** (задача 1 плана
    ``02-19``): тогда ``refs`` собирались вторым обращением к store — в порядке
    релевантности ``['span-long-relevant', 'span-short-aside']``, — а промпт
    нумеровался рюкзаком в обратном. Сегодня он зелен потому, что вторую
    последовательность неоткуда взять: ``retrieve_for_answer`` отдаёт карту
    промпта, и ``meta['hits']`` в поверхности больше нет.
    """
    store = _order_store()

    numbered = pack_for_question(store, _ORDER_QUESTION, token_count_fn=_words)
    refs = _refs_the_product_sends(store)
    by_marker = [numbered.by_marker[marker] for marker in sorted(numbered.by_marker)]

    assert refs == by_marker, (
        "маркер ведёт не на тот фрагмент, из которого писала модель.\n"
        f"  человек (событие sources): {refs}\n"
        f"  модель  (блоки промпта):   {by_marker}\n"
        "Обе последовательности напечатаны целиком намеренно: без них разбор "
        "пришлось бы начинать заново, с воспроизведения обоих вызовов ретривала"
    )


def test_a_refusal_has_no_map_and_no_addresses_at_all() -> None:
    """``ASK-05``, ``D-48``. Вето сработало — карты нет, адресов нет, отказ объявлен.

    Вето (``DENSE_ABSTAIN_FLOOR``) — работающий критерий ``ASK-05``: 4 отказа из
    4 на неотвечаемых в первом реальном прогоне. Кандидат Г диагноза (снять
    второй ретривал совсем) отвергнут именно потому, что увёл бы вето с пути
    ответа; этот узел держит границу — подготовка ответа по-прежнему умеет
    сказать «не знаю», и говорит она это ПУСТЫМ списком адресов, а не
    отсутствием события.
    """
    faint = build_client_store([_SHORT_ASIDE], embed_fns=_ORDER_EMBED_FNS)

    prepared = retrieve_for_answer(
        faint,
        _ORDER_QUESTION,
        token_count_fn=_words,
        dense_floor=DENSE_ABSTAIN_FLOOR,
    )

    assert prepared.refused is True
    assert prepared.numbered is None
    assert prepared.refs == ()


def test_an_empty_dialogue_window_does_not_move_the_prefill_number() -> None:
    """Правка расширила ВХОД ручки prefill, а не сдвинула измеряемое число.

    Ручка стала принимать окно диалога и считать его в системном ходе. При
    ПУСТОМ окне величина обязана совпасть с прежней до токена — иначе порог
    TTFT (``D-23``, 1100 токенов) начал бы охранять другую величину, и
    сравнивать прогоны до и после правки было бы нельзя.

    Число 599 снято на этом корпусе ДО правки (``system_turn`` 594 + вопрос 5) и
    записано в ``02-19-SUMMARY.md``. Красный здесь означает одно из двух: либо
    правка сдвинула измеряемое число, либо изменился корпус узла — и тогда
    величину надо перемерить, а не подправить.
    """
    store = _order_store()
    system, lead = "системный промпт", "лид:"

    # Как считала ручка ДО правки: бюджет умолчанием, системный ход без истории.
    before = prefill_tokens(
        system=system,
        lead=lead,
        context=pack_for_question(
            store, _ORDER_QUESTION, token_count_fn=_words, budget_tokens=CONTEXT_BUDGET_TOKENS
        ).text,
        question=_ORDER_QUESTION,
        token_count_fn=_words,
    )

    # Как считает ПОСЛЕ: пустое окно ⇒ тот же бюджет и тот же системный ход.
    fitted = fit_history([], lead="", token_count_fn=_words)
    after = prefill_tokens(
        system=system_with_history(system, lead="", lines=fitted.lines),
        lead=lead,
        context=pack_for_question(
            store,
            _ORDER_QUESTION,
            token_count_fn=_words,
            budget_tokens=context_budget(fitted.tokens),
        ).text,
        question=_ORDER_QUESTION,
        token_count_fn=_words,
    )

    assert after == before, f"пустое окно сдвинуло prefill: было {before}, стало {after}"
    assert after["total"] == 599, (
        f"prefill на этом корпусе стал {after['total']} против 599, снятых ДО правки. "
        "Если корпус узла менялся — перемерить и записать новую величину в SUMMARY; "
        "если нет — правка сдвинула то, что обязана была оставить на месте"
    )


def test_one_dialogue_window_gives_prefill_and_the_answer_path_one_packing() -> None:
    """Бюджет рюкзака у обоих путей ОДИН по построению, а не по совпадению.

    Пока выражение бюджета было написано дважды — с вычитанием доли истории на
    пути ответа и умолчанием на ручке prefill, — при непустом окне диалога это
    были две РАЗНЫЕ упаковки. Канарейка порядка (план ``02-26``) сверяла бы их
    между собой и приняла бы законное расхождение за дефект адресации; совпадало
    оно лишь потому, что все случаи эвала однооборотные.

    Вторая половина узла — та, без которой первая была бы тавтологией: с
    бюджетом-умолчанием упаковка на этом окне ДРУГАЯ. То есть расхождение
    реально, и снято оно общим выражением, а не удачей.
    """
    store = _order_store()
    lines = [_turn(60, f"ход{index}") for index in range(3)]
    fitted = fit_history(lines, lead=_LEAD, token_count_fn=_words)

    assert fitted.dropped == 0 and fitted.tokens > 0, (
        f"окно диалога не заняло бюджет ({fitted}): узел проверял бы вычитание нуля"
    )

    prefill_refs = pack_for_question(
        store,
        _ORDER_QUESTION,
        token_count_fn=_words,
        budget_tokens=context_budget(fitted.tokens),
    ).refs
    answer_refs = retrieve_for_answer(
        store,
        _ORDER_QUESTION,
        token_count_fn=_words,
        dense_floor=DENSE_ABSTAIN_FLOOR,
        budget_tokens=context_budget(fitted.tokens),
    ).refs

    assert prefill_refs == answer_refs, (
        f"порядок блоков разошёлся при одном и том же окне диалога: "
        f"prefill {list(prefill_refs)}, путь ответа {list(answer_refs)}"
    )

    stale = pack_for_question(
        store, _ORDER_QUESTION, token_count_fn=_words, budget_tokens=CONTEXT_BUDGET_TOKENS
    ).refs
    assert stale != answer_refs, (
        f"бюджет-умолчание дал ту же упаковку ({list(stale)}), что и бюджет с "
        "вычтенной историей: узел про общий бюджет стал тавтологией — подобрать "
        "окно диалога, на котором рюкзак действительно роняет фрагмент"
    )


def test_prefill_is_counted_in_the_layout_the_engine_actually_sends() -> None:
    """Раскладка та же, что у ``service/llm.py::_messages``: system+lead+context, вопрос.

    Считать «промпт плюс контекст плюс вопрос» без учёта склейки значило бы
    мерить не то, что уедет в модель, — и порог TTFT охранял бы придуманную
    величину.
    """
    counted = prefill_tokens(
        system="системный промпт",
        lead="лид:",
        context="[1] фрагмент архива",
        question="какой вопрос",
        token_count_fn=_words,
    )

    assert counted["system_turn"] == _words("системный промпт\n\nлид:\n[1] фрагмент архива")
    assert counted["question"] == 2
    assert counted["total"] == counted["system_turn"] + counted["question"]


def test_prefill_without_context_does_not_glue_an_empty_lead() -> None:
    """Пустой контекст не тащит за собой строку-лид.

    У клиента без истории модель не зовётся вовсе (``D-48``), но раскладка
    обязана быть честной и здесь: лид над пустотой — это два токена, обещающие
    фрагменты, которых нет.
    """
    counted = prefill_tokens(
        system="системный промпт",
        lead="лид:",
        context="",
        question="вопрос",
        token_count_fn=_words,
    )

    assert counted["system_turn"] == 2
    assert counted["total"] == 3


def test_the_answer_stream_passes_pieces_through_untouched() -> None:
    """``D-57``: постобработки нет. Что модель выдала — то и уехало.

    Латиница здесь намеренно: язык ответа задаёт промпт, а не «исправление»
    после модели. Строка, переписанная постобработкой, перестала бы совпадать с
    тем, по чему считается grounding, и цитата перестала бы быть цитатой.
    """
    pieces = ["The rate ", "is 2600 RUB", " [1]."]

    produced = list(
        answer_stream(
            system="s",
            context="[1] c",
            question="q",
            injected=lambda *_a, **_k: iter(pieces),
        )
    )

    assert produced == pieces


def test_the_answer_stream_counts_the_call_through_the_declared_seam() -> None:
    """Генерация идёт через ``counted_generation_stream``, а не мимо него.

    Требование плана 02-13 дословно: иначе «retrieval не звал модель» перестанет
    быть наблюдаемым в тот день, когда генерация появится, и никто не заметит —
    узел останется зелёным.
    """
    before = RETRIEVAL_COUNTERS.generation_calls

    list(
        answer_stream(
            system="s", context="c", question="q", injected=lambda *_a, **_k: iter(["ок"])
        )
    )

    assert RETRIEVAL_COUNTERS.generation_calls == before + 1


def test_the_ceiling_of_the_answer_comes_from_the_registry() -> None:
    """``max_tokens`` приезжает из ``numbers.py``, а не задаётся по месту (``D-54``)."""
    seen: dict[str, object] = {}

    def _record(system: str, context: str, question: str, max_tokens: int) -> object:
        seen["max_tokens"] = max_tokens
        return iter(["ок"])

    list(answer_stream(system="s", context="c", question="q", injected=_record))

    assert seen["max_tokens"] == MAX_ANSWER_TOKENS


def test_closing_the_stream_reaches_the_generator_inside_the_engine() -> None:
    """Закрытие потока доходит до движка — иначе слот держит брошенная генерация.

    ``make_stream_fn`` возвращает СИНХРОННЫЙ генератор, а ``httpx.stream`` внутри
    него живёт в ``with``: соединение к ``llama-server`` закрывается ровно при
    закрытии генератора. ``task.cancel()`` над задачей, которая крутит ``for`` по
    чужому генератору, соединения не закроет — генератор останется живым, слот
    занятым, а модель продолжит считать до ``max_tokens`` в никуда.

    Отмену доводит план ``02-15``; здесь проверяется, что ей есть за что взяться.
    """
    closed: list[str] = []

    def _closable(*_args: object, **_kwargs: object):
        try:
            yield "первый"
            yield "второй"
        finally:
            closed.append("соединение закрыто")

    stream = answer_stream(system="s", context="c", question="q", injected=_closable)

    assert next(stream) == "первый"
    assert closed == [], "генератор закрылся сам, не дочитав — проверять было бы нечего"

    stream.close()

    assert closed == ["соединение закрыто"]


# ---------------------------------------------------------------------------
# Окно диалога под долей бюджета (D-40)
# ---------------------------------------------------------------------------

#: Лид блока истории. В продукте он приезжает из бэкенда
#: (``corecrm.app.ask.session.HISTORY_LEAD``) — единственного дерева под
#: сканером вокабуляра; здесь он подставлен, потому что предмет узлов — АРИФМЕТИКА
#: доли, а не текст.
_LEAD = "РАНЕЕ В ЭТОМ ДИАЛОГЕ:"


def _turn(words: int, mark: str) -> str:
    """Ход ровно из ``words`` слов. Счётчик узлов считает слово за токен."""
    return " ".join([mark] * words)


def test_a_history_that_fits_is_kept_whole() -> None:
    """Короткое окно проезжает целиком, и ни один ход не теряется."""
    lines = [_turn(3, f"ход{index}") for index in range(HISTORY_WINDOW_TURNS)]

    fitted = fit_history(lines, lead=_LEAD, token_count_fn=_words)

    assert fitted.lines == tuple(lines)
    assert fitted.dropped == 0
    assert fitted.tokens <= int(CONTEXT_BUDGET_TOKENS * HISTORY_BUDGET_SHARE)


def test_history_never_takes_more_than_the_declared_share_of_the_budget() -> None:
    """``D-40``. Доля — ЖЁСТКАЯ: место под факты остаётся при любой истории.

    Ходы здесь заведомо длиннее доли — по половине бюджета каждый. Без потолка
    они уехали бы в промпт целиком, бюджет фрагментов ушёл бы в минус, и ответ
    сорвался бы в отказ по пустому контексту: то есть отказ, вызванный размером
    собственной истории, а не отсутствием ответа в архиве.
    """
    ceiling = int(CONTEXT_BUDGET_TOKENS * HISTORY_BUDGET_SHARE)
    lines = [_turn(CONTEXT_BUDGET_TOKENS // 2, f"длинный{index}") for index in range(3)]

    fitted = fit_history(lines, lead=_LEAD, token_count_fn=_words)

    assert fitted.tokens <= ceiling, (
        f"история заняла {fitted.tokens} токенов при потолке {ceiling}: "
        "доля бюджета перестала быть жёсткой"
    )
    # Место под факты осталось — и это вторая половина утверждения. Без неё
    # «доля соблюдена» было бы выполнено и потолком, равным всему бюджету.
    assert CONTEXT_BUDGET_TOKENS - fitted.tokens >= CONTEXT_BUDGET_TOKENS * (
        1 - HISTORY_BUDGET_SHARE
    )


def test_the_oldest_turn_is_the_one_that_falls_out() -> None:
    """Выбрасывается САМЫЙ СТАРЫЙ ход, а не самый длинный и не последний.

    Диалог — последовательность: выбрось середину или хвост, и «а что с ним?»
    перестанет иметь антецедент. Узел проверяет ИМЕННО порядок: обе редакции
    («режем с конца», «режем самый длинный») дают ту же длину и ту же долю.
    """
    ceiling = int(CONTEXT_BUDGET_TOKENS * HISTORY_BUDGET_SHARE)
    each = ceiling // 2
    lines = [_turn(each, "старый"), _turn(each, "средний"), _turn(each, "свежий")]

    fitted = fit_history(lines, lead=_LEAD, token_count_fn=_words)

    assert fitted.dropped >= 1, "ничего не выпало — узел про порядок вытеснения вакуумен"
    assert fitted.lines[-1] == lines[-1], "выпал свежий ход, а не старый"
    assert lines[0] not in fitted.lines


def test_a_single_turn_over_the_ceiling_leaves_no_history_at_all() -> None:
    """Ход, не влезший один, не влезет никогда — и обрезать его нельзя.

    Обрезанная посреди слова реплика хуже отсутствующей: модель видит
    оборванное предложение и достраивает его сама, а человек этого не видит
    вовсе. Пустая история — состояние, объявленное числом ``dropped``.
    """
    lines = [_turn(CONTEXT_BUDGET_TOKENS, "огромный")]

    fitted = fit_history(lines, lead=_LEAD, token_count_fn=_words)

    assert fitted.lines == ()
    assert fitted.tokens == 0
    assert fitted.dropped == 1


def test_an_empty_window_costs_nothing() -> None:
    """Ни лида, ни токенов: у первого вопроса истории нет по построению."""
    fitted = fit_history([], lead=_LEAD, token_count_fn=_words)
    assert fitted == fit_history((), lead=_LEAD, token_count_fn=_words)
    assert fitted.tokens == 0 and fitted.dropped == 0


# ---------------------------------------------------------------------------
# Отмена доходит до генератора движка (D-49)
# ---------------------------------------------------------------------------


def _endless(closed: threading.Event) -> Iterator[str]:
    """Генератор, который сам не кончается, — как генерация до ``max_tokens``.

    Отмечает СВОЙ ``finally``: именно в нём у движка стоит выход из
    ``with httpx.stream(...)``, то есть закрытие соединения к ``llama-server``.
    """
    try:
        index = 0
        while True:
            index += 1
            yield f"кусок {index}"
    finally:
        closed.set()


async def _read_two(source: AsyncIterator[str], seen: list[str]) -> None:
    """Читать поток, пока читается. Задачу отменяют снаружи."""
    async for chunk in source:
        seen.append(chunk)


def test_cancelling_the_reader_closes_the_engine_generator() -> None:
    """``D-49``, ``T-02-15-05``. Браузер отвалился — генератор движка ЗАКРЫТ.

    **Отмена задачи — это ровно тот механизм, которым рвёт поток Starlette**,
    когда соединение закрывается: он отменяет задачу, крутящую тело ответа, и
    ``CancelledError`` прилетает В КАДР асинхронного генератора, на котором тот
    остановился. Отсюда отрабатывает ``finally`` потока, ставится флаг, и
    производитель закрывает генератор движка своим ``finally`` — в том же
    потоке, который его крутил.

    Без этого слот остаётся занятым брошенной генерацией до ``max_tokens``
    (27–31 с на этой машине), а следующий вопрос всё это время ждёт.

    Асинхронный сценарий идёт через ``asyncio.run``, а не через плагин:
    ``pytest-asyncio`` в воркер не заведён, и ``async def``-узел без него не
    исполняется вовсе — его зелень означала бы ноль (урок плана 02-14).
    """
    closed = threading.Event()
    seen: list[str] = []

    async def _scenario() -> None:
        task = asyncio.create_task(_read_two(closeable_stream(_endless(closed)), seen))
        while len(seen) < 2:
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        # Производитель закрывает генератор в СВОЁМ потоке, вернувшись из
        # `next()`. Ждём отметку, а не спим фиксированно: сон превратил бы узел
        # в измеритель машины.
        assert closed.wait(timeout=5.0), (
            "генератор движка не закрыт после отмены читателя: соединение к "
            "llama-server осталось открытым, слот занят (D-49)"
        )

    asyncio.run(_scenario())
    assert seen[:2] == ["кусок 1", "кусок 2"]


def test_closing_the_stream_explicitly_closes_the_engine_generator() -> None:
    """Вторая форма закрытия — ``contextlib.aclosing`` в месте вызова.

    Ею пользуется сама поверхность (``http.py``), и она нужна отдельно от
    отмены: поток может кончиться не потому, что ушёл браузер, а потому что
    вышли из цикла — например по внутреннему условию. Отмены в этом случае нет
    вовсе, и закрыть поток некому, кроме места вызова.
    """
    closed = threading.Event()
    seen: list[str] = []

    async def _scenario() -> None:
        async with aclosing(closeable_stream(_endless(closed))) as stream:
            async for chunk in stream:
                seen.append(chunk)
                if len(seen) >= 2:
                    break
        assert closed.wait(timeout=5.0), "aclosing не довёл закрытие до генератора движка"

    asyncio.run(_scenario())
    assert seen == ["кусок 1", "кусок 2"]


def test_abandoning_the_stream_without_closing_it_is_exactly_the_bug() -> None:
    """**Измеренное свойство языка, а не гипотеза: ``break`` НЕ закрывает поток.**

    Узел утверждает ТЕКУЩЕЕ поведение и существует ради места вызова: выйти из
    ``async for`` без ``aclosing`` — правка «на одну строку короче», которая
    прошла бы ревью и вернула бы ровно тот отказ, против которого написан весь
    модуль. Асинхронный генератор, из которого просто вышли, Python оставляет
    сборщику мусора; ``finally`` отработает неизвестно когда, а слот всё это
    время занят.

    Форма — та же, что у узлов-ограничений плана 02-13: красный здесь означает
    «поведение изменилось, перепишите узел», а не «сломалось». Владелец
    утверждения — этот файл; место, которое от него защищено, —
    ``http.py::ask_stream``.
    """
    closed = threading.Event()
    seen: list[str] = []

    async def _scenario() -> None:
        async for chunk in closeable_stream(_endless(closed)):
            seen.append(chunk)
            if len(seen) >= 2:
                break
        # Полсекунды — не измерение машины, а верхняя граница «сразу»: если бы
        # закрытие происходило по выходу из цикла, оно случилось бы за
        # миллисекунды. Ожидание ИСТЕКАЕТ, и это утверждение узла.
        assert not closed.wait(timeout=0.5), (
            "выход из async for стал закрывать генератор сам — поведение "
            "изменилось. Перепишите этот узел; aclosing в http.py при этом "
            "остаётся правильной формой, а не становится лишним"
        )

    asyncio.run(_scenario())
    assert seen == ["кусок 1", "кусок 2"]


def test_a_finished_stream_closes_the_generator_too() -> None:
    """Нормальный конец закрывает так же явно, как отмена.

    Без этой половины «закрытие» было бы свойством ОТМЕНЫ, а не потока: поток,
    дочитанный до конца, оставлял бы соединение на совести сборщика мусора.
    """
    closed = threading.Event()

    def _short() -> Iterator[str]:
        try:
            yield "раз"
            yield "два"
        finally:
            closed.set()

    async def _scenario() -> list[str]:
        chunks = [chunk async for chunk in closeable_stream(_short())]
        assert closed.wait(timeout=5.0), (
            "дочитанный до конца поток оставил генератор движка открытым: "
            "закрытие оказалось свойством отмены, а не потока"
        )
        return chunks

    assert asyncio.run(_scenario()) == ["раз", "два"]


def test_a_failure_inside_the_engine_reaches_the_consumer() -> None:
    """Отказ движка доезжает исключением, а не обрывом потока.

    Проглоченное исключение выглядит как закончившийся ответ: поток кончился,
    ``done`` не пришёл — и вызывающий не знает, что произошло. То же правило,
    что у ``D-50``: молчание не является сообщением.
    """

    def _breaks() -> Iterator[str]:
        yield "начало"
        raise RuntimeError("движок отвалился")

    async def _scenario() -> None:
        with pytest.raises(RuntimeError, match="движок отвалился"):
            async for _ in closeable_stream(_breaks()):
                pass

    asyncio.run(_scenario())


def test_a_stream_that_cannot_be_closed_is_refused_loudly() -> None:
    """Незакрываемый поток — ГРОМКИЙ отказ, а не тихая деградация.

    ``iter([...])`` не имеет ``close()``, и с ним отмена до модели не дойдёт.
    Пропусти это молча — и «отмена работает» стало бы зависеть от того, какой
    объект вернул шов генерации, а заметить разницу можно было бы только по
    времени ответа на следующий вопрос.
    """

    async def _scenario() -> None:
        with pytest.raises(TypeError, match="не закрываем"):
            async for _ in closeable_stream(iter(["раз", "два"])):
                pass

    asyncio.run(_scenario())
