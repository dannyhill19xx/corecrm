"""D-11: активная версия нарезки у воркера и у бэкенда — одно и то же число.

Два процесса, два окружения, две копии одного числа. Импортом их не свести:
`corecrm` в окружение воркера не ставится (конфликт пинов `httpx`/`fastapi`,
воспроизведён отказом резолвера — `worker/README.md`), а `corecrm_worker` не
ставится в окружение бэкенда по той же причине. Единственный канал сверки —
ЧТЕНИЕ ИСХОДНИКА воркера текстом.

**Почему на это стоит тратить узел.** Разойдись два числа — индексатор фазы 2
собрал бы store `where chunker_version = <версия воркера>`, а спаны в базе несли
бы версию бэкенда. Результат: пустой store при полностью зелёном прогоне, и
симптом наружу выглядит как «модель не нашла». Это худший из отказов, тихий.

Форма унаследована от `test_harness.py`: регулярка на ЛИТЕРАЛ в присваивании
плюс `assert found` как защита от вакуумности. Узел, не нашедший ни одного
объявления, обязан краснеть, а не радоваться пустому списку.
"""

from __future__ import annotations

import re

import pytest

from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, MAX_WORDS_PER_SPAN
from tests.conftest import BACKEND_ROOT

#: Корень репозитория: `worker/` лежит рядом с `backend/`.
REPO_ROOT = BACKEND_ROOT.parent

#: Конфигурация воркера. Читается текстом — импортировать её отсюда невозможно.
WORKER_CONFIG = REPO_ROOT / "worker" / "src" / "corecrm_worker" / "config.py"

#: Пропуск с НАЗВАННОЙ причиной для прогона вне репозитория (WR-17): сьют
#: бэкенда обязан работать и из установленного колеса, где `worker/` рядом нет.
#: Молчаливый skip запрещён каноном «тихих заглушек нет»; `addopts = -ra`
#: печатает эту строку. В репозитории файл есть, поэтому пропуск не наступает.
needs_worker = pytest.mark.skipif(
    not WORKER_CONFIG.exists(),
    reason=f"{WORKER_CONFIG} отсутствует (прогон вне репозитория) — сверять число не с чем",
)

#: Объявления в конфигурации воркера. Форма зафиксирована: значение обязано быть
#: литералом в присваивании, а не вычисляться, — иначе «одно объявление»
#: перестаёт быть проверяемым утверждением, а сверка становится невозможной.
VERSION_IN_WORKER = re.compile(r'^ACTIVE_CHUNKER_VERSION:\s*Final\s*=\s*"([^"]+)"$', re.MULTILINE)
WORDS_IN_WORKER = re.compile(r"^MAX_WORDS_PER_SPAN:\s*Final\s*=\s*(\d+)$", re.MULTILINE)


@needs_worker
def test_the_active_chunker_version_is_the_same_number_on_both_sides() -> None:
    """`ACTIVE_CHUNKER_VERSION` воркера совпадает с объявлением бэкенда."""
    source = WORKER_CONFIG.read_text("utf-8")
    found = VERSION_IN_WORKER.findall(source)

    # Защита от вакуумности: узел, не нашедший ни одного объявления, обязан
    # краснеть. Иначе переименование константы в воркере прошло бы зелёным.
    assert found, (
        f"в {WORKER_CONFIG.name} нет объявления ACTIVE_CHUNKER_VERSION литералом — сверять не с чем"
    )
    assert len(found) == 1, f"объявлений ACTIVE_CHUNKER_VERSION: {len(found)}, ожидалось одно"
    assert found[0] == ACTIVE_CHUNKER_VERSION, (
        f"версия нарезки разошлась: воркер {found[0]!r}, бэкенд {ACTIVE_CHUNKER_VERSION!r}. "
        "Это пустой store при зелёном прогоне, а не расхождение стиля."
    )


@needs_worker
def test_the_word_ceiling_is_the_same_number_on_both_sides() -> None:
    """`MAX_WORDS_PER_SPAN` воркера совпадает с объявлением бэкенда.

    Потолок стоит на стороне чанкера (Pitfall 4), но воркер задаёт им параметры
    `build_index`. Разойдись числа — документ, уложившийся в одно окно у
    бэкенда, породил бы два у воркера, и `quote` у ОБОИХ стал бы `None`:
    человеку показалась бы augmented-строка вместо цитаты.
    """
    source = WORKER_CONFIG.read_text("utf-8")
    found = WORDS_IN_WORKER.findall(source)

    assert found, (
        f"в {WORKER_CONFIG.name} нет объявления MAX_WORDS_PER_SPAN литералом — сверять не с чем"
    )
    assert len(found) == 1, f"объявлений MAX_WORDS_PER_SPAN: {len(found)}, ожидалось одно"
    assert int(found[0]) == MAX_WORDS_PER_SPAN, (
        f"потолок слов разошёлся: воркер {found[0]}, бэкенд {MAX_WORDS_PER_SPAN}"
    )
