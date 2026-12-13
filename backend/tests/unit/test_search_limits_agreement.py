"""IN-02: два числа поиска — одно и то же в сервере и в браузере.

Минимальная длина запроса и потолок группы «В истории» набраны ДВАЖДЫ: в
`corecrm.app.queries` и в `frontend/src/components/SearchPalette.tsx`. Импортом
их не свести — деревья разные, языки разные, — поэтому единственный канал сверки
это ЧТЕНИЕ ИСХОДНИКОВ текстом.

**Почему на это стоит тратить узел.** Разойдись числа — расхождение молчит и
выглядит дефектом СЕРВЕРА. Подними браузер свой порог до трёх, а сервер оставь
два: запрос из двух символов человек набирает, палитра его не отправляет, и
наружу это читается как «поиск не работает». Опусти браузер до одного: запрос
уходит, сервер отвечает пустой страницей той же формы, что и «ничего не
найдено», — и никто не узнает, что ответ был отказом по длине. Потолок группы
расходится тише: «Показать ещё» начинает добирать не ту порцию, и лента истории
листается рывками.

**Форма объявления зафиксирована требованием, а не пожеланием: число обязано
быть литералом в присваивании, а не вычисляться.** Иначе «одно объявление»
перестаёт быть проверяемым утверждением, а сверка снаружи становится
невозможной физически. То же требование несут узлы
``test_harness.py::test_the_budget_in_the_gate_matches_the_one_in_the_specification``
и ``test_chunker_version_agreement.py`` — форма унаследована у них целиком,
включая ``assert found`` как защиту от вакуумности: узел, не нашедший ни одного
объявления, обязан краснеть, а не радоваться пустому списку.

**Отвергнутый вариант — отдавать оба числа полем ``SystemVersion``.** Это правка
контракта поверхности ради двух чисел, которые меняются раз в фазу: снапшот
OpenAPI, перегенерация ``api-types.d.ts``, два поля, ничего не говорящих
человеку, и новая обязанность браузера ждать ответа сервера, чтобы узнать, стоит
ли вообще отправлять запрос. Узел дешевле и краснеет там же, где живёт
расхождение, — в дереве, а не в рантайме у пользователя.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from corecrm.app.queries.history_search import DEFAULT_LIMIT
from corecrm.app.queries.search import MIN_QUERY_LENGTH
from tests.conftest import BACKEND_ROOT

#: Корень репозитория: `frontend/` лежит рядом с `backend/`.
REPO_ROOT = BACKEND_ROOT.parent

#: Серверные объявления.
BACKEND_SEARCH = BACKEND_ROOT / "src" / "corecrm" / "app" / "queries" / "search.py"
BACKEND_HISTORY_SEARCH = BACKEND_ROOT / "src" / "corecrm" / "app" / "queries" / "history_search.py"

#: Браузерное объявление обоих чисел. Одно место на оба: они и в спецификации
#: живут одной строкой § Экран 11.
FRONTEND_PALETTE = REPO_ROOT / "frontend" / "src" / "components" / "SearchPalette.tsx"

#: Пропуск с НАЗВАННОЙ причиной для прогона вне репозитория (WR-17): сьют
#: бэкенда обязан работать и из установленного колеса, где `frontend/` рядом
#: нет. Молчаливый skip запрещён каноном «тихих заглушек нет»; `addopts = -ra`
#: печатает эту строку. В репозитории файл есть, поэтому пропуск не наступает.
needs_frontend = pytest.mark.skipif(
    not FRONTEND_PALETTE.is_file(),
    reason=f"{FRONTEND_PALETTE} отсутствует (прогон вне репозитория) — сверять не с чем",
)

#: Объявления-литералы. Форма зафиксирована: `ИМЯ: Final = ЧИСЛО` на сервере и
#: `const ИМЯ = ЧИСЛО` в браузере, и ничего кроме.
MIN_LENGTH_IN_BACKEND = re.compile(r"^MIN_QUERY_LENGTH:\s*Final\s*=\s*(\d+)$", re.MULTILINE)
HISTORY_PAGE_IN_BACKEND = re.compile(r"^DEFAULT_LIMIT:\s*Final\s*=\s*(\d+)$", re.MULTILINE)
MIN_LENGTH_IN_FRONTEND = re.compile(r"^const MIN_QUERY_LENGTH = (\d+)$", re.MULTILINE)
HISTORY_PAGE_IN_FRONTEND = re.compile(r"^const HISTORY_PAGE = (\d+)$", re.MULTILINE)


def _single(pattern: re.Pattern[str], path: Path, name: str) -> int:
    """Ровно одно объявление-литерал в файле. Ноль и два одинаково краснеют.

    Ноль — это вакуумность: переименование или вычисление константы прошло бы
    молча, и узел зеленел бы на отсутствующем объявлении. Два — это второй
    источник правды, то есть ровно тот дефект, который узел и стережёт.
    """
    found = pattern.findall(path.read_text("utf-8"))
    assert found, (
        f"в {path.name} нет объявления {name} литералом в присваивании — сверять не с чем. "
        "Число обязано быть литералом, а не вычисляться: иначе «одно объявление» "
        "перестаёт быть проверяемым утверждением."
    )
    assert len(found) == 1, f"объявлений {name} в {path.name}: {len(found)}, ожидалось одно"
    return int(found[0])


@needs_frontend
def test_the_minimum_query_length_is_the_same_number_in_both_trees() -> None:
    """`MIN_QUERY_LENGTH` сервера совпадает с объявлением палитры."""
    in_backend = _single(MIN_LENGTH_IN_BACKEND, BACKEND_SEARCH, "MIN_QUERY_LENGTH")
    in_frontend = _single(MIN_LENGTH_IN_FRONTEND, FRONTEND_PALETTE, "MIN_QUERY_LENGTH")

    # Регулярка не имеет права разойтись с тем, что исполняется: иначе узел
    # сверял бы две строки текста, ни одна из которых ничего не значит.
    assert in_backend == MIN_QUERY_LENGTH, (
        f"регулярка нашла {in_backend}, а модуль исполняет {MIN_QUERY_LENGTH} — "
        f"объявление в {BACKEND_SEARCH.name} перестало быть тем, что читает узел"
    )
    assert in_frontend == in_backend, (
        f"минимальная длина запроса разошлась: сервер {in_backend}, браузер {in_frontend}. "
        "Молчаливое расхождение выглядит дефектом сервера: либо палитра не "
        "отправляет запрос, который сервер принял бы, либо сервер отказывает по "
        "длине, а браузер показывает это как «ничего не найдено»."
    )


@needs_frontend
def test_the_history_page_size_is_the_same_number_in_both_trees() -> None:
    """Потолок группы «В истории» совпадает у сервера и у палитры."""
    in_backend = _single(HISTORY_PAGE_IN_BACKEND, BACKEND_HISTORY_SEARCH, "DEFAULT_LIMIT")
    in_frontend = _single(HISTORY_PAGE_IN_FRONTEND, FRONTEND_PALETTE, "HISTORY_PAGE")

    assert in_backend == DEFAULT_LIMIT, (
        f"регулярка нашла {in_backend}, а модуль исполняет {DEFAULT_LIMIT} — "
        f"объявление в {BACKEND_HISTORY_SEARCH.name} перестало быть тем, что читает узел"
    )
    assert in_frontend == in_backend, (
        f"размер страницы «В истории» разошёлся: сервер {in_backend}, браузер {in_frontend}. "
        "«Показать ещё» начнёт добирать не ту порцию, и лента будет листаться рывками."
    )


def test_the_agreement_node_refuses_a_file_without_the_declaration(tmp_path: Path) -> None:
    """Канарейка. Без неё «зелено» неотличимо от «узел ничего не ищет».

    Проверяются обе стороны защиты от вакуумности: отсутствие объявления
    краснеет с сообщением про то, что сверять не с чем, а второе объявление
    краснеет как второй источник правды. Узел согласия, зеленеющий на пустом
    списке, — это ровно тот гейт, который считается работающим и не работает.
    """
    empty = tmp_path / "SearchPalette.tsx"
    empty.write_text("const DEBOUNCE_MS = 200\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="сверять не с чем"):
        _single(MIN_LENGTH_IN_FRONTEND, empty, "MIN_QUERY_LENGTH")

    computed = tmp_path / "computed.tsx"
    computed.write_text("const MIN_QUERY_LENGTH = 1 + 1\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="сверять не с чем"):
        _single(MIN_LENGTH_IN_FRONTEND, computed, "MIN_QUERY_LENGTH")

    twice = tmp_path / "twice.tsx"
    twice.write_text("const MIN_QUERY_LENGTH = 2\nconst MIN_QUERY_LENGTH = 3\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="ожидалось одно"):
        _single(MIN_LENGTH_IN_FRONTEND, twice, "MIN_QUERY_LENGTH")
