"""Реестр величин воркера: состав закрыт, объявления литеральны, не разъезжаются.

**Реестр держит ДВЕ фазы с плана ``09-04``** — восемь чисел фазы 2 и четыре
величины полосы ``stt`` фазы 9, — и счёт здесь разделён поимённо, а не поднят с
восьми до двенадцати. У половин разные дома истины: у первой — спецификация
(``02-VALIDATION.md § Числа фазы``), у второй — машиночитаемый замер
(``backend/tests/eval/stt_measurement.toml``, сверяет ``test_stt_numbers.py``).
Общий счёт скрыл бы, какая именно половина разъехалась.

Узел живёт в воркере, а не в бэкенде, потому что реестр лежит здесь: воркер —
единственный процесс, которому нужны сразу и бюджет контекста, и порог отказа, и
рабочая размерность. Сверку реестра со СПЕЦИФИКАЦИЕЙ фазы делает второй узел, в
бэкенде (``tests/unit/test_harness.py::test_the_numbers_match_the_specification``):
у него есть доступ к ``.planning/``, а у прогона воркера его может не быть.

**Почему форма «литерал в присваивании» проверяется текстом файла.** «Число
живёт в одном месте» — утверждение о ИСХОДНИКЕ, а не о значении в памяти.
Вычисленное значение (``768 * 4``, ``int(os.getenv(...))``) прошло бы любую
проверку по импортированному объекту и при этом сделало бы реестр непроверяемым
снаружи: узел бэкенда читает этот файл ТЕКСТОМ, потому что импортировать
``corecrm_worker`` он не может.
"""

from __future__ import annotations

import re
from pathlib import Path

from corecrm_worker import numbers
from corecrm_worker.embedder import WORKING_DIM

SOURCE = Path(numbers.__file__)

#: Та же форма, которую читает узел бэкенда. Регулярка объявлена в обоих местах
#: намеренно: единственная альтернатива — импортировать её из воркера в бэкенд, а
#: это ровно то, чего окружение не позволяет (D-16).
DECLARATION = re.compile(r"^([A-Z][A-Z0-9_]*): Final = (-?[0-9]+(?:\.[0-9]+)?)$", re.MULTILINE)

#: Объявление ОТСУТСТВУЮЩЕГО числа: ``ИМЯ: Final = None``.
#:
#: **Форма понадобилась плану ``09-04``, и завести её пришлось, а не обойти.**
#: ``UNRELIABLE_LOGPROB_FLOOR`` — это измеренное ОТСУТСТВИЕ величины
#: (``D-09-08``): замер ``09-03`` доказал дважды, что порога ненадёжного
#: фрагмента не существует. Выбросить его из реестра значило бы спрятать
#: находку; записать нулём — соврать («посчитали и вышло ноль»). Поэтому у
#: реестра появился второй вид записи, и он проверяется отдельно.
ABSENCE = re.compile(r"^([A-Z][A-Z0-9_]*): Final = None$", re.MULTILINE)

#: Восемь чисел фазы 2. Их дом истины — ``02-VALIDATION.md § Числа фазы``, и
#: сверку с ним делает узел бэкенда.
PHASE_TWO_NUMBERS = frozenset(
    {
        "CONTEXT_BUDGET_TOKENS",
        "MAX_ANSWER_TOKENS",
        "HISTORY_WINDOW_TURNS",
        "HISTORY_BUDGET_SHARE",
        "DENSE_ABSTAIN_FLOOR",
        "EMBEDDING_WORKING_DIM",
        "TTFT_PREFILL_TOKEN_BUDGET",
        "FTS_CANDIDATE_LIMIT",
    }
)

#: Четыре величины полосы ``stt``, заведённые планом ``09-04``. Дом истины у них
#: ДРУГОЙ — машиночитаемый замер ``backend/tests/eval/stt_measurement.toml``, —
#: и сверяет их с ним ``tests/test_stt_numbers.py``. Здесь проверяется ФОРМА
#: реестра, а не происхождение чисел.
PHASE_NINE_NUMBERS = frozenset(
    {
        "STT_INTRA_OP_THREADS",
        "STT_INTER_OP_THREADS",
        "STT_VAD_MAX_SPEECH_SECONDS",
        "UNRELIABLE_LOGPROB_FLOOR",
    }
)


