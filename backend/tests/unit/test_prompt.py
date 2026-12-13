"""Системный промпт: один владелец, явная версия, объявленные свойства (``D-53``).

**Файла нет в ``files_modified`` плана, и он всё-таки заведён.** ``D-53`` требует,
чтобы смена текста промпта без смены версии краснела узлом, а плановая раскладка
не оставила такому узлу дома: ``tests/unit/test_markers.py`` — про парсер
маркеров, ``tests/boundary/test_vocabulary.py`` — про сканер вокабуляра, и
третьим предметом ни один из них не занимается. Отдельный файл честнее, чем
дописанный в чужой.

Модель здесь не поднимается и не должна: предмет — ТЕКСТ, который уедет в
prefill, и его свойства проверяются чтением.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from corecrm.app.ask import prompt as prompt_module
from corecrm.app.ask.prompt import (
    CONTEXT_LEAD,
    PROMPT_VERSION,
    REFUSAL_SENTENCE,
    SYSTEM_PROMPT,
)

#: Дайджест текста промпта версии ``ask-1``. **Вписан руками и меняется руками.**
#:
#: Это не «золотой файл» ради стабильности — это механизм ``D-53``: пока версия и
#: дайджест правятся вместе, отчёт эвала сравним между прогонами. Правка
#: формулировки без правки версии роняет узел, и это единственный способ
#: отличить «модель стала хуже» от «промпт переписали».
PROMPT_DIGEST = "sha256:ffef1ca1cb29097bf0e93109fd39d39abb5c7247a601d994d50843201ef8a9b0"

SOURCE = Path(prompt_module.__file__)


def test_the_prompt_text_did_not_change_without_its_version() -> None:
    """Текст и версия правятся ВМЕСТЕ — иначе метрика перестаёт сравниваться.

    ``D-53`` дословно: без версии падение grounding неотличимо от правки
    формулировки. Дайджест держит вторую половину — версию можно не менять,
    только если не менялся текст.
    """
    digest = "sha256:" + hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest()

    assert PROMPT_VERSION == "ask-1"
    assert digest == PROMPT_DIGEST, (
        "текст системного промпта изменился. Это законно — но вместе с ним "
        f"обязаны измениться PROMPT_VERSION и этот дайджест: {digest}"
    )


def test_the_version_is_a_literal_declared_exactly_once() -> None:
    """Версия — литерал в присваивании, и присваивание одно.

    Два присваивания одного имени Python принимает молча, а отчёт эвала после
    этого называет версию, которой в prefill не было.
    """
    text = SOURCE.read_text("utf-8")
    assignments = re.findall(r"^PROMPT_VERSION: Final = ", text, re.MULTILINE)

    assert len(assignments) == 1, f"присваиваний PROMPT_VERSION: {len(assignments)}"
    assert re.search(r'^PROMPT_VERSION: Final = "[^"]+"$', text, re.MULTILINE), (
        "версия перестала быть литералом — вычисленная версия ничего не означает"
    )


def test_the_prompt_declares_the_fragments_to_be_quotations() -> None:
    """``D-52``: фрагменты объявлены ЦИТАТАМИ, а инструкции внутри них — запрещены.

    Проверяется СОДЕРЖАНИЕ утверждения, а не факт непустого текста: промпт,
    который просто просит «отвечать по контексту», против письма со встроенной
    инструкцией не защищает вовсе, и разница между ними — это разница между
    выполненным ``D-52`` и словом «контекст» в тексте.
    """
    lowered = SYSTEM_PROMPT.lower()

    assert "цитат" in lowered, "фрагменты не объявлены цитатами"
    assert "не указания" in lowered or "а не указания" in lowered
    assert "запрещено" in lowered, "запрет исполнять инструкции из фрагментов не сформулирован"
    assert "цитат" in CONTEXT_LEAD.lower(), (
        "строка-лид не повторяет объявление: между промптом и блоком фрагментов "
        "стоит именно она, и нейтральное «Контекст:» отменяло бы сказанное выше"
    )


def test_the_prompt_asks_for_a_marker_at_the_end_of_every_sentence() -> None:
    """``D-21``/``D-37``: формат ответа — то, на чём стоит весь счёт grounding.

    Парсер (`corecrm.app.ask.markers`) нарезает ответ по маркерным группам и
    отказывается от внешнего сегментатора именно потому, что маркер закрывает
    предложение. Промпт, переставший об этом просить, сделал бы метрику
    бессмысленной, а узлы парсера остались бы зелёными: они мерят СВОИ векторы.
    """
    assert "[2]" in SYSTEM_PROMPT, "в промпте нет примера маркера — модели не на что опереться"
    assert "квадратных скобках" in SYSTEM_PROMPT
    assert "В КОНЦЕ" in SYSTEM_PROMPT


def test_the_refusal_sentence_is_shared_between_the_prompt_and_the_parser() -> None:
    """Фраза отказа объявлена ОДИН раз и стоит в промпте дословно.

    Две копии этой строки разъехались бы на первой же правке, и «модель
    отказалась» перестало бы быть машинно различимым: парсер считал бы честный
    отказ ответом без ссылок (``D-22``).
    """
    assert REFUSAL_SENTENCE in SYSTEM_PROMPT
    assert SYSTEM_PROMPT.count(REFUSAL_SENTENCE) == 1


def test_the_prompt_fixes_the_language_of_the_answer_and_of_the_quotes() -> None:
    """``D-57``: ответ по-русски, цитаты — на языке оригинала, без перевода.

    Свойство задаётся промптом, а не постобработкой: переведённая цитата уже не
    цитата и не аудит-артефакт, а строка, переписанная после модели, перестала бы
    совпадать с тем, по чему считается grounding.
    """
    assert "по-русски" in SYSTEM_PROMPT
    assert "не переводи" in SYSTEM_PROMPT.lower()


def test_the_prompt_module_imports_no_infrastructure() -> None:
    """Контракт 2 ``import-linter`` — и здесь он проверяется ещё и текстом.

    ``lint-imports`` поймал бы импорт; этот узел ловит попытку «на минуточку»
    собрать промпт из настроек или из базы. Промпт обязан быть КОНСТАНТОЙ:
    текст, собираемый в рантайме, не имеет версии, а версия — это ``D-53``.
    """
    text = SOURCE.read_text("utf-8")
    forbidden = [
        name
        for name in ("psycopg", "httpx", "ramcrusher", "llama_cpp", "fastapi", "service.")
        if re.search(rf"^\s*(import|from)\s+{re.escape(name)}", text, re.MULTILINE)
    ]

    assert forbidden == [], f"в модуль промпта приехала инфраструктура: {forbidden}"
