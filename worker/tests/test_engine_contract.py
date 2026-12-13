"""ENGINE-02 + ENGINE-01: девять символов движка, каждый подкреплён ЖИВЫМ вызовом.

Смысл файла — в слове «живым». Декларация без вызова («символ существует»,
«у него такая сигнатура») делает красный тест двусмысленным: он одинаково
означает и «движок сменил форму», и «наша декларация устарела». Гейт,
допускающий второе прочтение, перестаёт быть свидетельством. Поэтому каждый из
девяти символов здесь ВЫЗЫВАЕТСЯ, и ни один вызов не требует ни модели, ни GGUF,
ни сети — иначе контракт нельзя было бы прогнать на машине разработчика.

**Переобъявлено фазой 4 (план 04-03): шесть → восемь.** Движок 0.2.x несёт
агентский seam — ``make_agent_fn`` (канал constrained decoding) и
``schema_to_grammar`` (JSON Schema → GBNF); оба вызываются здесь через
``injected=``/чистую функцию, без модели и без сети, — несовместимый релиз
движка краснеет в quick-полосе воркера ДО всякого рантайма (D-08).

**Переобъявлено фазой 8 (план 08-04): восемь → девять.** Девятый —
``service.documents.extract`` под нашим именем ``extract_pages``: разбор файла
на страницы ``[{page, text, approx}]``. Число стоит в ИМЕНИ узла ниже намеренно
— так расширение контракта видно диффом, а не появляется из нового импорта в
чужом модуле (D-19).

``ingest_document`` и ``pages_to_docs`` НЕ вводятся, и это решение, а не
забывчивость: обе режут текст СВОИМИ правилами (символьное окно 1500/200 либо
клаузальный сплит), а нарезчик в проекте один — ``corecrm.app.chunking`` (D-11
фазы 2, узел ``backend/tests/unit/test_chunker_version_agreement.py``). Второй
нарезчик, приехавший зависимостью, не краснеет нигде: он просто кладёт рядом
спаны с другими границами и другим ``span_id``.

**Открытый вопрос 1 исследования — решение записано здесь, а не только в
SUMMARY.** D-15 ограничивал контракт ПЯТЬЮ символами. ENGINE-02 называет
``extract_fields(system=...)`` поимённо, а ресёрч проверил, что символ
вызывается за одну строку и без модели — через инжектированный ``stream_fn``.
Включён ШЕСТЫМ: так закрываются оба текста сразу и не возникает
traceability-развилки «требование говорит одно, решение другое».

Ходить в движок напрямую здесь нельзя: продукт импортирует его в одном месте,
и это место — ``corecrm_worker.engine_contract``. Тест ходит туда же, поэтому
исчезнувший ре-экспорт краснеет вместе с изменившимся символом.
"""

from __future__ import annotations

import dataclasses
import inspect
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

from corecrm_worker.engine_contract import (
    ENGINE_SYMBOLS,
    EngineConfig,
    build_context_store,
    extract_fields,
    extract_pages,
    make_agent_fn,
    make_generation_stream,
    make_token_counter,
    pack_context,
    schema_to_grammar,
)

#: Поля ``RagConfig``, которые ЧИТАЕТ эта фаза. Проверяется НАЛИЧИЕ ИМЁН, а не
#: типы, и это не послабление: аннотации ``rerank_min_score: float`` и
#: ``dense_abstain_floor: float`` в движке ВРУТ — дефолт у обоих ``None``.
#: Проверка типа краснела бы на исправном движке.
FIELDS_THIS_PHASE_READS = frozenset(
    {
        "rag_context_tokens",
        "max_tokens",
        "retrieve_k",
        "rerank_top",
        "rerank_enabled",
        "dense_abstain_floor",
        "hybrid",
        "embed_model",
        "llm_backend",
        "llm_url",
        "model_path",
        "budget_unit",
    }
)

#: Один документ, уложенный в одно окно. `quote` дословен — на этом стоит
#: обещание «ссылка ведёт в цитату».
QUOTE = "Приёмку закрываем до 30 апреля."
DOC: dict[str, str] = {
    "text": f"Тема · 12 марта 2025 · Иванов · исходящее{chr(10)}{QUOTE}",
    "quote": QUOTE,
    "kind": "interaction",
    "ref_id": "s1",
}


def _fake_stream(system: str, context: str, question: str, max_tokens: int) -> Iterator[str]:
    """Шов вместо модели: движок объявляет его сам (``injected=``)."""
    yield '{"дата": "2025-03-12"}'


def _store() -> Any:
    return build_context_store([DOC], chunk_tokens=512, overlap=0)


