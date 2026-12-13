"""AGENT-12: словарь ИСХОДОВ хода живёт в СЕМИ домах и совпадает во всех.

**Гейта у этого словаря не было ни одного — всю фазу, и цена уже уплачена.**
Фаза построила гейт по ШЕСТИ домам для словаря ПРИЧИН остановки (``blocker``,
план ``06-06``) и ноль для словаря ИСХОДОВ. Расхождение накопилось молча и
дожило до ПРИНЯТОГО UI-контракта: ``06-UI-SPEC:374`` объявлял
``acted | gated | escalated | nothing_to_do``, где ``proposed`` пропал,
``acted`` не существует нигде в дереве (``grep -rn acted`` по ``src``/``tests``/
``frontend`` → 0), а ``gated`` — ключ словаря ПРИЧИН ОСТАНОВКИ, который ровно
эта фаза отделяла от ``not_confident`` отдельной задачей. Поймал это не гейт, а
ЧЕЛОВЕК при разборе остановленной задачи. **Второй раз так не повезёт** — и это
единственная причина, по которой узел существует.

Гейт стоит в ``tests/boundary/``, потому что его предмет — согласие
поверхностей, а не поведение петли.

**Домов семь, и седьмой найден ЗАМЕРОМ.** План ``06-23`` назвал шесть и
потребовал пересчитать ``grep``'ом; пересчёт нашёл седьмой — ``Literal`` поля
``outcome`` команды ``agent.propose`` (``app/commands/agent_propose.py:123``),
объявляющий ДВА ключа из трёх самостоятельным литералом. Читатели всех семи
сведены в ``tests/agent_outcome_support.py`` — тем же приёмом и по той же
причине, что ``agent_blocker_support.py`` для словаря причин: семь способов
прочитать один словарь обязаны жить в одном месте и правиться вместе.

**Красный ПОРОЗНЬ и своим текстом.** Каждый дом даёт СВОЮ строку отказа: «гейт
сломался» и «разошёлся дом номер такой-то» обязаны быть различимы с первого
чтения отчёта, иначе гейт чинят его же правкой. Проба срывом по каждому дому и
в обеих формах порчи (лишний ключ · опечатка в литерале) — числа в
``06-23-SUMMARY.md``.
"""

from __future__ import annotations

from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.agent_outcome_support import (
    COPY_DECLARATION,
    COPY_TS,
    SUBSET_RULE,
    SUMMARY_SCHEMA,
    UI_SPEC_05,
    UI_SPEC_06,
    command_outcomes,
    copy_outcomes,
    database_outcomes,
    declared_non_keys,
    declared_outcome_keys,
    openapi_summary_outcomes,
    spec_outcomes,
    spec_row_outcomes,
    spec_row_text,
    summary_model_outcomes,
    summary_sql_outcomes,
)

#: Дом ``CHECK`` читается из БАЗЫ, поэтому весь файл требует кластера. Полоса —
#: быстрая (``db`` без ``slow``), как у ``test_db_guards`` и у гейта порогов
#: политики: расхождение словаря обязано краснеть в петле разработчика, а не на
#: приёмке.
pytestmark = [pytest.mark.db]

#: Как чинить. Гейт, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final = (
    "приведите семь домов к одному набору: CHECK колонки app.agent_run.outcome, "
    "Outcome/_RUN_OUTCOMES в app/agent/loop.py, AGENT_OUTCOMES в "
    "frontend/src/lib/copy.ts, таблицы § Данные в 05-UI-SPEC.md и 06-UI-SPEC.md, "
    "сводку ходов (app/queries/agent_runs.py + openapi.json) и Literal поля "
    "outcome команды agent.propose"
)

#: Отсутствие фронтенда — НАЗВАННЫЙ пропуск, а не тихий проход: пропущенный гейт
#: и зелёный гейт неразличимы в отчёте, если причина не напечатана.
needs_frontend = pytest.mark.skipif(
    not COPY_TS.exists(),
    reason=f"{COPY_TS} отсутствует — прогон вне репозитория, сверять нечего",
)


def test_the_database_and_the_enum_agree(db: psycopg.Connection[TupleRow]) -> None:
    """ДОМ 1 против ДОМА 2: ``CHECK`` и ``_RUN_OUTCOMES`` — одно множество.

    Сверка на РАВЕНСТВО, а не на включение, и красная в обе стороны: исход,
    потерянный в питоне, делает часть ходов незакрываемыми; исход, лишний в
    базе, обещает состояние, которого петля не порождает.
    """
    declared = declared_outcome_keys()
    stored = database_outcomes(db)
    assert declared == stored, (
        f"перечисление и база разошлись: только в питоне {sorted(declared - stored)}, "
        f"только в базе {sorted(stored - declared)}. {FIX}"
    )


