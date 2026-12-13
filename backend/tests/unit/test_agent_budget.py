"""Шесть бюджетов хода: каждый исчерпаем, каждый называет себя ключом словаря.

**Почему полоса без БД, без сети и без ``sleep``.** Бюджет — это правило, а не
измерение: «три обращения», «пять команд», «пять минут» проверяются счётчиком и
часами, которые узел ПОДАЁТ. Полоса, спящая пять минут, проверяла бы терпение
прогона; полоса, берущая ``time.monotonic`` изнутри, вообще не имела бы способа
дойти до узла исчерпания времени.

**Шесть, а не пять.** ``REQUIREMENTS.md:116`` перечисляет ≤3 обращения к модели,
≤5 команд, один субъект, ≤5 минут, глубину ≤2 и **cooldown на сущность**.
Шестой терялся молча один раз — ``CONTEXT`` фазы, критерий 3 роадмапа и первая
редакция всех шестнадцати планов несли пять, при том что пять планов заявляли
AGENT-09 закрытым. Здесь он стоит наравне с остальными, и узел сверки словарей
краснеет ИМЕНЕМ ключа, а не строкой «одно из девяти не совпало».
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import MISSING
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.agent.budget import (
    AGENT_BLOCKERS,
    BUDGET_BLOCKERS,
    COOLDOWN_SECONDS,
    MAX_ACTIONS_PER_HOUR,
    MAX_COMMANDS,
    MAX_DEPTH,
    MAX_MODEL_CALLS,
    MAX_SUBJECTS,
    TIME_SECONDS,
    BudgetExhausted,
    RunBudget,
)
from tests.agent_blocker_support import (
    UI_SPEC_05,
    UI_SPEC_06,
    acting_blocker_declaration,
    blocker_keys_of_loop,
    blocker_keys_of_source,
    blocker_keys_of_ui_spec,
)

# Четвёртый дом словаря — ``AGENT_BLOCKERS`` в ``copy.ts`` — читается ТЕМ ЖЕ
# парсером, каким его читает гейт подписей: второй разбор одного файла и есть
# способ разойтись (тот же довод, по которому путь к ревизии здесь не объявлен).
# Импорт из ``tests.boundary`` в ``tests.unit`` не новшество: так же
# ``test_agent_policy_dictionary`` берёт ``object_pairs``. БД он не тянет.
from tests.boundary.test_agent_action_labels import COPY_TS, object_keys

BACKEND_ROOT: Final = Path(__file__).resolve().parents[1].parent

# Второе из трёх множеств узла сверки — CHECK ДЕЙСТВУЮЩЕЙ ревизии — читается
# общим читателем (`tests.agent_blocker_support`), а НЕ путём отсюда: словарь
# живёт в двух ревизиях, и путь, прибитый к первой, зеленел бы на устаревшем
# наборе с того дня, как вторая изменила действующий. Константы `MIGRATION`
# здесь поэтому нет — второй путь к тому же предмету и есть способ разойтись.

#: Якорь фазы. Его кортеж ``BLOCKERS`` объявлен «ровно те ключи, которые
#: переводит UI», то есть третье множество. Читается ИСХОДНИКОМ, а не импортом:
#: модуль якоря тянет psycopg и фикстуры БД, а этой полосе БД не нужна.
ANCHOR: Final = BACKEND_ROOT / "tests" / "integration" / "test_agent_run.py"


class FakeClock:
    """Монотонные часы, которыми управляет узел.

    Секунды двигаются вызовом :meth:`advance`, а не ожиданием: узел исчерпания
    времени обязан быть быстрым, иначе его перестанут запускать.
    """

    def __init__(self, start: float = 0.0) -> None:
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


def budget_with(clock: Callable[[], float]) -> RunBudget:
    """Бюджет с подставленными часами и всеми остальными умолчаниями."""
    return RunBudget(monotonic=clock)


# ---------------------------------------------------------------------------
# Шесть узлов исчерпания — по одному на бюджет
# ---------------------------------------------------------------------------


def test_the_fourth_call_to_the_model_exhausts_its_budget() -> None:
    """AGENT-09, бюджет 1: три обращения проходят, четвёртое — нет.

    Число обращений — то, чем детерминированный автомат отличается от
    свободного ReAct: цикл «думай-действуй» не имеет верхней границы по
    построению, а здесь она объявлена и исчерпаема.
    """
    budget = budget_with(FakeClock())
    for _ in range(MAX_MODEL_CALLS):
        budget.before_model()

    with pytest.raises(BudgetExhausted) as caught:
        budget.before_model()
    assert caught.value.which == "budget_model"
    assert budget.llm_calls == MAX_MODEL_CALLS


def test_the_sixth_command_exhausts_its_budget() -> None:
    """AGENT-09, бюджет 2: пять команд проходят, шестая — нет."""
    budget = budget_with(FakeClock())
    for _ in range(MAX_COMMANDS):
        budget.before_command()

    with pytest.raises(BudgetExhausted) as caught:
        budget.before_command()
    assert caught.value.which == "budget_commands"
    assert budget.commands_tried == MAX_COMMANDS


def test_a_second_different_subject_is_out_of_scope() -> None:
    """AGENT-09, бюджет 3: субъект ровно один, повтор того же — не второй.

    Пара «вид, идентификатор» берётся у ``Meta.subject`` команды — того самого
    объявления, которое реестр требует обязательным именно ради этого счёта.
    """
    budget = budget_with(FakeClock())
    budget.claim_subject("client", "11111111-1111-1111-1111-111111111111")
    budget.claim_subject("client", "11111111-1111-1111-1111-111111111111")

    with pytest.raises(BudgetExhausted) as caught:
        budget.claim_subject("client", "22222222-2222-2222-2222-222222222222")
    assert caught.value.which == "out_of_scope"


def test_a_second_subject_of_another_kind_is_out_of_scope_too() -> None:
    """Тот же идентификатор при другом ВИДЕ субъекта — другой субъект.

    Узел стоит отдельно, потому что реализация, сравнивающая только
    идентификатор, зелена на предыдущем узле и дефектна: `client` и
    `interaction` с совпавшим uuid — разные записи.
    """
    budget = budget_with(FakeClock())
    same = "11111111-1111-1111-1111-111111111111"
    budget.claim_subject("client", same)

    with pytest.raises(BudgetExhausted) as caught:
        budget.claim_subject("interaction", same)
    assert caught.value.which == "out_of_scope"


def test_time_runs_out_before_the_next_step() -> None:
    """AGENT-09, бюджет 4: пять минут монотонного времени, проверка ПЕРЕД шагом.

    Часы подставлены, ``sleep`` не вызывается: см. докстроку модуля.
    """
    clock = FakeClock()
    budget = budget_with(clock)
    clock.advance(TIME_SECONDS - 1)
    budget.before_step()

    clock.advance(1)
    with pytest.raises(BudgetExhausted) as caught:
        budget.before_step()
    assert caught.value.which == "budget_time"


def test_a_recent_finished_run_on_the_same_entity_is_a_cooldown() -> None:
    """AGENT-09, бюджет 6 — ВОССТАНОВЛЕННЫЙ: cooldown на сущность.

    Соседние механизмы его не покрывают, и это надо помнить: «один субъект»
    действует ВНУТРИ хода, а дедуп ключуется на ``trigger_event_id`` — серия из
    пяти писем одного клиента даёт пять РАЗНЫХ триггеров и пять законных ходов
    по одной карточке подряд.
    """
    budget = budget_with(FakeClock())
    now = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)

    budget.claim_cooldown(None, now=now)
    budget.claim_cooldown(now - timedelta(seconds=COOLDOWN_SECONDS + 1), now=now)

    with pytest.raises(BudgetExhausted) as caught:
        budget.claim_cooldown(now - timedelta(seconds=COOLDOWN_SECONDS - 1), now=now)
    assert caught.value.which == "cooldown"


def test_depth_beyond_the_limit_exhausts_its_budget() -> None:
    """AGENT-09, бюджет 5: глубина причинности ≤2.

    Правило живёт здесь, рядом с остальными пятью, а зовёт его консюмер
    (план 05-09): исчерпанная глубина означает «хода нет вовсе», а не ход с
    исходом. Два места для одного вида решения — начало расхождения.
    """
    budget = budget_with(FakeClock())
    for depth in range(MAX_DEPTH + 1):
        budget.claim_depth(depth)

    with pytest.raises(BudgetExhausted) as caught:
        budget.claim_depth(MAX_DEPTH + 1)
    assert caught.value.which == "depth"


# ---------------------------------------------------------------------------
# Замок словаря и сверка ТРЁХ множеств
# ---------------------------------------------------------------------------


def test_a_key_outside_the_dictionary_cannot_be_constructed() -> None:
    """Замок, а не соглашение: причина вне словаря не доезжает до БД.

    Иначе она доехала бы: колонка ``blocker`` ограничена CHECK'ом, то есть ход
    упал бы на записи ИСХОДА — там, где уже поздно, — а не на попытке назвать
    несуществующую причину.
    """
    with pytest.raises(ValueError, match="budget_model"):
        BudgetExhausted("crashed")


def test_the_budget_keys_are_a_subset_of_the_closed_dictionary() -> None:
    """Шесть бюджетов — подмножество ТРИНАДЦАТИ причин остановки.

    Семь ключей словаря бюджетами не являются (``unverified_fact``,
    ``model_down``, ``answer_unusable``, ``domain_rejected``, ``gated``,
    ``policy_denied``, ``not_confident``): ход останавливают, но не счётчиком —
    первый приходит от проверки ссылок, второй от недоступности канала, третий
    от ответа модели, не уложившегося в форму записи, а четыре последних — от
    отказа шины, обработчика или проверки обоснования. Узел держит обе половины
    — что бюджетов ровно шесть и что каждый из них словарь знает.
    """
    assert len(BUDGET_BLOCKERS) == 6
    assert set(BUDGET_BLOCKERS) <= set(AGENT_BLOCKERS)
    assert "cooldown" in BUDGET_BLOCKERS


def _keys_from_anchor() -> set[str]:
    """Кортеж ``BLOCKERS`` якоря фазы — «ровно те ключи, которые переводит UI»."""
    tree = ast.parse(ANCHOR.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "BLOCKERS" for target in node.targets
        ):
            return set(ast.literal_eval(node.value))
    raise AssertionError("в якоре фазы нет объявления BLOCKERS")


def test_six_declarations_of_the_closed_dictionary_agree() -> None:
    """Один словарь на ШЕСТИ этажах, и каждый краснеет ПОРОЗНЬ.

    Имя узла несёт число намеренно и менялось вместе с ним: до плана ``06-06``
    оно говорило «three», а домов было четыре — то есть имя гейта уже говорило
    неправду, и это ровно та находка, которую верификатор приносит следующей.

    Шесть домов, и у каждого свой законный повод существовать:

    1. ``budget.AGENT_BLOCKERS`` — питон порождает причины;
    2. ``CHECK`` ДЕЙСТВУЮЩЕЙ ревизии — база их принимает;
    3. кортеж ``BLOCKERS`` якоря фазы — сквозная полоса перебирает их поимённо;
    4. ``AGENT_BLOCKERS`` в ``copy.ts`` — человек читает слова, а не ключи;
    5. литералы ``Final`` в ``loop.py`` — САМОСТОЯТЕЛЬНОЕ объявление ЗНАЧЕНИЙ;
       узел задачи 2 сверяет число веток и число классов, но не значения, и
       ``"policy_denied "`` с лишним пробелом упал бы на ``CHECK`` базы в бою;
    6. таблицы «Причины остановки» ОБОИХ документов приёмки — ``05-UI-SPEC``
       держит девять прежних ключей, ``06-UI-SPEC`` четыре новых. Читать только
       новый значило бы завести асимметрию «новые ключи под гейтом, старые нет».

    Множества читаются ИСХОДНИКОМ: узел обязан работать без БД и без импорта
    модуля, тянущего psycopg. Что каждый ключ база ДЕЙСТВИТЕЛЬНО принимает,
    утверждает ``test_agent_run.py`` вставкой строки на живом Postgres — это
    другое утверждение и другой прогон.

    **База читается ДЕЙСТВУЮЩЕЙ ревизией, а не первой.** С ``0015`` словарь живёт
    в трёх ревизиях: ``0014`` объявила восемь ключей, ``0015`` девять, ``0018``
    тринадцать. Гейт, прибитый к ``0014``, с этого дня сверялся бы с устаревшим
    набором. Читатель — общий на все гейты словаря
    (:mod:`tests.agent_blocker_support`), и имя прочитанного файла печатается в
    отказе: «прочитано не то» и «разошлось» обязаны быть различимы.

    **Пятый дом сверяется ВКЛЮЧЕНИЕМ, остальные равенством, и это не
    послабление.** Петля объявляет подмножество: ключи бюджетов приезжают из
    ``BudgetExhausted``, а ``not_confident`` появится планом ``06-08``. Предмет
    пятого дома — «каждый литерал петли есть ключ словаря», и он ловит ровно
    тот случай, который остальные пять пропускают.
    """
    declared = set(AGENT_BLOCKERS)

    source, keys_of_database = acting_blocker_declaration()
    assert declared == keys_of_database, (
        f"словарь кода и CHECK действующей ревизии разошлись: только в коде "
        f"{sorted(declared - keys_of_database)}, только в базе "
        f"{sorted(keys_of_database - declared)}. Прочитано из {source.name}"
    )
    assert source.name == "0018_agent_run_blockers_phase6.py", (
        f"словарь причин прочитан из {source.name}: четыре ключа фазы 6 приехали "
        f"ревизией 0018, и гейт, читающий 0015, зелен на устаревшем наборе"
    )

    assert declared == _keys_from_anchor(), (
        f"словарь кода и кортеж якоря фазы разошлись: только в коде "
        f"{sorted(declared - _keys_from_anchor())}, только в якоре "
        f"{sorted(_keys_from_anchor() - declared)}"
    )

    ui = set(object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_BLOCKERS"))
    assert declared == ui, (
        f"словарь кода и AGENT_BLOCKERS интерфейса разошлись: только в коде "
        f"{sorted(declared - ui)}, только в интерфейсе {sorted(ui - declared)}"
    )

    literals = set(blocker_keys_of_loop())
    assert literals <= declared, (
        f"петля объявляет литералом причину, которой в словаре нет: "
        f"{sorted(literals - declared)}. Такой ключ доедет до CHECK базы в бою — "
        f"внутри finish(), то есть внутри места, которое ход и спасает"
    )

    of_05 = set(blocker_keys_of_ui_spec(UI_SPEC_05))
    of_06 = set(blocker_keys_of_ui_spec(UI_SPEC_06))
    assert of_05 & of_06 == set(), (
        f"один ключ назван ОБОИМИ документами приёмки: {sorted(of_05 & of_06)}. "
        f"У ключа один дом: 05-UI-SPEC держит прежние, 06-UI-SPEC — новые"
    )
    assert declared == of_05 | of_06, (
        f"словарь кода и документы приёмки разошлись: только в коде "
        f"{sorted(declared - (of_05 | of_06))}, только в документах "
        f"{sorted((of_05 | of_06) - declared)}"
    )

    assert len(AGENT_BLOCKERS) == 13, (
        f"ключей {len(AGENT_BLOCKERS)}, а решение плана 06-06 — тринадцать: девять "
        f"прежних плюс domain_rejected, gated, policy_denied и not_confident"
    )


def test_the_agreement_node_refuses_a_directory_without_the_declaration(
    tmp_path: Path,
) -> None:
    """Канарейка читателя: пустой каталог обязан краснеть, а не зеленеть.

    Без неё «зелено» неотличимо от «читатель ничего не нашёл»: пустое множество
    равно пустому, включается в любое и вычитается из любого без остатка — то
    есть ВСЕ ТРИ гейта словаря выключились бы молча, а не покраснели. Тот же
    отказ уже наблюдался у гейта внешних доменов в ``01-01`` и у парсера
    ``copy.ts`` в ``test_agent_action_labels.py``.

    Проверяются обе половины вакуумности: каталог без ревизий вовсе и ревизия,
    в которой перечень ключей перестал быть литералом.
    """
    with pytest.raises(AssertionError, match="сделал бы все гейты словаря зелёными"):
        acting_blocker_declaration(tmp_path)

    computed = tmp_path / "0099_computed.py"
    computed.write_text(
        'op.execute(f"check (blocker in ({_keys_sql(BLOCKERS)})")\n', encoding="utf-8"
    )
    with pytest.raises(AssertionError, match="сделал бы все гейты словаря зелёными"):
        acting_blocker_declaration(tmp_path)


def test_the_reader_takes_the_last_revision_and_ignores_the_rollback() -> None:
    """Действующее — то, что ставит ``upgrade``; ``downgrade`` возвращает ПРЕЖНЕЕ.

    Обе половины правила проверяются на подставных текстах, а не на дереве:
    ревизия, чей ``downgrade`` возвращает восемь ключей при девяти в ``upgrade``,
    — это ровно форма ``0015``, и читатель, забывший про разрез, вернул бы на ней
    набор ОТКАТА, оставаясь при этом внешне работающим.
    """
    revision = (
        "def upgrade() -> None:\n"
        "    op.execute(\"check (blocker in ('a','b','c'))\")\n"
        "\n"
        "def downgrade() -> None:\n"
        "    op.execute(\"check (blocker in ('a','b'))\")\n"
    )
    assert blocker_keys_of_source(revision) == {"a", "b", "c"}
    assert blocker_keys_of_source("ревизия про почтовые ящики\n") == frozenset()


def test_the_reader_of_the_loop_literals_is_not_blind(tmp_path: Path) -> None:
    """Канарейка ПЯТОГО дома: читатель обязан краснеть, а не отдавать пустое.

    Проверяются три свойства, и ни одно не выводится из остальных:

    * модуль без приватных констант остановки поднимает ``AssertionError`` —
      иначе включение «пустое ⊆ словарь» было бы тавтологией и гейт выключился
      бы молча;
    * ``NO_ACTION`` — публичная константа с голым ``Final`` — читателем НЕ
      берётся: это имя решения модели, а не ключ словаря, и его попадание в
      множество покрасило бы верное дерево;
    * константа, набранная с лишним пробелом, поднимает ``AssertionError``, а не
      выпадает из отбора. Это и есть тот случай, ради которого дом заведён:
      молчаливое выпадение оставило бы его невидимым до боя.
    """
    empty = tmp_path / "loop_without_blockers.py"
    empty.write_text("NO_ACTION: Final = 'no_action'\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="перестал бы стеречь пятый дом молча"):
        blocker_keys_of_loop(empty)

    good = tmp_path / "loop_ok.py"
    good.write_text(
        "NO_ACTION: Final = 'no_action'\n"
        "_OUT_OF_SCOPE: Final = 'out_of_scope'\n"
        "_FINISH_SQL: Final[LiteralString] = 'update app.agent_run set blocker = %s'\n",
        encoding="utf-8",
    )
    assert blocker_keys_of_loop(good) == {"out_of_scope"}

    spaced = tmp_path / "loop_spaced.py"
    spaced.write_text("_POLICY_DENIED: Final = 'policy_denied '\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="лишний пробел в литерале"):
        blocker_keys_of_loop(spaced)


def test_the_reader_of_the_acceptance_documents_is_not_blind(tmp_path: Path) -> None:
    """Канарейка ШЕСТОГО дома: секция режется по СЛЕДУЮЩЕМУ заголовку.

    Без разреза читатель забрал бы закавыченные ключи соседних таблиц
    (``outcome``, ``escalation_kind`` в ``06-UI-SPEC``) и покраснел бы на верном
    документе — то есть правился бы правкой документа, а не парсера.

    Отсутствие секции — ``AssertionError``, а не пустое множество: документ,
    в котором таблицу переименовали, обязан остановить прогон, а не выключить
    дом.
    """
    document = tmp_path / "XX-UI-SPEC.md"
    document.write_text(
        "### Причины остановки (закрытый словарь `blocker`)\n"
        "\n"
        "| Ключ | Строка |\n"
        "|---|---|\n"
        "| `alpha` | «Альфа» |\n"
        "| `beta` | «Бета» |\n"
        "\n"
        "### Ход и его исход\n"
        "\n"
        "| `gamma` | «Гамма» |\n",
        encoding="utf-8",
    )
    assert blocker_keys_of_ui_spec(document) == {"alpha", "beta"}

    silent = tmp_path / "YY-UI-SPEC.md"
    silent.write_text("### Ход и его исход\n\n| `gamma` | «Гамма» |\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="выключил бы шестой дом молча"):
        blocker_keys_of_ui_spec(silent)


def test_gated_and_not_confident_are_two_keys_and_not_one() -> None:
    """Тринадцатый ключ отделён от двенадцатого ПО ПРИЧИНЕ, а не по вкусу.

    ``gated`` — «политика тенанта сказала *спрашивает*»; ``not_confident`` —
    «полная автономия, но конъюнкция четырёх предикатов обоснования ложна»
    (план ``06-08``). Слитый ключ сделал бы ленту и метрику «Нужен человек»
    неразличимыми там, где человек обязан различать: «админ поставил порог» и
    «агент не был уверен» — разные разговоры и разные исправления.

    ``out_of_scope`` и ``answer_unusable`` были разведены ровно за это, и вся
    дисциплина закрытых словарей построена на различении ПРИЧИН.
    """
    assert {"gated", "not_confident"} <= set(AGENT_BLOCKERS)
    assert "not_confident" not in BUDGET_BLOCKERS
    assert "gated" not in BUDGET_BLOCKERS


# ---------------------------------------------------------------------------
# Ожидание слота считается в бюджет времени
# ---------------------------------------------------------------------------


def test_waiting_for_the_model_slot_brings_the_deadline_closer() -> None:
    """Занятый контур ПРИБЛИЖАЕТ исчерпание, а не обнуляет его.

    Слот модели один, и он может быть отдан вопросу человека (приоритет
    ``ask ≻ agent.run``). Реализация, перезапускающая отсчёт после каждого
    обращения, зелена на узле исчерпания времени и дефектна здесь: два
    обращения по 200 с укладываются в «300 с с последнего шага», но не в
    бюджет ХОДА.
    """
    clock = FakeClock()
    budget = budget_with(clock)

    budget.before_model()
    clock.advance(200)
    budget.after_model(200)

    budget.before_model()
    clock.advance(200)
    budget.after_model(200)

    assert budget.model_seconds == 400
    with pytest.raises(BudgetExhausted) as caught:
        budget.before_step()
    assert caught.value.which == "budget_time"


def test_the_model_call_checks_the_clock_before_it_spends_the_slot() -> None:
    """Обращение к модели — тоже шаг, и время проверяется ПЕРЕД ним.

    Иначе ход, исчерпавший пять минут, всё равно занял бы слот на ещё одно
    обращение по 8–70 с — за счёт вопроса человека, стоящего в той же очереди.
    """
    clock = FakeClock()
    budget = budget_with(clock)
    clock.advance(TIME_SECONDS)

    with pytest.raises(BudgetExhausted) as caught:
        budget.before_model()
    assert caught.value.which == "budget_time"
    assert budget.llm_calls == 0


def test_the_defaults_are_declared_constants_and_are_overridable() -> None:
    """Значения бюджетов — объявленные величины, а не литералы в теле методов.

    Вторая половина узла существеннее первой: полоса конструирует бюджет с
    СОБСТВЕННЫМ ``cooldown_seconds``, потому что узел, который нельзя прогнать
    дважды подряд по одному клиенту, проверял бы расписание агента, а не его
    поведение.
    """
    default = RunBudget()
    assert (
        default.model_calls,
        default.commands,
        default.subjects,
        default.time_seconds,
        default.cooldown_seconds,
        default.max_depth,
    ) == (MAX_MODEL_CALLS, MAX_COMMANDS, MAX_SUBJECTS, TIME_SECONDS, COOLDOWN_SECONDS, MAX_DEPTH)

    narrow = RunBudget(cooldown_seconds=1.0, monotonic=FakeClock())
    now = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)
    narrow.claim_cooldown(now - timedelta(seconds=2), now=now)


# ---------------------------------------------------------------------------
# Собственная идентичность хода: замкнутость множества вместо порядка заявок
# ---------------------------------------------------------------------------

#: Карточка и письмо ОДНОГО триггера — две РАЗНЫЕ записи разных таблиц
#: (``public.client`` и ``app.mail_message``) и два разных вида субъекта.
OWN_CLIENT: Final = ("client", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OWN_MAIL: Final = ("mail_message", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
FOREIGN_CLIENT: Final = ("client", "cccccccc-cccc-4ccc-8ccc-cccccccccccc")


def test_a_pair_of_the_turns_own_identity_passes() -> None:
    """Заявка на запись, приехавшую ТРИГГЕРОМ, бюджет субъекта не тратит."""
    budget = budget_with(FakeClock())
    budget.own_subject(*OWN_CLIENT)

    budget.claim_subject(*OWN_CLIENT)


def test_a_foreign_pair_is_refused_by_the_very_first_claim() -> None:
    """Ужесточение по существу: чужая пара падает ЕДИНСТВЕННОЙ заявкой.

    До собственной идентичности правило «один субъект» держалось ПОРЯДКОМ
    заявок: петля заявляла карточку хода первой, поэтому чужая проигрывала
    второй. Переставь строки — и правило исчезло бы молча. Здесь чужая пара
    первая и единственная, и она обязана быть отклонена.
    """
    budget = budget_with(FakeClock())
    budget.own_subject(*OWN_CLIENT)

    with pytest.raises(BudgetExhausted) as caught:
        budget.claim_subject(*FOREIGN_CLIENT)
    assert caught.value.which == "out_of_scope"


def test_two_pairs_of_the_own_identity_do_not_spend_the_subject_budget() -> None:
    """Ход ВПРАВЕ заявить две записи триггера — карточку и письмо.

    Это не «одна запись в двух идентичностях»: ``public.client`` и
    ``app.mail_message`` — разные строки разных таблиц, и субъекты команд у них
    разных видов (``client.add_note`` против ``triage.mark_noise``). Письмо
    принадлежит ходу потому, что один к одному связано со ВЗАИМОДЕЙСТВИЕМ
    триггера, а не потому, что оно «та же запись, что карточка».
    """
    budget = budget_with(FakeClock())
    budget.own_subject(*OWN_CLIENT)
    budget.own_subject(*OWN_MAIL)

    budget.claim_subject(*OWN_MAIL)
    budget.claim_subject(*OWN_CLIENT)
    budget.claim_subject(*OWN_MAIL)


def test_without_an_own_identity_the_old_counting_survives() -> None:
    """Бюджет, поднятый БЕЗ петли, остаётся осмысленным.

    ``own_subject`` зовёт только петля. Узел бюджета, который её не поднимает,
    обязан по-прежнему считать различные пары до порога ``subjects`` — иначе
    половина этой полосы стала бы проверять пустое множество.
    """
    budget = budget_with(FakeClock())
    budget.claim_subject(*OWN_CLIENT)
    budget.claim_subject(*OWN_CLIENT)

    with pytest.raises(BudgetExhausted) as caught:
        budget.claim_subject(*FOREIGN_CLIENT)
    assert caught.value.which == "out_of_scope"


def test_the_seventh_ceiling_is_not_a_seventh_run_budget() -> None:
    """Седьмой потолок стоит РЯДОМ с шестью и НЕ входит в них — оба факта сразу.

    **Он объявлен здесь, потому что он того же рода, что шесть.** Все шесть —
    константы модуля, ни одна не пер-тенантная; седьмой такой же, и Экран 20
    показывает все семь одной секцией «Режим», беря их из одного ответа. Решение
    координатора 2026-09-06 против двух других форм (колонка политики, ключ в
    ``rules``) записано в ``06-05-SUMMARY``: принятый UI-контракт рисует семь
    потолков ТОЛЬКО ДЛЯ ЧТЕНИЯ и без поля ввода, то есть ручки, ради которой
    стоило бы платить схемой, в дизайне нет.

    **И он НЕ бюджет ХОДА, а это разные вопросы.** Шесть ограничивают ОДИН ход
    (``RunBudget`` живёт ровно ход и умирает с ним); седьмой ограничивает
    ТЕНАНТА за окно времени и потому считается запросом к журналу, а не
    счётчиком объекта. Смешать их значило бы получить словарь, в котором
    ``budget_time`` и «действий в час» стоят рядом и означают несравнимое.

    Узел утверждает ТРИ вещи, и ни одна не выводится из остальных: словарь
    причин остановки по-прежнему шестиместный (шестой бюджет уже терялся молча —
    седьмой потолок не повод «прибраться» в закрытом словаре), у ``RunBudget``
    по-прежнему шесть полей, и потолок среди них не появился.
    """
    assert len(BUDGET_BLOCKERS) == 6, (
        "закрытый словарь причин остановки перестал быть шестиместным — "
        "седьмой потолок не бюджет хода и ключа в нём не заводит"
    )
    assert "actions_per_hour" not in AGENT_BLOCKERS
    assert "rate" not in AGENT_BLOCKERS

    # ЗАМЕРЕНО: полей у `RunBudget` тринадцать, а не шесть — пределы, счётчики и
    # часы вместе. Утверждать «полей шесть» значило бы утверждать неправду об
    # устройстве класса; предмет узла другой — что среди них НЕТ седьмого потолка.
    fields = RunBudget.__dataclass_fields__
    assert not [name for name in fields if "hour" in name or "rate" in name], (
        "потолок тенанта переехал в счётчик ХОДА: он живёт один ход и умрёт вместе "
        f"с ним, то есть перестанет быть потолком в единицу времени: {sorted(fields)}"
    )
    limits = {name for name, field in fields.items() if field.default is not MISSING}
    assert MAX_ACTIONS_PER_HOUR not in {fields[name].default for name in limits}, (
        "величина потолка стала умолчанием поля RunBudget — значит её можно "
        "переопределить на ход, а потолок в единицу времени переопределению на ход "
        "не подлежит по смыслу"
    )


def test_the_seventh_ceiling_is_a_positive_number_and_it_is_the_declared_one() -> None:
    """Величина объявлена числом и совпадает с принятым UI-документом.

    40 — из ``06-UI-SPEC`` («Действий в час — не больше {40}», секция «Режим»
    Экрана 20 и Stitch-промпт). Второе место жительства числа — сам экран, и
    правило ``05-14`` требует, чтобы он брал его из ответа API, а не из литерала
    разметки; здесь фиксируется первое место.
    """
    assert MAX_ACTIONS_PER_HOUR == 40
    assert MAX_ACTIONS_PER_HOUR > 0