def test_every_exported_symbol_is_the_engines_own_object() -> None:
    """Обёртка ре-экспортирует ДВИЖОК, а не нашу реализацию с тем же именем.

    Без этого узла контракт можно было бы «починить», подсунув свою функцию:
    все векторы ниже позеленели бы, а связь с движком исчезла бы. Здесь
    проверяется происхождение каждого символа — модуль, в котором он объявлен.
    Оба символа фазы 4 (``make_agent_fn``, ``schema_to_grammar``) покрыты тем же
    правилом: происхождение — ``service.*``, не наша копия.
    """
    origins = {
        "EngineConfig": EngineConfig.__module__,
        "build_context_store": build_context_store.__module__,
        "pack_context": pack_context.__module__,
        "make_generation_stream": make_generation_stream.__module__,
        "make_token_counter": make_token_counter.__module__,
        "extract_fields": extract_fields.__module__,
        "make_agent_fn": make_agent_fn.__module__,
        "schema_to_grammar": schema_to_grammar.__module__,
        "extract_pages": extract_pages.__module__,
    }
    assert set(origins) == set(ENGINE_SYMBOLS), (
        f"список ENGINE_SYMBOLS разошёлся с проверяемым: {sorted(origins)} против "
        f"{sorted(ENGINE_SYMBOLS)}"
    )
    strangers = {
        name: module for name, module in origins.items() if not module.startswith("service")
    }
    assert strangers == {}, f"это уже не движок, а наша копия: {strangers}"


def test_the_config_has_every_field_this_phase_reads() -> None:
    """1/6. ``RagConfig`` — живой вызов: dataclass строится и поля читаются."""
    names = {field.name for field in dataclasses.fields(EngineConfig)}
    missing = sorted(FIELDS_THIS_PHASE_READS - names)
    assert missing == [], f"движок потерял поля, которые читает фаза: {missing}"

    # Живой вызов, а не только интроспекция: конфигурация действительно строится
    # и её поля читаются. Пустой `model_path` — это ветка Pitfall 12 ниже.
    config = EngineConfig(model_path="")
    assert config.model_path == ""
    assert hasattr(config, "budget_unit")


def test_a_document_that_fits_one_window_keeps_its_quote() -> None:
    """2/6 и инвариант нумерации. ``build_index`` — живой вызов.

    ``quote`` — то, что увидит человек по ссылке. Движок роняет его в ``None``,
    если документ породил больше одного окна (Pitfall 4), поэтому «уложился в
    одно окно» — проверяемое утверждение, а не надежда.
    """
    store = _store()
    assert store.chunks, "store пуст — документ не доехал до нарезки"
    assert store.chunks[0].quote == QUOTE, (
        f"цитата потеряна: {store.chunks[0].quote!r} вместо {QUOTE!r}"
    )
    # Инвариант, на котором стоит нумерация маркеров (§ Pattern 5): пустая
    # строка внутри чанка расщепила бы его на два абзаца при обратном разборе.
    assert "\n\n" not in store.chunks[0].text


def test_retrieval_returns_context_and_links_with_the_keys_the_phase_uses() -> None:
    """3/6. ``retrieve_and_pack`` — живой вызов, форма возврата сверена."""
    context, links = pack_context(
        _store(), "когда приёмка", domain=(), fresh=False, budget_tokens=200
    )
    assert isinstance(context, str)
    assert isinstance(links, list)
    assert links, "по вопросу, на который ответ есть, ссылок не пришло вовсе"
    assert isinstance(links[0], dict)
    assert set(links[0]) >= {"kind", "ref_id", "title", "score"}, (
        f"ссылка потеряла ключи, которые читает фаза: {sorted(links[0])}"
    )


def test_a_meaningless_question_gets_an_empty_answer_not_a_plausible_one() -> None:
    """4/6. Отказ СУЩЕСТВУЕТ и проверяем: BM25-only отдаёт ровно ``("", [])``.

    Это половина ASK-05, доступная без модели. Вторая половина — гибрид с
    ``dense_abstain_floor`` (Pitfall 9): RRF даёт положительный скор КАЖДОМУ
    чанку, поэтому без floor пустоты не будет никогда. Здесь фиксируется, что
    пустота вообще выразима в этом API.
    """
    assert pack_context(_store(), "погода на Марсе", domain=(), fresh=False, budget_tokens=200) == (
        "",
        [],
    )


def test_the_generation_seam_works_without_a_model() -> None:
    """5/6. ``make_stream_fn(injected=...)`` — живой вызов, модели не требует."""
    stream = make_generation_stream(injected=_fake_stream)
    produced = list(stream("система", "контекст", "вопрос", 10))
    assert produced == ['{"дата": "2025-03-12"}']


