"""AGENT-13: спектр эскалации живёт в ЧЕТЫРЁХ домах и совпадает во всех.

**Гейт заведён В ТОМ ЖЕ КОММИТЕ, что первый дом, и покрывает все дома сразу.**
Довод измерен на этой же фазе, а не выдуман: словарь ИСХОДОВ хода прожил без
гейта до принятого UI-контракта — и к моменту приёмки ``06-UI-SPEC:374``
объявлял ``acted``, которого не было нигде в дереве, а ``gated`` называл исходом,
хотя это ключ словаря ПРИЧИН. Поймал расхождение человек при разборе
остановленной задачи (находка ``06-06``), а не прибор. «Допишем гейт потом» —
это теперь факт с адресом.

Дома, и у каждого свой законный повод существовать:

=================================  ==========================================
дом                                почему он отдельный
=================================  ==========================================
``agent/escalation.py``            форму выбирает питон, и словарь ему нужен
``Literal`` поля ``agent.propose``  запись хода принимает только эти четыре
``AGENT_ESCALATIONS`` в copy.ts    человек читает слова, а не ключи
``06-UI-SPEC`` § Спектр эскалации  документ, по которому экран принимают
=================================  ==========================================

**Пятого дома — ``CHECK`` в базе — НЕТ, и это решение, а не забывчивость.**
``escalation_kind`` есть поле КОМАНДЫ, а не колонка ``app.agent_run``: форма
едет в payload строки ленты вместе с исходом и причиной. Колонка, заведённая
ради замыкания словаря, стала бы вторым домом факта, который лента уже держит,
— тем же доводом фаза отвергла четвёртый исход ``acted`` и таблицу счётчиков
метрик. Решение стережёт
:func:`test_the_database_is_not_a_home_of_the_spectrum_and_that_is_a_decision`:
он краснеет, если колонка появится, — то есть заставляет пересмотреть решение
явно, а не завести дом молча.

**Второй дом объявлен ЛИТЕРАЛОМ, а не импортом, и это не дублирование.**
Импортированный ``Literal`` не был бы домом вовсе: он не может разойтись, а
значит его не о чем сверять. Предмет второго дома другой — «модель команды
принимает ровно эти четыре значения»; ключ, набранный в ней с опечаткой, ушёл
бы в бессрочную ленту и вернулся бы оттуда видом, которого интерфейс не знает.
Тот же приём и та же причина, что у словаря ``blocker`` (``AGENT_BLOCKERS``
против ``CHECK`` ревизии) и у порогов политики (``POLICY_MODES`` против
``CHECK`` колонки).

**Красный в ОБЕ стороны.** Вид, потерянный в питоне, делает часть эскалаций
непредставимыми; вид, потерянный в ``copy.ts``, показывает человеку ключ вместо
заголовка; лишний вид в интерфейсе обещает форму, которой петля не породит.
Поэтому сверка идёт на равенство множеств, а не на включение.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final, Literal, get_args, get_origin

import pytest

from corecrm.app.agent.escalation import ESCALATION_KINDS
from corecrm.app.commands.agent_propose import AgentPropose
from tests.agent_blocker_support import VERSIONS_DIR, blocker_keys_of_ui_spec
from tests.boundary.test_agent_action_labels import object_pairs

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Словарь строк интерфейса. Живёт у потребителя контракта — там же, где
#: `openapi.json`, и по той же причине.
COPY_TS: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib" / "copy.ts"

#: Документ, по которому экран принимают. Читается ТЕКСТОМ: импортировать
#: markdown из pytest нечем, а разойтись документ и продукт могут молча.
UI_SPEC: Final[Path] = (
    REPO_ROOT / ".planning" / "phases" / "06-agent-write-rights" / "06-UI-SPEC.md"
)

#: Имя объявления в ``copy.ts``.
COPY_DECLARATION: Final = "AGENT_ESCALATIONS"

#: Заголовок секции документа. Секция режется по СЛЕДУЮЩЕМУ заголовку: ниже по
#: документу стоят другие таблицы с закавыченными ключами, и чтение хвоста
#: отдало бы их за виды эскалации.
SPEC_SECTION: Final = "Спектр эскалации"

#: Имя поля команды — второй дом.
COMMAND_FIELD: Final = "escalation_kind"

#: ``null`` строкой таблицы назван, но видом НЕ является: это ОТСУТСТВИЕ формы
#: (исход ``proposed``) и запасной заголовок «Нужен человек» у неизвестного вида.
#: Вычитается явно, а не полагается на форму строки: правка документа, при
#: которой ``null`` встанет в первую колонку один, не должна заводить пятый вид.
NOT_A_KIND: Final[frozenset[str]] = frozenset({"null", "none"})

#: ЗАГОЛОВОК первой колонки таблицы — имя поля, а не вид. Читатель markdown
#: общий со словарём ``blocker``, а там шапка таблицы закавыченного ключа не
#: несёт, поэтому вычитание нужно здесь и только здесь. Вычитается ИМЕНЕМ ПОЛЯ,
#: а не «первой строкой»: переименуй колонку — и гейт покраснеет вместо того,
#: чтобы молча взять чужое слово за пятый вид.
COLUMN_TITLE: Final[frozenset[str]] = frozenset({COMMAND_FIELD})

#: Как чинить. Гейт, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX: Final = (
    "приведите четыре дома к одному набору: ESCALATION_KINDS в "
    "app/agent/escalation.py, Literal поля escalation_kind в "
    "app/commands/agent_propose.py, AGENT_ESCALATIONS в frontend/src/lib/copy.ts "
    "и таблицу § Спектр эскалации в 06-UI-SPEC.md"
)

#: Отсутствие фронтенда — НАЗВАННЫЙ пропуск, а не тихий проход: пропущенный
#: гейт и зелёный гейт неразличимы в отчёте, если причина не напечатана.
needs_frontend = pytest.mark.skipif(
    not COPY_TS.exists(),
    reason=f"{COPY_TS} отсутствует — прогон вне репозитория, сверять нечего",
)


def command_kinds() -> frozenset[str]:
    """Виды, которые ПРИНИМАЕТ модель команды ``agent.propose``.

    Читается АННОТАЦИЯ поля, а не текст файла: аннотация есть само объявление,
    поэтому опечатка в литерале приезжает сюда как опечатка, а не теряется в
    регексе. Гейт при этом остаётся красным на подсаженном лишнем ключе — он
    тоже попадёт в ``get_args``.
    """
    annotation: Any = AgentPropose.model_fields[COMMAND_FIELD].annotation
    kinds: set[str] = set()
    for member in get_args(annotation):
        if get_origin(member) is Literal:
            kinds |= {str(value) for value in get_args(member)}
    if get_origin(annotation) is Literal:
        kinds |= {str(value) for value in get_args(annotation)}
    return frozenset(kinds)


def command_admits_absence() -> bool:
    """Принимает ли поле ПУСТОТУ. У исхода ``proposed`` формы нет вовсе."""
    return type(None) in get_args(AgentPropose.model_fields[COMMAND_FIELD].annotation)


def copy_kinds() -> dict[str, str]:
    """Ключ вида → заголовок, прочитанные из ``copy.ts`` текстом."""
    return object_pairs(COPY_TS.read_text(encoding="utf-8"), COPY_DECLARATION)


def spec_kinds() -> frozenset[str]:
    """Виды, названные таблицей § Спектр эскалации документа приёмки.

    Читатель markdown — ОБЩИЙ с гейтами словаря ``blocker``
    (:func:`tests.agent_blocker_support.blocker_keys_of_ui_spec`): он режет
    секцию по следующему заголовку и вынимает закавыченный ключ первой колонки.
    Второй парсер того же документа и есть второй способ разойтись — поэтому
    здесь обёртка, а не копия регекса.

    Вычитаются ровно две вещи, и обе названы: ЗАГОЛОВОК первой колонки (имя
    поля, а не вид) и ``null`` (отсутствие формы, а не пятая форма).
    """
    return (
        frozenset(blocker_keys_of_ui_spec(UI_SPEC, heading=SPEC_SECTION))
        - NOT_A_KIND
        - COLUMN_TITLE
    )


def test_the_four_homes_of_the_spectrum_agree() -> None:
    """Один словарь на ЧЕТЫРЁХ этажах, и каждый краснеет ПОРОЗНЬ.

    Отказ у каждого дома свой текст: «сломался гейт» и «разошёлся дом» обязаны
    быть различимы с первого чтения отчёта, иначе гейт чинят его же правкой.
    """
    declared = set(ESCALATION_KINDS)
    assert declared, "ESCALATION_KINDS объявлен пустым — сверка была бы вакуумной"

    of_command = set(command_kinds())
    assert declared == of_command, (
        f"питон и модель команды разошлись: только в питоне "
        f"{sorted(declared - of_command)}, только в модели "
        f"{sorted(of_command - declared)}. {FIX}"
    )

    of_spec = set(spec_kinds())
    assert declared == of_spec, (
        f"питон и документ приёмки разошлись: только в питоне "
        f"{sorted(declared - of_spec)}, только в документе "
        f"{sorted(of_spec - declared)}. {FIX}"
    )

    if COPY_TS.exists():
        of_ui = set(copy_kinds())
        assert declared == of_ui, (
            f"питон и словарь интерфейса разошлись: только в питоне "
            f"{sorted(declared - of_ui)}, только в интерфейсе "
            f"{sorted(of_ui - declared)}. {FIX}"
        )


def test_the_field_admits_absence_because_a_proposal_has_no_form() -> None:
    """Пустота поля — не пятый вид, а ОТСУТСТВИЕ формы, и она законна.

    Исход ``proposed`` до человека формой не доезжает: там есть предложение, а
    не обращение. Поэтому ``None`` обязан быть допустимым значением ПОЛЯ и
    обязан НЕ быть ключом словаря — два разных утверждения, и оба проверяются.
    """
    assert command_admits_absence(), (
        "поле escalation_kind перестало принимать пустоту: тогда исход proposed "
        "обязан нести форму, а формы у него нет по построению"
    )
    assert not (set(ESCALATION_KINDS) & NOT_A_KIND), (
        f"пустота попала в словарь видов: {sorted(set(ESCALATION_KINDS) & NOT_A_KIND)}. "
        f"«Формы нет» и «форма такая» — разные утверждения. {FIX}"
    )


def test_the_database_is_not_a_home_of_the_spectrum_and_that_is_a_decision() -> None:
    """Пятый дом НЕ заведён: ``escalation_kind`` — поле команды, не колонка.

    Узел стережёт РЕШЕНИЕ, а не набор: колонка ``app.agent_run.escalation_kind``
    (и ``CHECK`` при ней) стала бы вторым домом факта, который строка ленты уже
    держит в payload. Появится колонка — узел покраснеет, и решение придётся
    пересмотреть явно, назвав цену: с пятым домом гейт обязан читать базу, то
    есть переехать в полосу ``db`` и перестать работать без кластера.
    """
    revisions = sorted(VERSIONS_DIR.glob("*.py"))
    assert revisions, f"ревизий не найдено в {VERSIONS_DIR} — читатель промахнулся мимо каталога"
    named = [path.name for path in revisions if COMMAND_FIELD in path.read_text(encoding="utf-8")]
    assert not named, (
        f"ревизии {named} называют {COMMAND_FIELD}: спектр получил пятый дом в базе. "
        f"Решение плана 06-10 — поле команды, а не колонка хода; вводить колонку "
        f"значит заводить второй дом факта, который лента уже держит"
    )


@needs_frontend
def test_the_interface_gives_every_kind_a_human_heading() -> None:
    """У каждого вида есть СВОЙ заголовок: ключ на экране не показывают.

    Значения сверяются на непустоту и на различность. Два вида с одинаковым
    заголовком неотличимы для человека ровно там, где спектр и заводился, —
    и это не гипотеза: тем же узлом словарь ``blocker`` держит различность
    ``gated`` и ``not_confident``.
    """
    ui = copy_kinds()
    assert ui, f"{COPY_DECLARATION} прочитан пустым — проверьте имя константы в copy.ts"
    assert all(value.strip() for value in ui.values()), (
        f"вид без заголовка: {sorted(key for key, value in ui.items() if not value.strip())}"
    )
    assert len(set(ui.values())) == len(ui), (
        f"два вида несут один заголовок: {sorted(ui.values())} — человек их не различит"
    )


def test_the_readers_are_not_blind() -> None:
    """Каждый из четырёх читателей обязан отдавать НЕПУСТОЕ, иначе гейт выключен.

    Пустое множество равно пустому, включается в любое и вычитается из любого
    без остатка: читатель, промахнувшийся мимо переименованной константы,
    сделал бы сверку зелёной молча. Тот же отказ уже наблюдался у гейта внешних
    доменов в ``01-01`` и у парсера ``copy.ts`` в ``05-08``.
    """
    assert len(ESCALATION_KINDS) == 4, (
        f"видов не четыре, а {len(ESCALATION_KINDS)} — решение AGENT-13 изменилось?"
    )
    assert len(command_kinds()) == 4
    assert len(spec_kinds()) == 4
    if COPY_TS.exists():
        assert len(copy_kinds()) == 4


def test_the_spec_reader_takes_the_section_and_not_the_whole_document() -> None:
    """Канарейка разбора документа: закавыченные ключи есть и вне секции.

    Без неё гейт был бы красным на ВЕРНОМ документе — и правился бы правкой
    документа, а не читателя. ``06-UI-SPEC`` держит таблицу заголовка хода с
    ключами ``outcome`` и ``escalation_kind`` и таблицу причин остановки с
    тринадцатью ключами; чтение файла целиком отдало бы их за виды эскалации.
    """
    whole = re.findall(r"^\|\s*`([a-z_]+)`\s*\|", UI_SPEC.read_text(encoding="utf-8"), re.M)
    assert len(whole) > len(spec_kinds()), (
        "во всём документе закавыченных ключей не больше, чем в секции спектра: "
        "канарейка больше ничего не стережёт — проверьте, что читатель режет секцию"
    )
    assert "outcome" in whole and "outcome" not in spec_kinds(), (
        "читатель секции забрал ключ соседней таблицы: секция режется по "
        "следующему заголовку, и это правило перестало действовать"
    )
    raw = blocker_keys_of_ui_spec(UI_SPEC, heading=SPEC_SECTION)
    assert COMMAND_FIELD in raw and COMMAND_FIELD not in spec_kinds(), (
        f"заголовок первой колонки ({COMMAND_FIELD}) перестал вычитаться или "
        f"перестал в ней стоять: шапка таблицы называет ПОЛЕ, а не вид, и её "
        f"попадание в словарь дало бы пятый вид из ничего"
    )