def _declared() -> dict[str, str]:
    return dict(DECLARATION.findall(SOURCE.read_text("utf-8")))


def _absent() -> list[str]:
    return list(ABSENCE.findall(SOURCE.read_text("utf-8")))


def test_the_registry_holds_the_numbers_of_both_phases_and_nothing_else() -> None:
    """Восемь чисел фазы 2 и четыре величины фазы 9 — все перечислены поимённо.

    Список закрыт так же, как закрыт список символов движка
    (``engine_contract.ENGINE_SYMBOLS``): новое число — это решение, и оно
    обязано быть видно диффом этого узла, а не появиться из нового присваивания
    в чужой строке.

    **Реестр перестал быть реестром ОДНОЙ фазы планом ``09-04``, и счёт разделён
    поимённо, а не поднят с восьми до двенадцати.** Это различие несущее: у
    двух половин РАЗНЫЕ дома истины (спецификация фазы 2 против машиночитаемого
    замера фазы 9), и сверяют их разные узлы. Один общий счёт скрыл бы, какая
    именно половина разъехалась.
    """
    declared = _declared()
    absent = _absent()
    everything = set(declared) | set(absent)

    assert everything == PHASE_TWO_NUMBERS | PHASE_NINE_NUMBERS, sorted(everything)
    assert set(declared) & PHASE_TWO_NUMBERS == PHASE_TWO_NUMBERS, sorted(declared)
    assert len(PHASE_TWO_NUMBERS) == 8, sorted(PHASE_TWO_NUMBERS)
    assert everything == set(numbers.PHASE_NUMBERS), (
        "объявления в файле и карта PHASE_NUMBERS разошлись"
    )


def test_the_absence_of_a_number_is_declared_and_not_faked_with_a_zero() -> None:
    """Измеренное ОТСУТСТВИЕ величины записано ``None``, а не нулём и не пропуском.

    ``UNRELIABLE_LOGPROB_FLOOR`` — единственная такая запись сегодня, и она
    появилась не от лени: замер ``09-03`` ИЗМЕРИЛ, что порога ненадёжного
    фрагмента не существует (выборки на тишине нет вовсе; на паре «чистая речь
    против деградированной» разделимость 0.5018 при требовании 0.90). Ноль
    читался бы как «посчитали и вышло ноль», отсутствие имени — как «забыли
    завести»; ни то ни другое не есть находка, которую надо передать дальше.

    Узел стережёт ОБЕ стороны: что отсутствие объявлено этой формой и что оно
    доехало до карты реестра со значением ``None``.
    """
    absent = _absent()
    assert absent, "в реестре не осталось ни одной записи вида «ИМЯ: Final = None»"
    for name in absent:
        assert numbers.PHASE_NUMBERS[name] is None, (
            f"{name} объявлен None в тексте, а в карте лежит {numbers.PHASE_NUMBERS[name]!r}"
        )
        assert getattr(numbers, name) is None, name


def test_every_number_is_a_literal_and_declared_once() -> None:
    """Ни одно из объявлений не вычисляется и не повторено дважды.

    Вторая половина существенна: два присваивания одного имени в одном файле
    Python принимает молча, а реестр после этого утверждает не то, что читает
    продукт.
    """
    text = SOURCE.read_text("utf-8")
    for name in numbers.PHASE_NUMBERS:
        assignments = re.findall(rf"^{name}: Final = ", text, re.MULTILINE)
        assert len(assignments) == 1, f"{name}: присваиваний {len(assignments)}, ожидалось одно"

    declared = _declared()
    for name, raw in declared.items():
        value = getattr(numbers, name)
        assert float(raw) == float(value), f"{name}: в тексте {raw}, в объекте {value}"


def test_the_registry_map_reads_the_live_objects() -> None:
    """``PHASE_NUMBERS`` — карта имя → ЗНАЧЕНИЕ, а не вторая копия чисел.

    Без этого узла карта могла бы разъехаться со своими же константами, и оба
    узла выше остались бы зелёными: они сверяют текст с объектами, а карта — это
    третья сущность.
    """
    for name, value in numbers.PHASE_NUMBERS.items():
        assert value == getattr(numbers, name), name


