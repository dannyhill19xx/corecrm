"""«Высокая уверенность» — конъюнкция четырёх предикатов, и ни одного числа.

Полоса идёт **без БД, без модели и без шины** — и это не упрощение предмета, а
его определение. Предмет здесь — то, что уверенность агента ВЫРАЗИМА
проверяемыми утверждениями об обосновании, а не баллом; функция, которой для
вердикта нужна была бы модель, ровно этого свойства и не имела бы.

**Четыре узла «предикат ложен ПОРОЗНЬ» — несущие.** Конъюнкция, у которой один
конъюнкт недостижимо-истинен, неотличима от конъюнкции из трёх: она зелена на
снятом предикате и молчит об этом. Поэтому каждый проверяется отдельно, на
вводе, где ложен ровно он, и утверждается ИМЕННО ЕГО ключ в перечне
невыполненных.

**Числа в перечне нет и быть не может.** Длина перечня — свойство любой
коллекции, а не величина: узел ниже утверждает, что в отчёте нет ни одного
числового поля, потому что «сколько предикатов выполнено» — это скоринг под
другим именем, и появился бы он именно так.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.agent.confidence import (
    PREDICATES,
    STAGES_OF_ONE_CHOICE,
    ConfidenceReport,
    addressed_by_the_turn,
    chosen_in_one_call,
    confident,
    grounded,
    has_content,
)
from corecrm.app.agent.explanation import Fact

CLIENT: Final = "22222222-2222-2222-2222-222222222222"
OTHER_CLIENT: Final = "33333333-3333-3333-3333-333333333333"
MAIL: Final = "77777777-7777-7777-7777-777777777777"
SPAN: Final = uuid.UUID("66666666-6666-6666-6666-666666666666")

#: Собственная идентичность хода: обе записи приехали ТРИГГЕРОМ.
IDENTITY: Final = {"client": CLIENT, "mail_message": MAIL}

#: «Вид записи → имя аргумента» — то, что петля читает у ``Meta.subject``
#: реестра. Здесь подаётся литералом намеренно: предмет файла — ФУНКЦИЯ, и
#: реестр ей приезжает параметром, а не читается из глобали.
IDENTITY_FIELDS: Final = {"client": "client_id", "mail_message": "mail_message_id"}

#: Обоснование, разрешённое в существующий фрагмент. Один факт — не бедность
#: ввода: предикат утверждает НЕПУСТОТУ разрешённого перечня, а не его размер.
A_FACT: Final = (Fact(span_id=SPAN, claim="Клиент просит сдвинуть приёмку"),)

#: Аргументы команды после подстановки: идентификатор карточки — из хода,
#: содержание — от модели.
ARGUMENTS: Final = {"client_id": CLIENT, "fields": {"short_name": "Ромашка"}}

CONFIDENCE_SOURCE: Final[Path] = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "agent" / "confidence.py"
)

LOOP_SOURCE: Final[Path] = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "agent" / "loop.py"
)


def a_report(**overrides: Any) -> ConfidenceReport:
    """Вердикт на полном обосновании, с точечной подменой одной половины."""
    call: dict[str, Any] = {
        "arguments": dict(ARGUMENTS),
        "facts": A_FACT,
        "identity": dict(IDENTITY),
        "identity_fields": dict(IDENTITY_FIELDS),
        "choice_stages": STAGES_OF_ONE_CHOICE,
    }
    call.update(overrides)
    return confident(**call)


# ---------------------------------------------------------------------------
# Конъюнкция целиком
# ---------------------------------------------------------------------------


def test_a_grounded_substituted_and_filled_turn_is_confident() -> None:
    """Все четыре истинны — вердикт истинен, перечень пуст.

    Узел стоит первым, потому что три остальных доказывают ложность порознь: без
    достижимой ИСТИНЫ они были бы зелены и на функции, возвращающей «нет» всегда.
    """
    report = a_report()

    assert bool(report) is True, f"полное обоснование признано неуверенным: {report.unmet}"
    assert report.unmet == ()


def test_the_conjunction_names_all_four_predicates_when_none_of_them_holds() -> None:
    """Ложны все четыре — в перечне все четыре, а не первый попавшийся.

    Функция, останавливающаяся на первом ложном предикате, отвечает инженеру
    «почему», которое верно и неполно: починив названное, он получил бы тот же
    отказ с другим ключом, и так четыре раза.
    """
    report = a_report(
        arguments={"client_id": OTHER_CLIENT, "fields": {}},
        facts=(),
        choice_stages=STAGES_OF_ONE_CHOICE + 1,
    )

    assert set(report.unmet) == set(PREDICATES)
    assert report.unmet == PREDICATES, "порядок перечня обязан совпадать с порядком объявления"


def test_the_predicates_are_four_and_a_fifth_is_a_decision_not_a_commit() -> None:
    """Пятый предикат — решение с доводом, а не строка в кортеже.

    Узел не запрещает расширение, он делает его ЗАМЕТНЫМ: конъюнкция, в которую
    можно дописать конъюнкт мимо ревью, перестаёт быть определением «высокой
    уверенности» и становится накопителем проверок.
    """
    assert len(PREDICATES) == 4, f"предикатов стало {len(PREDICATES)}: {PREDICATES}"
    assert len(set(PREDICATES)) == 4, "ключи предикатов повторяются"


# ---------------------------------------------------------------------------
# Каждый предикат ложен ПОРОЗНЬ
# ---------------------------------------------------------------------------


def test_a_turn_without_a_single_resolved_fact_is_not_confident() -> None:
    """Предикат 1: обоснование, не сославшееся ни на один фрагмент.

    ``resolve_facts`` отклоняет ход, когда ссылка НЕ РАЗРЕШИЛАСЬ, но пустой
    перечень фактов она возвращает молча — модель вправе не сослаться ни на что.
    До этого предиката такой ход доходил до попытки команды: действие с внешним
    эффектом совершалось бы на обосновании, которое не проверяется ничем.
    """
    report = a_report(facts=())

    assert bool(report) is False
    assert report.unmet == (PREDICATES[0],)
    assert grounded(()) is False
    assert grounded(A_FACT) is True


def test_an_argument_naming_a_record_the_turn_never_saw_is_not_confident() -> None:
    """Предикат 2: адрес записи, названный МОДЕЛЬЮ, а не приехавший триггером.

    Случай живой, а не выдуманный: ``_substitute`` замещает только те имена,
    чей ВИД входит в идентичность хода, а ``_build`` сверяет вид СУБЪЕКТА.
    Команда с субъектом ``client`` и аргументом ``mail_message_id`` у триггера
    БЕЗ письма проходит обе проверки — и адресует письмо, которого ход не видел.
    """
    identity = {"client": CLIENT}
    arguments = {"client_id": CLIENT, "mail_message_id": MAIL, "fields": {"kpp": "770101001"}}

    report = a_report(arguments=arguments, identity=identity)

    assert bool(report) is False
    assert report.unmet == (PREDICATES[1],)
    assert addressed_by_the_turn(arguments, identity, IDENTITY_FIELDS) is False


def test_an_argument_naming_another_card_is_not_confident() -> None:
    """Тот же предикат, вторая его половина: чужая карточка вместо своей."""
    arguments = {"client_id": OTHER_CLIENT, "fields": {"kpp": "770101001"}}

    assert addressed_by_the_turn(arguments, IDENTITY, IDENTITY_FIELDS) is False
    assert addressed_by_the_turn(ARGUMENTS, IDENTITY, IDENTITY_FIELDS) is True


def test_a_command_with_empty_content_is_not_confident() -> None:
    """Предикат 3: «обновить поля» без полей.

    Замер, а не гипотеза: ``client.update_fields`` с пустым ``fields`` наблюдался
    6 ходов из 6 (добор ``05-22``) и 2 прогона из 2 (``05-20``).
    """
    arguments = {"client_id": CLIENT, "fields": {}}

    report = a_report(arguments=arguments)

    assert bool(report) is False
    assert report.unmet == (PREDICATES[2],)
    assert has_content(arguments, frozenset(IDENTITY_FIELDS.values())) is False


def test_a_choice_that_cost_more_than_one_call_is_not_confident() -> None:
    """Предикат 4: за выбор заплачено больше одного обращения к модели."""
    report = a_report(choice_stages=STAGES_OF_ONE_CHOICE + 1)

    assert bool(report) is False
    assert report.unmet == (PREDICATES[3],)
    assert chosen_in_one_call(STAGES_OF_ONE_CHOICE) is True
    assert chosen_in_one_call(STAGES_OF_ONE_CHOICE + 1) is False


def test_a_turn_that_never_asked_the_model_is_not_confident() -> None:
    """Ноль обращений — это не «дёшево выбрал», а «выбора не было».

    Вердикт «уверен» на таком ходе был бы вердиктом ни о чём: конъюнкция
    утверждает КАЧЕСТВО обоснования, а обоснования у хода, не спросившего
    модель, нет.
    """
    assert chosen_in_one_call(0) is False
    assert bool(a_report(choice_stages=0)) is False


# ---------------------------------------------------------------------------
# Содержание: что им является и что не является
# ---------------------------------------------------------------------------


def test_a_command_made_of_identifiers_alone_is_content_by_its_name() -> None:
    """``triage.mark_noise`` содержательна ИМЕНЕМ, и предикат её не отвергает.

    **Расхождение с буквой плана записано здесь, а не в чьей-то памяти.**
    ``06-08-PLAN`` определил предикат 3 положительно: «у команды есть хотя бы
    одно НЕ-идентификаторное поле с непустым значением». На сегодняшнем реестре
    такая формулировка отвергает ТРИ законные agent-поверхностные команды:
    ``triage.mark_noise`` и ``triage.reopen`` объявляют один аргумент —
    идентификатор письма, — а ``triage.attach`` в самой частой своей форме
    (привязать письмо к карточке без контакта) не несёт ни одного заполненного
    содержательного поля. Первую из них узел
    ``test_a_mail_subject_command_passes_the_budget_of_the_turn`` (план
    ``05-18``) утверждает доехавшей до попытки — то есть буква плана вернула бы
    дефект, который фаза 5 закрыла.

    Поэтому у предиката ДВЕ половины: названы содержательные поля — хотя бы одно
    непусто; не названо ни одного — команда сообщает ИМЕНЕМ.
    """
    assert has_content({"mail_message_id": MAIL}, frozenset(IDENTITY_FIELDS.values())) is True


def test_one_filled_field_is_content_even_when_a_neighbour_is_empty() -> None:
    """Проверяется НАБОР, а не каждое поле порознь — и это куплено замером.

    Прежняя редакция предиката читала правило как «ни одно поле не прислано
    пустым» и покрасила полный прогон:
    ``test_agent_run.py::test_the_escalation_handler_survives_an_empty_argument_
    of_its_own`` подаёт ``client.create`` с непустым ``legal_name`` и пустым
    ``short_name``. Такая команда СООБЩАЕТ, просто не всеми полями; пустая
    половина пары «подпись — значение» — предмет ``_labelled``, которая её
    отбрасывает, а не рубежа перед шиной.
    """
    identifiers = frozenset(IDENTITY_FIELDS.values())
    arguments = {"client_id": CLIENT, "legal_name": "ООО «Проба формы»", "short_name": ""}

    assert has_content(arguments, identifiers) is True
    assert bool(a_report(arguments=arguments)) is True


def test_whitespace_is_not_content() -> None:
    """«   » проходит ``min_length``, а человеку в ленте даёт пустую ячейку."""
    identifiers = frozenset(IDENTITY_FIELDS.values())

    assert has_content({"client_id": CLIENT, "body": "   "}, identifiers) is False
    assert has_content({"client_id": CLIENT, "body": "текст"}, identifiers) is True


def test_an_absent_optional_argument_is_not_an_empty_one() -> None:
    """``None`` означает «поле не названо», а не «названо пустым».

    Различение несущее: ``model_dump(exclude_unset=True)`` отдаёт только
    названное моделью, но необязательный аргумент модель вправе назвать
    ``null`` — и это то же самое «нечего сказать», а не пустое содержание.
    """
    identifiers = frozenset(IDENTITY_FIELDS.values())

    assert has_content({"client_id": CLIENT, "contact_id": None}, identifiers) is True
    assert has_content({"client_id": CLIENT, "action_args": []}, identifiers) is False


# ---------------------------------------------------------------------------
# Ни одного числа и ни одной зависимости
# ---------------------------------------------------------------------------


def test_the_report_carries_no_number_in_any_field() -> None:
    """В отчёте нет числовых полей — ни счётчика, ни доли, ни балла.

    «Сколько предикатов выполнено» — это скоринг под другим именем, и появился
    бы он именно здесь: одно поле рядом с перечнем, выглядящее как удобство.
    """
    report = a_report(facts=(), choice_stages=0)

    for name in ConfidenceReport.__dataclass_fields__:
        value = getattr(report, name)
        assert not isinstance(value, bool | int | float), (
            f"поле {name!r} отчёта несёт число {value!r}: перечень предикатов — "
            "это ключи, а их количество не является величиной"
        )
        assert all(isinstance(item, str) for item in value)


def test_the_verdict_needs_neither_the_database_nor_the_model_nor_the_bus() -> None:
    """Модуль не импортирует В РАНТАЙМЕ ничего, кроме стандартной библиотеки.

    Утверждается ИМПОРТ, а не намерение: функция, которой для вердикта нужен
    ``UnitOfWork``, проверяемой без БД не является, и заметить это по докстроке
    нельзя. Имя типа под ``TYPE_CHECKING`` при этом законно — оно не приезжает
    в процесс.
    """
    tree = ast.parse(CONFIDENCE_SOURCE.read_text(encoding="utf-8"))
    runtime: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            # Ветка `if TYPE_CHECKING:` в рантайме не исполняется.
            test = node.test
            if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
                continue
        if isinstance(node, ast.ImportFrom) and node.module:
            runtime.append(node.module)
        elif isinstance(node, ast.Import):
            runtime.extend(alias.name for alias in node.names)

    typed = {
        node.module
        for branch in ast.walk(tree)
        if isinstance(branch, ast.If)
        and isinstance(branch.test, ast.Name)
        and branch.test.id == "TYPE_CHECKING"
        for node in ast.walk(branch)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    leaked = [name for name in runtime if name.startswith("corecrm") and name not in typed]
    assert leaked == [], f"модуль уверенности тянет приложение в рантайм: {leaked}"


def test_the_cost_of_one_choice_matches_what_the_loop_actually_spends() -> None:
    """:data:`STAGES_OF_ONE_CHOICE` — зеркало ``_choose``, а не число из головы.

    Одно обращение к модели за выбором стоит ДВУХ списаний бюджета: стадия A
    (имя действия из enum) и стадия B (аргументы выбранного действия) едут одним
    вызовом порта. Разойдись константа с петлёй — предикат 4 стал бы ложен на
    каждом ходе (порог ниже цены) либо истинен на любом (порог выше двух
    обращений), и оба раза молча.
    """
    tree = ast.parse(LOOP_SOURCE.read_text(encoding="utf-8"))
    chooser = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef) and node.name == "_choose"
    ]
    assert chooser, "в петле нет функции _choose: зеркало читать не у чего"
    debits = [
        call
        for call in ast.walk(chooser[0])
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "before_model"
    ]
    assert len(debits) == STAGES_OF_ONE_CHOICE, (
        f"_choose списывает {len(debits)} стадий бюджета, а STAGES_OF_ONE_CHOICE "
        f"объявляет {STAGES_OF_ONE_CHOICE}"
    )


@pytest.mark.parametrize("stages", [1, STAGES_OF_ONE_CHOICE])
def test_a_cheaper_choice_is_not_punished(stages: int) -> None:
    """Порог — потолок, а не равенство: выбор дешевле объявленного законен."""
    assert chosen_in_one_call(stages) is True
