"""Единственная точка импорта движка во всём продукте.

Тонкая обёртка над девятью символами ``ramcrusher-engine``: наружу воркер отдаёт
СВОИ имена, внутрь ходит в ``service.*``. Смысл тот же, что у
``backend/src/corecrm/adapters/outbox.py``, — один владелец объявления:

* переход движка на ``0.2.x`` (фаза 4, seam под constrained decoding) правил
  ОДИН файл кода — этот, — а не столько файлов, сколько мест зовёт движок;
* сканер вендоринга и контракт-тест смотрят в одну точку, а не гоняются за
  импортами по дереву;
* переименование символа в апстриме краснеет один раз и здесь.

**Обёртка обязана оставаться тонкой.** Ни логики, ни умолчаний, ни «удобных»
аргументов: всё, что она добавит, станет вторым поведением рядом с движком, и
контракт-тест перестанет отвечать на вопрос «движок ещё той же формы?».
Параметры вызовов задают планы 02-12…02-15, каждый в своём месте.

Восемь, а не шесть — решение фазы 4 (ENGINE-01, план 04-03): движок 0.2.x несёт
агентский канал ``make_agent_fn`` и конвертер грамматик ``schema_to_grammar``.
``extract_fields``-фолбэк стоп-условия роадмапа («seam не расширить» → стадия A
через перечисление в поле) остаётся выразимым через прежний символ 6/8.

Шесть, а не пять (D-15 расширен решением): ``extract_fields(system=...)``
назван в ENGINE-02 поимённо, вызывается за одну строку и модели не требует —
см. ``tests/test_engine_contract.py``.

Девять, а не восемь — решение фазы 8 (D-19, план 08-04): разбор файла на
страницы живёт в движке, где политика чтения PDF уже написана и измерена
(замер ``08-02``, 54 страницы шести классов). Девятый символ —
``service.documents.extract`` под именем ``extract_pages``.

**Восьмой и девятый символы движка СЮДА НЕ ВЗЯТЫ намеренно.**
``ingest_document`` и ``pages_to_docs`` существуют в том же модуле движка и
делают ровно то, чего продукту делать нельзя: режут текст своими правилами —
символьным окном 1500/200 либо клаузальным сплитом ``service.structure``. Нарезчик
в проекте ОДИН (``corecrm.app.chunking``, D-11 фазы 2), и держится он тем, что
второго физически нет. Второй нарезчик, приехавший зависимостью, не краснеет
нигде: он просто кладёт рядом спаны с другими границами и другим ``span_id``, и
обнаружилось бы это на первой цитате, ведущей мимо. Страницы движок отдаёт —
режем их мы.
"""

from __future__ import annotations

from typing import Final

# Ровно девять импортов, и все — здесь. Любая другая строка `from service...`
# внутри `corecrm_worker` это дефект: узел
# `tests/test_engine_contract.py::test_every_exported_symbol_is_the_engines_own_object`
# проверяет происхождение символов, а grep по пакету — единственность точки.
from service.agent import make_agent_fn  # 7/9 — агентский канал (constrained decoding)
from service.config import RagConfig as EngineConfig  # 1/9 — конфигурация движка
from service.documents import extract as extract_pages  # 9/9 — файл → страницы
from service.extract import extract_fields  # 6/9 — извлечение полей по тексту
from service.grammar import schema_to_grammar  # 8/9 — JSON Schema → GBNF
from service.llm import make_stream_fn as make_generation_stream  # 4/9 — шов генерации
from service.llm import make_token_counter  # 5/9 — точный счётчик токенов
from service.rag import build_index as build_context_store  # 2/9 — сборка store
from service.rag import retrieve_and_pack as pack_context  # 3/9 — retrieval + упаковка

#: Состав контракта. Список ЗАКРЫТ: ДЕСЯТЫЙ символ — это решение, и оно обязано
#: быть видно диффом этого файла, а не появиться из нового импорта в чужом
#: модуле. Узел `test_the_contract_covers_exactly_nine_symbols` следит за числом,
#: и число стоит в его ИМЕНИ: правка одной цифры в ассерте расширением контракта
#: не является.
ENGINE_SYMBOLS: Final[tuple[str, ...]] = (
    "EngineConfig",
    "build_context_store",
    "pack_context",
    "make_generation_stream",
    "make_token_counter",
    "extract_fields",
    "make_agent_fn",
    "schema_to_grammar",
    "extract_pages",
)

__all__ = [
    "ENGINE_SYMBOLS",
    "EngineConfig",
    "build_context_store",
    "extract_fields",
    "extract_pages",
    "make_agent_fn",
    "make_generation_stream",
    "make_token_counter",
    "pack_context",
    "schema_to_grammar",
]