def test_the_token_counter_says_no_out_loud_when_there_is_no_model() -> None:
    """6/6. ``make_token_counter`` — живой вызов и его самый важный режим.

    Сигнатура (ровно один параметр ``cfg``) — половина утверждения. Вторая
    половина — Pitfall 12: при пустом ``model_path`` функция возвращает ``None``
    и НЕ поднимает исключения. Именно поэтому воркер обязан падать на старте
    сам: единица бюджета контекста — предмет D-14/D-23, а тихая подмена единицы
    утроила бы TTFT без единой строки уровня ERROR (T-02-11-05).

    Вызов не требует ни GGUF, ни ``llama_cpp``: до импорта дело не доходит.
    """
    assert list(inspect.signature(make_token_counter).parameters) == ["cfg"]
    assert make_token_counter(EngineConfig(model_path="")) is None


def test_field_extraction_runs_through_the_injected_stream_and_takes_a_system_prompt() -> None:
    """6-й символ (открытый вопрос 1). ``extract_fields(system=...)`` — живой вызов.

    ENGINE-02 называет этот символ поимённо и вместе с именованным аргументом
    ``system``. Символ вызывается за одну строку и модели не требует, поэтому
    решение — включить его в контракт, а не оставлять требование без узла.
    """
    assert "system" in inspect.signature(extract_fields).parameters
    extracted = extract_fields(
        _fake_stream, "текст письма", ["дата"], system="отвечай только по тексту"
    )
    assert extracted == {"дата": "2025-03-12"}


def test_the_contract_covers_exactly_nine_symbols() -> None:
    """Список закрыт: ДЕСЯТЫЙ символ не может приехать молча.

    Расширение контракта — решение (D-15 расширялся до шести решением; шесть →
    восемь — решение фазы 4, план 04-03: агентский канал и конвертер грамматик;
    восемь → девять — решение фазы 8, план 08-04: разбор файла на страницы), и
    оно обязано быть видно диффом этого файла, а не появляться из импорта.

    **Число стоит в ИМЕНИ узла, и это механизм, а не украшение.** Переименование
    попадает в дифф отдельной строкой рядом с правкой ``ENGINE_SYMBOLS``, то
    есть расширение контракта нельзя провести правкой одной цифры в ассерте.
    """
    assert len(ENGINE_SYMBOLS) == 9, f"символов в контракте: {len(ENGINE_SYMBOLS)}"
    assert isinstance(ENGINE_SYMBOLS, tuple), "список обязан быть неизменяемым"


def _fake_agent(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]], grammar: str, max_tokens: int
) -> str:
    """Шов вместо канала: движок объявляет его сам (``injected=`` побеждает)."""
    return f"{len(messages)}:{len(tools)}:{grammar}:{max_tokens}"


def test_the_agent_channel_hands_back_the_injected_callable_untouched() -> None:
    """7-й символ (фаза 4). ``make_agent_fn(injected=...)`` — живой вызов без модели.

    Форма seam'а заморожена движком (сигнатура ``["cfg", "injected"]`` — тест
    самого движка), а здесь — потребителем: ``injected`` побеждает и
    возвращается ТЕМ ЖЕ объектом (тот же паттерн, что ``make_stream_fn``), и
    четвёрка аргументов канала проходит насквозь. Ни httpx, ни llama-server
    вызов не требует — контракт живёт в quick-полосе (D-08).
    """
    assert list(inspect.signature(make_agent_fn).parameters) == ["cfg", "injected"]
    channel = make_agent_fn(None, injected=_fake_agent)
    assert channel is _fake_agent, "injected обязан побеждать и возвращаться нетронутым"
    produced = channel(
        [{"role": "user", "content": "письмо"}],
        [{"name": "client.update_fields"}],
        'root ::= "x"',
        32,
    )
    assert produced == '1:1:root ::= "x":32'


def test_schema_to_grammar_turns_a_flat_schema_into_a_root_rule() -> None:
    """8-й символ (фаза 4). ``schema_to_grammar`` — живой вызов на плоской схеме.

    Конвертер — вендор ``json_schema_to_grammar.py`` @ e3546c794 внутри движка;
    здесь утверждается ФОРМА контракта: единственный параметр ``schema`` и
    строка GBNF с правилом ``root ::=`` на выходе. Семантику грамматик стерегут
    другие дома (линт плоскости — backend, конвейер валидатора — план 04-05).
    """
    assert list(inspect.signature(schema_to_grammar).parameters) == ["schema"]
    grammar = schema_to_grammar(
        {
            "type": "object",
            "properties": {"note": {"type": "string"}},
            "required": ["note"],
            "additionalProperties": False,
        }
    )
    assert isinstance(grammar, str)
    assert "root ::=" in grammar, f"конвертер не отдал правило root: {grammar[:120]!r}"