def test_a_member_that_is_not_a_key_lives_in_no_home_at_all(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Исключение ``ALREADY_RAN`` — ЧАСТЬ гейта, а не оговорка к нему.

    ``Outcome`` имеет ЧЕТЫРЕ члена при ТРЁХ ключах базы: ``already_ran`` —
    свойство ДОСТАВКИ, а не хода, строки он не пишет, и в ``CHECK`` его нет
    намеренно. Список не-ключей читается ИЗ ОБЪЯВЛЕНИЯ (разность ``Outcome`` и
    ``_RUN_OUTCOMES``), а не зашит сюда — иначе первый же читатель «починит»
    расхождение, дописав ``already_ran`` в ограничение базы, и заведёт исход,
    которого не бывает.

    Проверяется не «``already_ran`` отсутствует в базе», а сильнее: не-ключ не
    имеет права появиться НИ В ОДНОМ доме. Дом, узнавший про член перечисления,
    который ход не закрывает, показал бы человеку состояние, которого нет.
    """
    non_keys = declared_non_keys()
    if not non_keys:
        pytest.skip(
            "все члены Outcome объявлены ключами (_RUN_OUTCOMES покрыл перечисление) — "
            "исключений не осталось, сверять нечего"
        )

    homes: dict[str, frozenset[str]] = {
        "CHECK базы": database_outcomes(db),
        "05-UI-SPEC": spec_outcomes(UI_SPEC_05),
        "06-UI-SPEC": spec_outcomes(UI_SPEC_06),
        "SQL сводки": summary_sql_outcomes(),
        "модель сводки": summary_model_outcomes(),
        "схема openapi.json": openapi_summary_outcomes(),
        "Literal команды agent.propose": command_outcomes(),
    }
    if COPY_TS.exists():
        homes[COPY_DECLARATION] = frozenset(copy_outcomes())

    leaked = {name: sorted(non_keys & keys) for name, keys in homes.items() if non_keys & keys}
    assert not leaked, (
        f"член перечисления, ходом НЕ закрывающий ход, объявлен домом словаря: {leaked}. "
        f"Не-ключи: {sorted(non_keys)} — они свойство ДОСТАВКИ, а не хода, строки не "
        f"пишут и в закрытом словаре их быть не может. Если решение изменилось, "
        f"перенесите член в _RUN_OUTCOMES, а не дописывайте его в дом. {FIX}"
    )


@needs_frontend
def test_the_interface_dictionary_has_the_same_keys(db: psycopg.Connection[TupleRow]) -> None:
    """ДОМ 3: ``AGENT_OUTCOMES`` в ``copy.ts`` — те же ключи, что в базе.

    Сверяется с БАЗОЙ, а не с питоном: интерфейс показывает то, что в базе
    лежит, и звено «база → экран» обязано быть замкнуто напрямую. Ключ, лишний
    в ``copy.ts``, обещает исход, которого база не примет; потерянный —
    показывает человеку машинное имя вместо слова.
    """
    ui = copy_outcomes()
    assert ui, f"{COPY_DECLARATION} прочитан пустым — проверьте имя константы в copy.ts"
    stored = database_outcomes(db)
    assert frozenset(ui) == stored, (
        f"интерфейс и база разошлись: только в интерфейсе {sorted(frozenset(ui) - stored)}, "
        f"только в базе {sorted(stored - frozenset(ui))}. {FIX}"
    )


@needs_frontend
def test_the_interface_gives_every_outcome_its_own_word() -> None:
    """У каждого исхода СВОЁ слово: ключ на экране не показывают.

    Два исхода с одинаковым словом неотличимы для человека ровно там, где
    журнал ходов и заводился, — тем же узлом словарь ``blocker`` держит
    различность ``gated`` и ``not_confident``.
    """
    ui = copy_outcomes()
    assert ui, f"{COPY_DECLARATION} прочитан пустым — проверьте имя константы в copy.ts"
    assert all(word.strip() for word in ui.values()), (
        f"исход без слова: {sorted(key for key, word in ui.items() if not word.strip())}. {FIX}"
    )
    assert len(set(ui.values())) == len(ui), (
        f"два исхода несут одно слово: {sorted(ui.values())} — человек их не различит"
    )


def test_the_acceptance_spec_of_this_phase_declares_the_full_set() -> None:
    """ДОМ 5: ``06-UI-SPEC`` § Данные объявляет ПОЛНЫЙ набор из трёх.

    Это тот самый дом, который прожил фазу разошедшимся в ОБЕ стороны и был
    исправлен человеком, а не прибором. Равенство, а не включение: документ
    приёмки фазы, которая исходы и заводила, обязан называть их все.
    """
    declared = declared_outcome_keys()
    of_spec = spec_outcomes(UI_SPEC_06)
    assert declared == of_spec, (
        f"питон и документ приёмки {UI_SPEC_06.name} разошлись: только в питоне "
        f"{sorted(declared - of_spec)}, только в документе {sorted(of_spec - declared)}. "
        f"Именно так выглядел acted/gated до правки координатора. {FIX}"
    )


def test_the_older_spec_declares_a_subset_and_the_narrowing_is_lawful() -> None:
    """ДОМ 4: ``05-UI-SPEC`` — ПОДМНОЖЕСТВО, и это законная форма дома.

    **Подмножество законно, лишний ключ — нет.** Документ фазы 5 описывает
    строку ЛЕНТЫ, а исход ``nothing_to_do`` строк ленты не порождает вовсе
    (правило :data:`SUBSET_RULE`). Поэтому здесь проверяется включение: ключ
    дома, отсутствующего в словаре, красный ВСЕГДА; ключ словаря, отсутствующий
    в доме-подмножестве, законен, потому что сужение ОБЪЯВЛЕНО.

    Сужение проверяется, а не принимается на слово: строка документа обязана
    называть правило, которым сужает. Дом, ставший уже без объявленной причины,
    — это молчащее расхождение, а не подмножество.
    """
    declared = declared_outcome_keys()
    of_spec = spec_outcomes(UI_SPEC_05)
    assert of_spec <= declared, (
        f"документ {UI_SPEC_05.name} называет исход, которого нет в словаре: "
        f"{sorted(of_spec - declared)}. Подмножество законно, ЛИШНИЙ ключ — нет. {FIX}"
    )
    assert of_spec, f"{UI_SPEC_05.name} перестал называть исходы вовсе. {FIX}"

    if declared - of_spec:
        assert SUBSET_RULE in spec_row_text(UI_SPEC_05), (
            f"документ {UI_SPEC_05.name} сужает словарь до {sorted(of_spec)}, но правила "
            f"{SUBSET_RULE}, которым сужение объявлено, в САМОЙ СТРОКЕ нет: сужение без "
            f"объявленной причины неотличимо от пропажи ключа. {FIX}"
        )
    assert spec_row_outcomes(UI_SPEC_05) >= of_spec, (
        "канареечный читатель строки увидел МЕНЬШЕ, чем читатель колонки типа: "
        "разбор поехал — колонки съехали или экранирование трубы изменилось"
    )


def test_the_command_literal_is_the_same_subset_as_the_older_spec() -> None:
    """ДОМ 7: ``Literal`` поля ``outcome`` команды ``agent.propose``.

    **Дом найден ЗАМЕРОМ, планом он назван не был.** Пересчёт ``grep``'ом по
    ``backend/src`` нашёл самостоятельное объявление ДВУХ ключей литералом
    (``agent_propose.py:123``). Оно ссылкой на :class:`Outcome` не является:
    ключ, набранный здесь с опечаткой, уехал бы в бессрочную ленту и вернулся
    бы оттуда исходом, которого интерфейс не знает.

    **Сужение то же, что у** ``05-UI-SPEC``, **и это проверяется.** Оба дома
    описывают строку ЛЕНТЫ и сужают по одному правилу — значит обязаны сужать
    ОДИНАКОВО. Без этой сверки подмножество было бы дырой: ключ, потерянный в
    доме-подмножестве, включение не нарушает и молчал бы.
    """
    declared = declared_outcome_keys()
    of_command = command_outcomes()
    assert of_command <= declared, (
        f"команда agent.propose принимает исход, которого нет в словаре: "
        f"{sorted(of_command - declared)}. Такая строка ленты не запишется вовсе — "
        f"CHECK базы отвергнет ход внутри finish(). {FIX}"
    )
    of_spec = spec_outcomes(UI_SPEC_05)
    assert of_command == of_spec, (
        f"два дома-подмножества сужают словарь ПО-РАЗНОМУ: команда принимает "
        f"{sorted(of_command)}, документ {UI_SPEC_05.name} называет {sorted(of_spec)}. "
        f"Сужают они по одному правилу ({SUBSET_RULE}: исход без строки ленты), значит "
        f"обязаны сужать одинаково. {FIX}"
    )


def test_the_runs_summary_counts_every_outcome_and_nothing_else() -> None:
    """ДОМ 6: сводка ходов — ТРИ поверхности, и каждая краснеет своей строкой.

    **Дом самостоятельный, а не следствие перечисления.** Литерал
    ``'nothing_to_do'`` внутри ``count(*) filter (…)`` не типизирован и не
    импортирован: он разойдётся со словарём МОЛЧА, и экран покажет «Ходов 128 ·
    Предложений 34 · Нужен человек 2 · Без предложения 0» — сумма перестанет
    сходиться, и расхождение прочтут как дефект данных.

    Поверхностей три, и они правятся РАЗНЫМИ действиями: литерал в SQL — руками,
    поле модели — руками, схема контракта — перегенерацией ``openapi.json``.
    Третье звено быстрой полосе невидимо и краснеет позже и не у того, кто его
    сломал, — поэтому оно здесь.
    """
    declared = declared_outcome_keys()

    of_sql = summary_sql_outcomes()
    assert declared == of_sql, (
        f"словарь и счётчики SQL сводки разошлись: только в словаре "
        f"{sorted(declared - of_sql)}, только в SQL {sorted(of_sql - declared)}. "
        f"Счётчик пропавшего исхода молча считал бы ноль. {FIX}"
    )

    of_model = summary_model_outcomes()
    assert declared == of_model, (
        f"словарь и поля модели {SUMMARY_SCHEMA} разошлись: только в словаре "
        f"{sorted(declared - of_model)}, только в модели {sorted(of_model - declared)}. "
        f"{FIX}"
    )

    of_contract = openapi_summary_outcomes()
    assert declared == of_contract, (
        f"словарь и схема {SUMMARY_SCHEMA} в openapi.json разошлись: только в словаре "
        f"{sorted(declared - of_contract)}, только в контракте "
        f"{sorted(of_contract - declared)}. Правишь схему API — перегенерируй "
        f"openapi.json И frontend/src/lib/api-types.d.ts. {FIX}"
    )


def test_the_spec_reader_takes_the_type_column_and_not_the_rationale() -> None:
    """Канарейка разбора документа: ДОВОД тоже полон ключей в тех же кавычках.

    Без неё гейт был бы красным на ВЕРНОМ документе — и правился бы правкой
    документа, а не читателя. Третья колонка строки ``outcome`` в
    ``06-UI-SPEC`` цитирует ОТМЕНЁННЫЙ набор ``'acted' | 'gated' | 'escalated' |
    'nothing_to_do'`` в тех же одинарных кавычках: читатель, берущий строку
    целиком, вернул бы пять ключей вместо трёх.

    Проверяется и вторая половина разбора — экранированная труба. ``\\|`` внутри
    ячейки есть разделитель ОБЪЕДИНЕНИЯ ТИПОВ, а не граница колонки; наивное
    деление по ``|`` отдало бы один ключ вместо трёх.
    """
    whole = spec_row_outcomes(UI_SPEC_06)
    typed = spec_outcomes(UI_SPEC_06)
    assert len(whole) > len(typed), (
        f"вся строка `outcome` документа {UI_SPEC_06.name} содержит не больше ключей "
        f"({sorted(whole)}), чем колонка типа ({sorted(typed)}): канарейка больше "
        f"ничего не стережёт — проверьте, что читатель берёт вторую колонку"
    )
    assert whole - typed, "довод строки перестал цитировать отменённый набор — канарейка пуста"
    assert len(typed) > 1, (
        f"колонка типа отдала один ключ ({sorted(typed)}): деление по трубе перестало "
        f"учитывать экранирование, и объединение типов разорвано на колонки"
    )


def test_the_readers_are_not_blind(db: psycopg.Connection[TupleRow]) -> None:
    """Каждый из семи читателей обязан отдавать НЕПУСТОЕ, иначе гейт выключен.

    Пустое множество равно пустому, включается в любое и вычитается из любого
    без остатка: читатель, промахнувшийся мимо переименованной константы, сделал
    бы сверку зелёной МОЛЧА. Тот же отказ уже наблюдался у гейта внешних доменов
    в ``01-01`` и у парсера ``copy.ts`` в ``05-08``.

    Числа выписаны явно: три ключа словаря и два у обоих подмножеств. Изменится
    решение — узел покраснеет и потребует его назвать, а не унаследовать.
    """
    assert len(declared_outcome_keys()) == 3, (
        f"исходов не три, а {len(declared_outcome_keys())} — решение AGENT-12 изменилось? "
        f"Четвёртый исход acted НЕ вводится (решение координатора фазы 6): «агент что-то "
        f"сделал» отвечается запросом к app.action_log по run_id"
    )
    assert len(database_outcomes(db)) == 3
    assert len(spec_outcomes(UI_SPEC_06)) == 3
    assert len(summary_sql_outcomes()) == 3
    assert len(summary_model_outcomes()) == 3
    assert len(openapi_summary_outcomes()) == 3
    assert len(spec_outcomes(UI_SPEC_05)) == 2
    assert len(command_outcomes()) == 2
    if COPY_TS.exists():
        assert len(copy_outcomes()) == 3
