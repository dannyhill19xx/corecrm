"""CLIENT-01 / D-07: ИНН, КПП и ОГРН проверяются по контрольной сумме.

Строка карты `01-VALIDATION.md`: «ИНН/КПП/ОГРН валидируются по контрольной
сумме» → `pytest tests/unit/test_ru_identifiers.py -x`.

**Почему эталонные значения взяты у Faker, а не выдуманы.** Сид фазы 1 будет
генерировать реквизиты именно им (`01-RESEARCH § Don't Hand-Roll`: своя
реализация даст сид, не проходящий собственную валидацию). Значения ниже
получены прогоном `Faker('ru_RU')` и вписаны литералами: если однажды наша
проверка и генератор сида разойдутся, разойдутся они здесь, а не в загрузке
двадцати тысяч строк.

**Почему испорченные значения — рядом с эталонными.** Валидатор, который всё
принимает, зелёный на любом наборе валидных значений. Каждый эталон испорчен
ровно в контрольном разряде: длина остаётся правильной, состав символов тоже,
и отличить такое значение от настоящего может только контрольная сумма.
"""

from __future__ import annotations

import uuid

import pytest

from corecrm.domain.client import (
    INVALID_TAX_ID,
    ClientCore,
    ClientInvariantError,
    is_tax_id_conflict,
)
from corecrm.domain.ids import UserId
from corecrm.domain.ru_identifiers import validate_inn, validate_kpp, validate_ogrn

# ---------------------------------------------------------------------------
# Эталонные значения Faker('ru_RU'), seed 20260808
# ---------------------------------------------------------------------------

#: ИНН юридического лица — 10 знаков, один контрольный разряд.
INN_10 = [
    "8270044290",
    "4587812803",
    "1804318405",
    "6427804011",
    "0560177032",
    "7611650252",
]

#: ИНН физлица/ИП — 12 знаков, два контрольных разряда.
INN_12 = [
    "460871400910",
    "539547897834",
    "499467315839",
    "381793535620",
    "567365999403",
    "921412109648",
]

#: ОГРН юридического лица — 13 знаков, контрольный разряд как остаток от 11.
OGRN_13 = [
    "1087073414801",
    "1083674517410",
    "5122475526608",
    "5121812945832",
    "1094319921299",
    "5028697413696",
]

#: ОГРНИП — 15 знаков, контрольный разряд как остаток от 13.
OGRN_15 = [
    "319363288858491",
    "323462858238359",
    "326588053935965",
    "306298745856450",
    "326761642909099",
    "320793901515720",
]

KPP_VALID = ["289143955", "063145660", "777301963", "178243071", "715843400", "596445356"]

NIL_UUID = UserId(uuid.UUID(int=0))


def _break_last_digit(value: str) -> str:
    """Сдвинуть последний разряд на единицу: длина и состав те же, сумма — нет."""
    return value[:-1] + str((int(value[-1]) + 1) % 10)


# ---------------------------------------------------------------------------
# ИНН
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", INN_10 + INN_12)
def test_a_reference_inn_passes(value: str) -> None:
    """Эталонные ИНН на 10 и 12 знаков принимаются."""
    assert validate_inn(value) is True


@pytest.mark.parametrize("value", INN_10 + INN_12)
def test_a_broken_check_digit_fails(value: str) -> None:
    """Тот же ИНН со сдвинутым контрольным разрядом отвергается.

    Это и есть разница между проверкой суммы и проверкой длины: строка остаётся
    десяти- или двенадцатизначной и целиком цифровой.
    """
    assert validate_inn(_break_last_digit(value)) is False


def test_the_second_check_digit_of_a_twelve_digit_inn_is_checked_too() -> None:
    """У 12-значного ИНН два контрольных разряда, и проверяются оба.

    Порча предпоследнего разряда ломает одиннадцатую контрольную сумму, оставляя
    двенадцатую верной: валидатор, считающий только последнюю, был бы зелёным.
    """
    original = INN_12[0]
    tampered = original[:10] + str((int(original[10]) + 1) % 10) + original[11]
    assert validate_inn(original) is True
    assert validate_inn(tampered) is False


@pytest.mark.parametrize(
    "value",
    ["0000000000", "000000000000", "00000000000000"],
)
def test_all_zeroes_are_rejected_even_though_the_checksum_agrees(value: str) -> None:
    """Строка из нулей проходит арифметику контрольной суммы и всё равно отвергается.

    0 % 11 % 10 == 0 — сумма «сходится» для любой длины. Это ровно тот случай,
    ради которого нужно явное правило: иначе поле «ИНН» принимает заполнитель,
    а карточка выглядит заполненной.
    """
    assert validate_inn(value) is False


@pytest.mark.parametrize(
    "value",
    ["", "770708389", "77070838931", "77070838934", "abcdefghij", "770708389 ", "7707-83893"],
)
def test_wrong_length_or_non_digits_are_rejected(value: str) -> None:
    """Допустимы ровно 10 и 12 знаков и ровно цифры."""
    assert validate_inn(value) is False


# ---------------------------------------------------------------------------
# ОГРН
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", OGRN_13 + OGRN_15)
def test_a_reference_ogrn_passes(value: str) -> None:
    """Эталонные ОГРН на 13 и 15 знаков принимаются."""
    assert validate_ogrn(value) is True


@pytest.mark.parametrize("value", OGRN_13 + OGRN_15)
def test_a_broken_ogrn_check_digit_fails(value: str) -> None:
    """Контрольный разряд ОГРН считается как остаток от деления, и он проверяется."""
    assert validate_ogrn(_break_last_digit(value)) is False