def test_the_working_dimension_is_not_a_second_opinion() -> None:
    """Рабочая размерность в реестре и у эмбеддера — одно число.

    **Физических объявлений два, и это названо, а не спрятано.** У эмбеддера
    число стоит там, где им пользуются (``embedder.WORKING_DIM``, поставлено
    спайком S7); в реестре — потому что реестр обязан перечислить все восемь
    величин фазы, иначе он не реестр. Та же форма и та же причина, что у пары
    ``ACTIVE_CHUNKER_VERSION`` воркера и бэкенда: согласие держит УЗЕЛ, а не
    договорённость между файлами.
    """
    assert numbers.EMBEDDING_WORKING_DIM == WORKING_DIM


def test_the_shares_and_budgets_are_consistent_with_each_other() -> None:
    """Арифметика реестра сходится: доля истории оставляет место фактам.

    Смысл: ``D-40`` требует, чтобы окно диалога не выдавливало факты из
    контекста. Проверяется измеренным утверждением, а не вкусом — на корпусе
    сида спан стоит 46 токенов по медиане и 74 в максимуме (замер в контейнере,
    ``02-SPIKE-S-Q4.md``), то есть после вычета доли истории обязаны помещаться
    пять максимальных спанов с номерами.
    """
    facts = numbers.CONTEXT_BUDGET_TOKENS * (1.0 - numbers.HISTORY_BUDGET_SHARE)
    worst_top5 = 5 * (74 + 4)

    assert 0.0 < numbers.HISTORY_BUDGET_SHARE < 1.0
    assert facts >= worst_top5, (
        f"под факты остаётся {facts:.0f} токенов, а пять самых длинных "
        f"измеренных спанов стоят {worst_top5}"
    )

    per_turn = numbers.CONTEXT_BUDGET_TOKENS * numbers.HISTORY_BUDGET_SHARE
    per_turn /= numbers.HISTORY_WINDOW_TURNS
    assert per_turn >= 46, (
        f"на ход диалога приходится {per_turn:.0f} токенов — меньше медианного "
        f"спана (46), то есть окно не вмещает даже одного фрагмента смысла"
    )
    assert numbers.HISTORY_WINDOW_TURNS < 6, "D-40: окно диалога меньше шести ходов"


def test_the_ttft_budget_leaves_room_for_the_measured_worst_case() -> None:
    """Порог TTFT — В ТОКЕНАХ и выше измеренного потолка, но не втрое.

    ``D-23``: гейт машинно-независим. Порог, поставленный «с запасом на всякий
    случай», перестаёт ловить то, ради чего стоит, — тихий переезд бюджета в
    словную единицу (``D-14``), который на русском впускает втрое больше
    реальных токенов.
    """
    measured_worst_case = 1046  # 237 промпт + 19 лид + 768 бюджет + 14 вопрос + 8 склейка

    assert numbers.TTFT_PREFILL_TOKEN_BUDGET >= measured_worst_case
    assert numbers.TTFT_PREFILL_TOKEN_BUDGET < measured_worst_case * 1.5, (
        "порог настолько выше замера, что словный бюджет прошёл бы под ним"
    )


def test_the_abstain_floor_sits_inside_the_measured_gap() -> None:
    """Порог отказа — из ЗАМЕРА текущей конфигурации, а не из движкового дефолта.

    Числа — собственный прогон плана 02-14 на профиле ``large`` (6 якорных
    клиентов, 2058 спанов, 18 отвечаемых и 36 неотвечаемых вопросов), эмбеддер
    USER2-base БЕЗ промптов на 256: минимум dense top-1 отвечаемого **0.6963**,
    максимум неотвечаемого **0.5329**. Движковый дефолт 0.55 подбирался на другом
    корпусе и с другим эмбеддером — он попадает в наш разрыв краем и запаса не
    оставляет.
    """
    measured_max_unanswerable = 0.5329
    measured_min_answerable = 0.6963
    engine_default = 0.55

    assert measured_max_unanswerable < numbers.DENSE_ABSTAIN_FLOOR < measured_min_answerable
    assert numbers.DENSE_ABSTAIN_FLOOR != engine_default, (
        "взят движковый дефолт — D-24 запрещает это прямо"
    )