def test_page_extraction_hands_back_the_page_shape_and_nothing_else(tmp_path: Path) -> None:
    """9-й символ (фаза 8). ``extract`` — живой вызов, ни модели, ни GGUF.

    Проверяется ФОРМА выдачи — ``{page, text, approx}``, — а не наблюдение «на
    нашем наборе получается так»: план ``08-04`` строит на этой форме отчёт
    разбора, а ``approx`` (Ловушка 3 замера ``08-02``) — признак «нумерация
    приблизительная», без которого псевдостраница доедет до экрана настоящей.

    Вход — ``.txt``, а не PDF, и это не упрощение: диспетчер движка разбирает
    расширение, ветка ``.txt`` не требует ни ``pypdf``, ни ``python-docx``, и
    контракт остаётся прогоняемым на машине разработчика (D-08). Ровно по той
    же причине остальные восемь символов зовутся через ``injected=``.

    Вторая половина узла — ОТКАЗ: неизвестное расширение поднимает
    ``ValueError``, а не возвращает пустой список. Тихая пустота здесь была бы
    неотличима от документа без текста, то есть ровно той молчаливой потерей,
    против которой написана вся фаза.
    """
    document = tmp_path / "договор.txt"
    document.write_text(QUOTE, encoding="utf-8")

    pages = extract_pages(str(document))
    assert [set(page) for page in pages] == [{"page", "text", "approx"}], pages
    assert pages[0]["page"] == 1
    assert pages[0]["text"] == QUOTE
    assert pages[0]["approx"] is True, (
        "у .txt физических страниц нет — движок обязан признаться в этом "
        "признаком approx, иначе псевдостраница доедет до экрана настоящей"
    )

    unknown = tmp_path / "договор.rtf"
    unknown.write_text(QUOTE, encoding="utf-8")
    with pytest.raises(ValueError):
        extract_pages(str(unknown))


def test_the_seam_accepts_the_shape_the_engine_documents() -> None:
    """Сигнатура шва — часть контракта: её читает генерация плана 02-14."""
    injected: Iterable[str] = make_generation_stream(injected=_fake_stream)("s", "c", "q", 1)
    assert list(injected) == ['{"дата": "2025-03-12"}']
    assert "injected" in inspect.signature(make_generation_stream).parameters


def test_the_lock_keeps_llama_cpp_python_on_the_measured_revision() -> None:
    """Тройное выравнивание ревизий — тест, а не удача перелока (Pitfall 5 фазы 4).

    ``llama-cpp-python`` **0.3.34** вендорит llama.cpp ``e3546c794`` — РОВНО ту
    ревизию, что стоит тегом ``b9976`` в ``deploy/Dockerfile.llama``: словарь
    токенайзера (воркер), ``llama-server`` контура и валидатор GBNF обязаны жить
    на ОДНОЙ ревизии. На PyPI уже лежит 0.3.35 с другим vendored llama.cpp, а пин
    манифеста — серия ``==0.3.*``: любой перелок воркера может сдвинуть версию
    МОЛЧА, и три потребителя разъедутся без единой красной строки. Поэтому лок
    читается здесь текстом (tomllib), и дрейф краснеет в quick-полосе.

    Осознанный апгрейд = правка ЭТОГО теста + перезамер тройки (Dockerfile.llama,
    словарь, валидатор) — это и делает сдвиг решением, а не дрейфом.
    """
    lock_path = Path(__file__).resolve().parents[1] / "uv.lock"
    lock = tomllib.loads(lock_path.read_text("utf-8"))
    versions = {
        package["name"]: package["version"]
        for package in lock.get("package", [])
        if package.get("name") == "llama-cpp-python"
    }
    assert versions, "llama-cpp-python исчез из worker/uv.lock — перелок снёс пакет целиком"
    assert versions == {"llama-cpp-python": "0.3.34"}, (
        "перелок сдвинул llama-cpp-python с измеренной ревизии: "
        f"{versions} вместо 0.3.34 (0.3.34 ↔ e3546c794 ↔ b9976 — валидатор, "
        "сервер и словарь обязаны жить на одной ревизии; осознанный апгрейд = "
        "правка этого теста + перезамер, см. docs/BOM.md § Образ worker)"
    )
