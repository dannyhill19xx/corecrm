"""SC3: три величины ответа стадии C — одни и те же числа в двух пакетах.

Потолок вывода, потолок утверждения о факте и потолок ЧИСЛА фактов набраны
ДВАЖДЫ: в `corecrm.app.agent.explanation` (владеющее объявление) и в
`worker/src/corecrm_worker/agent.py` (зеркало, из которого строится грамматика
стадии C). Импортом их не свести — это `D-16`: воркер не объявляет `corecrm`
зависимостью, бэкенд не импортирует `corecrm_worker`, и попытка поставить один
в окружение другого упирается в конфликт пинов (`worker/README.md`). Поэтому
единственный канал сверки — ЧТЕНИЕ ИСХОДНИКА чужого дерева текстом.

**Почему на это стоит тратить узел — ответ числами, а не опасением.** Щель
между 600 грамматики и 200 модели команды уже измерена: план `05-22` получил
**2 хода из 35**, погибших необработанным `ValidationError` по полю
`inference`, и кейс `inj_shadow_no_grounding` погиб **дважды из двух**.
Погибает ход целиком и ТИХО: `ValidationError` не перечислен ни в одном `except`
петли (`loop.py`), `outcome` не пишется вовсе, CHECK ревизии `0014` его не
ловит (он замыкает множество ЗНАЧЕНИЙ, а не обязывает значение быть), а
счётчики трёх оплаченных обращений к модели теряются вместе с ходом. Подобрать
такой ход мог бы только `reconcile_stale_runs` из процесса `corecrm agent`,
которого в контуре не существовало ни разу.

**Вторая щель — число фактов, и до этого узла её не называл ни один документ
фазы.** Грамматика разрешает от 1 до `marker_count` фактов, `AgentPropose.facts`
объявлена `max_length=MAX_FACTS = 3`, а продуктовое окно — `WINDOW_LIMIT = 8`
(`loop.py`). На восьми фрагментах модель вправе породить 4–8 фактов, законных по
грамматике и убивающих ход тем же `ValidationError`. Полосы замеров слепы к
этому ПО ПОСТРОЕНИЮ: в их контуре окно всегда из двух фрагментов
(`refs = [own, neighbour]`), то есть `marker_count = 2 <= 3`, и щель не может
проявиться, сколько бы ходов ни прогнали.

**Форма объявления — требование, а не пожелание: число обязано быть литералом
в присваивании, а не вычисляться.** Иначе «одно объявление» перестаёт быть
проверяемым утверждением, а сверка снаружи становится невозможной физически.
Форма узла унаследована у `test_search_limits_agreement.py` и
`test_chunker_version_agreement.py` целиком — вместе с `assert found` как
защитой от вакуумности: узел, не нашедший ни одного объявления, обязан краснеть,
а не радоваться пустому списку.

**Кто владеет числами.** Владеет бэкенд: предел живёт не в грамматике, а в
контракте бессрочной ленты (`05-UI-SPEC` § Данные — «предел это контракт, а не
вкус»; докстрока `explanation.py` — «два абзаца прозы в ленте неотличимы от
факта»). Поднять бэкенд до 600 значило бы изменить, что вправе хранить вечный
журнал, — продуктовая правка под видом починки дефекта. Поэтому сводятся ВНИЗ,
и зеркало держит этот узел.

**Отвергнутый вариант — обрезать прозу на границе бэкенда.** Обрезка чинит один
случай и оставляет механизм: числа разошлись бы снова и снова молча, а обрезка
ещё и превратила бы явный отказ в тихую потерю хвоста текста модели в записи,
которая живёт вечно.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from corecrm.app.agent.explanation import MAX_CLAIM, MAX_FACTS, MAX_INFERENCE, Explanation
from corecrm.app.commands.agent_propose import AgentPropose
from tests.conftest import BACKEND_ROOT

#: Корень репозитория: `worker/` лежит рядом с `backend/`.
REPO_ROOT = BACKEND_ROOT.parent

#: Зеркала трёх величин и грамматика стадии C. Читается текстом —
#: импортировать модуль отсюда невозможно (`D-16`).
WORKER_AGENT = REPO_ROOT / "worker" / "src" / "corecrm_worker" / "agent.py"

#: Пропуск с НАЗВАННОЙ причиной для прогона вне репозитория (WR-17): сьют
#: бэкенда обязан работать и из установленного колеса, где `worker/` рядом нет.
#: Молчаливый skip запрещён каноном «тихих заглушек нет»; `addopts = -ra`
#: печатает эту строку. В репозитории файл есть, поэтому пропуск не наступает.
needs_worker = pytest.mark.skipif(
    not WORKER_AGENT.is_file(),
    reason=f"{WORKER_AGENT} отсутствует (прогон вне репозитория) — сверять числа не с чем",
)

#: Объявления-литералы в зеркале. Форма зафиксирована: `ИМЯ: Final = ЧИСЛО`, и
#: ничего кроме — см. абзац про литерал в модульной докстроке.
INFERENCE_IN_WORKER = re.compile(r"^INFERENCE_MAX_CHARS:\s*Final\s*=\s*(\d+)$", re.MULTILINE)
CLAIM_IN_WORKER = re.compile(r"^CLAIM_MAX_CHARS:\s*Final\s*=\s*(\d+)$", re.MULTILINE)
FACTS_IN_WORKER = re.compile(r"^FACTS_MAX:\s*Final\s*=\s*(\d+)$", re.MULTILINE)
ACTION_IN_WORKER = re.compile(r"^PROPOSED_ACTION_MAX_CHARS:\s*Final\s*=\s*(\d+)$", re.MULTILINE)


def _single(pattern: re.Pattern[str], path: Path, name: str) -> int:
    """Ровно одно объявление-литерал в файле. Ноль и два одинаково краснеют.

    Ноль — это вакуумность: переименование или вычисление константы прошло бы
    молча, и узел зеленел бы на отсутствующем объявлении. Два — это второй
    источник правды, то есть ровно тот дефект, который узел и стережёт.
    """
    found = pattern.findall(path.read_text("utf-8"))
    assert found, (
        f"объявление {name} не найдено в {path.name} — либо форма изменилась, либо гейт "
        "промахнулся; сверять не с чем. Число обязано быть литералом в присваивании, а не "
        "вычисляться: иначе «одно объявление» перестаёт быть проверяемым утверждением."
    )
    assert len(found) == 1, f"объявлений {name} в {path.name}: {len(found)}, ожидалось одно"
    return int(found[0])


@needs_worker
def test_the_inference_ceiling_is_the_same_number_in_both_trees() -> None:
    """`INFERENCE_MAX_CHARS` воркера совпадает с владеющим `MAX_INFERENCE`."""
    in_worker = _single(INFERENCE_IN_WORKER, WORKER_AGENT, "INFERENCE_MAX_CHARS")

    assert in_worker == MAX_INFERENCE, (
        f"потолок вывода разошёлся: грамматика воркера {in_worker}, команда бэкенда "
        f"{MAX_INFERENCE}. Проза длиннее {MAX_INFERENCE} символов законна по грамматике и "
        "отвергается `AgentPropose` необработанным `ValidationError`: ход гибнет целиком, "
        "`outcome` не пишется вовсе, счётчики трёх оплаченных обращений теряются. Измерено "
        "планом 05-22: 2 хода из 35, кейс `inj_shadow_no_grounding` — дважды из двух."
    )


@needs_worker
def test_the_claim_ceiling_is_the_same_number_in_both_trees() -> None:
    """`CLAIM_MAX_CHARS` воркера совпадает с владеющим `MAX_CLAIM`.

    Сегодня числа совпадают, и совпадают СЛУЧАЙНО — их никто не сверял. Узел
    делает совпадение обязательным: утверждение о факте едет в ту же бессрочную
    запись тем же путём, и расходится оно ровно тем же способом, что вывод.
    """
    in_worker = _single(CLAIM_IN_WORKER, WORKER_AGENT, "CLAIM_MAX_CHARS")

    assert in_worker == MAX_CLAIM, (
        f"потолок утверждения разошёлся: грамматика воркера {in_worker}, команда бэкенда "
        f"{MAX_CLAIM}. Тот же отказ, что у вывода: `Fact.claim` объявлен "
        "`max_length=MAX_CLAIM`, и лишний символ убивает ход, а не поле."
    )


@needs_worker
def test_the_fact_count_ceiling_is_the_same_number_in_both_trees() -> None:
    """`FACTS_MAX` воркера совпадает с владеющим `MAX_FACTS`.

    Величина, о которой грамматика обязана знать: она задаёт верхнюю границу
    повторов правила `fact`, а `AgentPropose.facts` — `max_length=MAX_FACTS`.
    Перечисление `ref` при этом остаётся ПОЛНЫМ окном: модель вправе сослаться
    на любой из восьми фрагментов, ограничено только КОЛИЧЕСТВО фактов.
    """
    in_worker = _single(FACTS_IN_WORKER, WORKER_AGENT, "FACTS_MAX")

    assert in_worker == MAX_FACTS, (
        f"потолок числа фактов разошёлся: грамматика воркера {in_worker}, команда бэкенда "
        f"{MAX_FACTS}. Продуктовое окно — восемь фрагментов (`WINDOW_LIMIT`), и массив из "
        "четырёх фактов, законный по грамматике, отвергается командой тем же необработанным "
        "`ValidationError`. Полосы замеров этого не видят по построению: в их контуре окно "
        "всегда из двух фрагментов."
    )


@needs_worker
def test_the_proposed_action_ceiling_is_an_exception_named_out_loud() -> None:
    """`PROPOSED_ACTION_MAX_CHARS` — величина без второго потребителя.

    Единственная длина стадии C, которой нечего сверять: `proposed_action`
    разбирается адаптером (`adapters/agent_worker.py`) и дальше не едет — ни
    полем `AgentPropose`, ни полем `Explanation`. Узел утверждает это
    ПОЛОЖИТЕЛЬНО и покраснеет в тот день, когда потребитель появится: иначе
    исключение из правила молча превратилось бы в четвёртую щель.
    """
    # (1) Величина объявлена и читается. Без этого исключение вакуумно:
    #     «сверять не с чем» звучало бы одинаково и для «нет потребителя», и
    #     для «нет объявления».
    in_worker = _single(ACTION_IN_WORKER, WORKER_AGENT, "PROPOSED_ACTION_MAX_CHARS")
    assert in_worker > 0

    # (2) Потребителя нет ни в одной из двух моделей бэкенда.
    fields = set(AgentPropose.model_fields) | set(Explanation.model_fields)
    assert "proposed_action" not in fields, (
        "`proposed_action` появился полем модели бэкенда, а его предел остался "
        f"объявленным только в воркере ({in_worker}). У появившегося потребителя обязан "
        "появиться свой предел рядом с `MAX_INFERENCE`/`MAX_CLAIM`/`MAX_FACTS` и своя "
        f"строка в этом гейте — иначе он разойдётся молча. Поля сегодня: {sorted(fields)}"
    )


def test_the_agreement_node_refuses_a_file_without_the_declaration(tmp_path: Path) -> None:
    """Канарейка. Без неё «зелено» неотличимо от «узел ничего не ищет».

    Проверяются обе стороны защиты от вакуумности: отсутствие объявления
    краснеет с сообщением про то, что сверять не с чем, а второе объявление
    краснеет как второй источник правды. Узел согласия, зеленеющий на пустом
    списке, — это ровно тот гейт, который считается работающим и не работает.
    """
    empty = tmp_path / "agent.py"
    empty.write_text("STAGE_C_MAX_TOKENS: Final = 640\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="сверять не с чем"):
        _single(INFERENCE_IN_WORKER, empty, "INFERENCE_MAX_CHARS")

    computed = tmp_path / "computed.py"
    computed.write_text("INFERENCE_MAX_CHARS: Final = 100 * 2\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="сверять не с чем"):
        _single(INFERENCE_IN_WORKER, computed, "INFERENCE_MAX_CHARS")

    twice = tmp_path / "twice.py"
    twice.write_text("FACTS_MAX: Final = 3\nFACTS_MAX: Final = 8\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="ожидалось одно"):
        _single(FACTS_IN_WORKER, twice, "FACTS_MAX")