@pytest.mark.parametrize("value", ["", "0000000000000", "108707341480", "10870734148012", "x" * 13])
def test_an_ogrn_of_the_wrong_shape_is_rejected(value: str) -> None:
    """Длина ровно 13 или 15, состав — цифры, строка из нулей не принимается."""
    assert validate_ogrn(value) is False


def test_the_thirteen_and_fifteen_digit_ogrn_use_different_moduli() -> None:
    """13-значный считается по модулю 11, 15-значный — по модулю 13.

    Проверка через подмену: 13-значный эталон, дополненный до 15 знаков,
    контрольную сумму ОГРНИП не проходит. Валидатор с одним модулем на обе длины
    прошёл бы половину набора и выглядел бы рабочим.
    """
    thirteen = OGRN_13[0]
    assert validate_ogrn(thirteen) is True
    assert validate_ogrn(thirteen + "00") is False


# ---------------------------------------------------------------------------
# КПП
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", KPP_VALID)
def test_a_reference_kpp_passes(value: str) -> None:
    """Эталонные КПП принимаются."""
    assert validate_kpp(value) is True


def test_a_kpp_may_carry_latin_letters_in_the_reason_code() -> None:
    """Разряды 5–6 КПП — код причины постановки на учёт: цифры ИЛИ заглавная латиница.

    Иностранные организации получают буквенный код (``AB``), и валидатор,
    знающий только цифры, отверг бы настоящий КПП. Строчные буквы и кириллица
    при этом не принимаются: код нормализован ФНС.
    """
    assert validate_kpp("7707AB001") is True
    assert validate_kpp("7707ab001") is False
    assert validate_kpp("7707АБ001") is False


@pytest.mark.parametrize("value", ["", "77070100", "7707010011", "000000000", "7707 01001"])
def test_a_kpp_of_the_wrong_shape_is_rejected(value: str) -> None:
    """Ровно девять знаков формата NNNNPPNNN; строка из нулей не принимается."""
    assert validate_kpp(value) is False


# ---------------------------------------------------------------------------
# Инварианты клиента и нейтральный текст ошибки (T-01-07-01)
# ---------------------------------------------------------------------------


def test_a_client_with_valid_requisites_is_accepted() -> None:
    """Полный RU-набор проходит целиком."""
    core = ClientCore(
        legal_name="Общество с ограниченной ответственностью «Северный Стандарт»",
        short_name="Северный Стандарт",
        responsible_user_id=NIL_UUID,
        inn=INN_10[0],
        kpp=KPP_VALID[0],
        ogrn=OGRN_13[0],
    )
    assert core.inn == INN_10[0]


def test_requisites_may_be_absent_entirely() -> None:
    """Пустые ИНН/КПП/ОГРН допустимы: «либо пусты, либо валидны» (D-07)."""
    core = ClientCore(
        legal_name="ООО «Без реквизитов»",
        short_name="Без реквизитов",
        responsible_user_id=NIL_UUID,
    )
    assert core.inn is None


@pytest.mark.parametrize("field", ["legal_name", "short_name"])
def test_names_may_not_be_blank(field: str) -> None:
    """Юрлицо и короткое имя непусты. Короткое имя — хранимое поле, не CSS-обрезка."""
    values = {
        "legal_name": "ООО «Имя»",
        "short_name": "Имя",
        "responsible_user_id": NIL_UUID,
        field: "   ",
    }
    with pytest.raises(ClientInvariantError):
        ClientCore(**values)  # type: ignore[arg-type]


def test_a_bad_checksum_and_a_taken_inn_produce_the_same_text() -> None:
    """T-01-07-01. Оракула перечисления базы нет: обе причины дают один текст.

    «Клиент с таким ИНН уже существует» позволяет перечислить всю базу, не видя
    ни одной записи: уникальность проверяется НИЖЕ RLS, поэтому конфликт
    возникает и с невидимой строкой. Поэтому текст один и тот же — и с ошибкой
    контрольной суммы тоже, иначе различие двух текстов само становится оракулом.
    """
    with pytest.raises(ClientInvariantError) as failed:
        ClientCore(
            legal_name="ООО «Кривой ИНН»",
            short_name="Кривой ИНН",
            responsible_user_id=NIL_UUID,
            inn=_break_last_digit(INN_10[0]),
        )
    assert str(failed.value) == INVALID_TAX_ID
    assert is_tax_id_conflict("client_tenant_inn_uq") is True


def test_an_unrelated_constraint_is_not_reported_as_a_tax_id_problem() -> None:
    """Нарушение чужого ограничения не должно маскироваться под «проверьте ИНН».

    Иначе нейтральный текст превратился бы в «что-то пошло не так» — прямо
    запрещённую формулировку (UI-SPEC § Copywriting Contract).
    """
    assert is_tax_id_conflict("app_user_tenant_email_uq") is False
    assert is_tax_id_conflict(None) is False


def test_the_neutral_text_matches_the_string_shown_in_the_interface() -> None:
    """Копия строки во фронтенде — `INVALID_TAX_ID` в `frontend/src/lib/copy.ts`.

    Расхождение двух копий заметно только глазами и только в одном из двух
    случаев, то есть ровно тогда, когда различие снова становится оракулом.
    """
    assert INVALID_TAX_ID == "Проверьте ИНН — значение не подходит."
