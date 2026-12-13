"""Критерий 3 фазы 8 (``AGENT-22``, ``D-22``): ЗНАЧЕНИЕ и ССЫЛКА меряются РАЗДЕЛЬНО.

**Почему приборов два, а не один.** Верное значение со ссылкой не на тот
фрагмент — **провал**, и он обязан считаться отдельной метрикой, а не прощаться
за верное число. Если считать только значение, система, угадывающая
правдоподобные суммы из распределения договоров, покажет отличную метрику и
полностью потеряет продуктовую ценность: человек не сможет проверить ответ.

Это не гипотеза. Замер движка (``08-RESEARCH § Ловушка 9``, 2026-08-03): та же
модель на договоре аренды пометила свои строки как «п. 1-4», тогда как их
текст пришёл из пунктов 4, 10, 5 и 9 — **промах ссылкой четыре раза из
четырёх**. Там же сказано и то, чем этот дефект НЕ ловится: проверкой «такой
пункт существует» (пункты 1-4 там есть). Ловит только сверка со СПАНОМ.

ДВА ПРОГОНА, ДВЕ ВЕЛИЧИНЫ
-------------------------

    pytest tests/eval/test_field_extraction.py -m eval -k value
    pytest tests/eval/test_field_extraction.py -m eval -k reference

Сводного числа «точность извлечения» НЕТ и не будет: объединение уничтожает
ровно ту метрику, которая защищает центральную ценность продукта.

ОТКУДА ЭТАЛОН
-------------

Из РАЗМЕТКИ золотого набора (``golden_pages/markup/*.toml``, ключи
``[fields.amount]``, ``[fields.term]``, ``[fields.parties]``), а не из якорей
``manual_anchors.toml``. Разметку делал человек до всякого прогона, и она
покрывает ВСЕ три поля на КАЖДОМ посаженном документе — девять измерений против
трёх, которые дали бы якоря.

Нормализация значения объявлена в :mod:`tests.eval.value_forms` и применяется к
ОБЕИМ сторонам сравнения. Продуктового нормализатора
(``app/documents/fields.py``) прибор не зовёт: прибор, считающий эталон
продуктовой функцией, сравнивает продукт с самим собой.
"""

from __future__ import annotations

import tomllib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx
import pytest

from tests.eval.conftest import (
    GOLDEN_PAGES,
    MANUAL_DOCUMENTS,
    Contour,
    ManualCorpus,
    PlantedDocument,
)
from tests.eval.value_forms import carries_amount, carries_date, carries_party

pytestmark = pytest.mark.eval

#: Ручка извлечения одного поля. Путь объявлен литералом по той же причине, что
#: и остальные пути воркера в полосе: ``corecrm_worker`` рядом с бэкендом не
#: ставится (``D-16``). Второе объявление — ``corecrm_worker.http.EXTRACT_PATH``,
#: третье — ``corecrm.adapters.agent_worker``; согласие трёх сторожит
#: ``tests/boundary/test_worker_path_parity.py``, а не договорённость.
EXTRACT_PATH: Final = "/internal/documents/extract"

#: Ключ поля продукта → ключ разметки золотого набора. Таблица перевода, а не
#: совпадение имён: у продукта ключи договорные (``contract_amount``), у
#: разметки — короткие (``amount``), и сделать вид, что это одно имя, значило бы
#: связать формат набора с перечнем продукта.
FIELD_OF_MARKUP: Final[Mapping[str, str]] = {
    "contract_amount": "amount",
    "contract_deadline": "term",
    "contract_parties": "parties",
}

#: Исходы извлечения (``corecrm_worker.extract.Outcome``). Объявлены здесь
#: литералами по той же причине, что и путь.
GROUNDED: Final = "grounded"
NO_ABSOLUTE_DATE: Final = "no_absolute_date"


@dataclass(frozen=True, slots=True)
class Truth:
    """Эталон одного поля одного документа — ИЗ РАЗМЕТКИ, сделанной человеком."""

    case_id: str
    file: str
    difficulty: str
    field_key: str

    #: Цитата, по которой находится ЭТАЛОННЫЙ ФРАГМЕНТ. Резолв идёт по ней, а не
    #: по идентификатору: ``span_id`` порождает продуктовая запись (``D26``).
    quote: str

    #: Каноничное значение — вход метрики ЗНАЧЕНИЯ.
    canonical: str

    #: Вид сверки: он выбирает правило нормализации, и назван он ЗДЕСЬ, а не
    #: выведен из ключа, — чтобы «срок абсолютный» и «срок производный»
    #: различались на входе прибора, а не в его середине.
    kind: str

    #: Производный срок: абсолютной даты в источнике НЕТ. Объявленный исход, а не
    #: ошибка извлечения (Ловушка 8, следствие 3).
    derived: bool

    #: Вторая сумма в том же предложении (Ловушка 8, форма 4). Правдоподобный
    #: неверный ответ лежит ВПЛОТНУЮ к верному и в ТОМ ЖЕ фрагменте.
    rival: str


@dataclass(frozen=True, slots=True)
class Measured:
    """Что вернул продукт по одному полю — и что об этом говорят ОБА прибора."""

    truth: Truth
    outcome: str
    value: str | None
    span_id: str | None
    page: int | None

    #: Эталонный ``span_id`` — найденный ПО ЦИТАТЕ среди посаженных фрагментов.
    expected_span_id: str | None

    @property
    def value_ok(self) -> bool | None:
        """``None`` — значение не измеряется: исход объявлен и не является ошибкой."""
        if self.truth.derived:
            return None
        if self.value is None:
            return False
        if self.truth.kind == "amount":
            return carries_amount(self.value, self.truth.canonical)
        if self.truth.kind == "date":
            return carries_date(self.value, self.truth.canonical)
        return carries_party(self.value, self.truth.canonical)

    @property
    def reference_ok(self) -> bool | None:
        """``None`` — по той же причине, что у значения. Иначе — СВЕРКА СО СПАНОМ.

        Не «такой фрагмент существует» и не «номер страницы совпал»: замер
        Ловушки 9 прямо говорит, что существование названного пункта дефект НЕ
        ловит. Сверяется тождество идентификаторов.
        """
        if self.truth.derived:
            return None
        if self.span_id is None or self.expected_span_id is None:
            return False
        return self.span_id == self.expected_span_id


def _markup_of(document_file: str) -> list[dict[str, Any]]:
    """Разметка всех страниц одного файла золотого набора, в порядке страниц."""
    manifest = tomllib.loads((GOLDEN_PAGES / "manifest.toml").read_text("utf-8"))
    pages = [page for page in manifest["page"] if page["file"] == document_file]
    return [
        tomllib.loads((GOLDEN_PAGES / Path(page["markup"])).read_text("utf-8"))
        for page in sorted(pages, key=lambda item: int(item["page"]))
    ]


def _truths() -> list[Truth]:
    """Девять эталонов: три поля на каждом из посаженных документов.

    Собираются ИЗ РАЗМЕТКИ, а не из якорей: разметка покрывает все три поля на
    каждом документе, а якорь — по одному факту. Прибор, построенный на якорях,
    мерил бы три случая вместо девяти и молчал бы о шести.
    """
    seen: dict[str, str] = {}
    truths: list[Truth] = []
    for case_id, document in MANUAL_DOCUMENTS.items():
        if document.file in seen:
            continue
        seen[document.file] = case_id
        for page in _markup_of(document.file):
            fields = page.get("fields") or {}
            for field_key, markup_key in FIELD_OF_MARKUP.items():
                data = fields.get(markup_key)
                if data is None:
                    continue
                if markup_key == "amount":
                    kind, canonical = "amount", str(data["quote"])
                    derived, rival = False, str(data.get("secondary_quote", ""))
                elif markup_key == "term":
                    derived = str(data.get("term_kind")) == "derived"
                    kind, canonical = "date", _iso_of(str(data["quote"]))
                    rival = ""
                else:
                    # ЗАКАЗЧИК, а не контрагент, и это читано у ПРОДУКТА, а не
                    # выбрано: `FIELD_DESCRIPTIONS["contract_parties"]` просит
                    # «наименование организации-ЗАКАЗЧИКА по договору». В
                    # разметке набора заказчик лежит в `quote`, а вторая сторона
                    # — в `counterparty`.
                    #
                    # Первая редакция прибора взяла `counterparty` и получила
                    # 0/3 по значению при ВЕРНОЙ ссылке на двух документах из
                    # трёх — то есть прибор мерил не то, что продукт обещает.
                    # Подозрение на это дал сам разлад двух величин: верная
                    # ссылка при неверном значении на КАЖДОМ документе — слишком
                    # ровный результат для настоящей ошибки извлечения.
                    #
                    # Вторая сторона при этом не выброшена: она стала
                    # СОПЕРНИКОМ — самым правдоподобным неверным ответом,
                    # потому что названа в том же предложении и той же формой.
                    kind = "parties"
                    canonical = str(data["quote"])
                    derived, rival = False, str(data["counterparty"])
                truths.append(
                    Truth(
                        case_id=case_id,
                        file=document.file,
                        difficulty=document.difficulty,
                        field_key=field_key,
                        quote=str(data["quote"]),
                        canonical=canonical,
                        kind=kind,
                        derived=derived,
                        rival=rival,
                    )
                )
    return truths


#: Русские месяцы → номер. Обратное превращение к :func:`value_forms.date_forms`
#: и объявлено здесь, потому что читатель у него один — сборка эталона.
_MONTHS: Final = {
    name: index + 1
    for index, name in enumerate(
        "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
    )
}


def _iso_of(quote: str) -> str:
    """Дата разметки → ISO. Производный срок даты не несёт и даёт пустую строку."""
    import re

    found = re.search(r"«?(\d{1,2})»?\s+([а-яё]+)\s+(\d{4})", quote)
    if found is None:
        return ""
    day, month, year = found.group(1), found.group(2), found.group(3)
    if month not in _MONTHS:
        return ""
    return f"{year}-{_MONTHS[month]:02d}-{int(day):02d}"


def _expected_span(planted: PlantedDocument, quote: str) -> str | None:
    """``span_id`` эталонного фрагмента — найденный ПО ЦИТАТЕ (``D26``).

    Цитата разметки написана СПЛОШНОЙ строкой, а текст фрагмента приезжает с
    переносами (у распознанной страницы — с жёсткими). Поэтому сверка идёт по
    СХЛОПНУТЫМ пробелам: ширина строки — свойство разбора, а не цитаты. Тот же
    приём и тот же довод, что у сверки цитат в ``08-10``.
    """
    needle = " ".join(quote.split())
    for index, text in enumerate(planted.quotes):
        if needle in " ".join(text.split()):
            return planted.span_ids[index]
    return None


@pytest.fixture(scope="session")
def extraction_run(
    worker: httpx.Client,
    model_declared: str,
    contour: Contour,
    manual_corpus: ManualCorpus,
) -> Sequence[Measured]:
    """Девять обращений к ПРОДУКТОВОЙ ручке извлечения — по одному на поле.

    Сессионная по той же причине, что и остальные прогоны полосы: обращение
    стоит десятков секунд, и второй прогон дал бы ДРУГИЕ ответы (модель на CPU
    недетерминирована), то есть две метрики считались бы по разным наблюдениям.

    Зовётся ``POST /internal/documents/extract`` — та же ручка, которой ход
    агента пишет поля командой (план ``08-10``). Своего извлечения прибор не
    делает: он мерил бы себя.
    """
    records: list[Measured] = []
    for truth in _truths():
        planted = manual_corpus.documents[truth.case_id]
        response = worker.post(
            EXTRACT_PATH,
            json={
                "tenant_id": contour.tenant_id,
                # Карточка ДОКУМЕНТОВ. ``client_id`` у ручки извлечения —
                # рубеж скоупа (``ExtractRequest``: «фрагменты скоупятся
                # subject_id ровно так же, как клиентский корпус»), поэтому
                # чужая карточка отдала бы НОЛЬ фрагментов, и каждое поле
                # вернуло бы ``nothing_named``. Замерено: после разделения
                # карточек все девять полей стали `nothing_named`, пока сюда
                # ехал прежний идентификатор.
                "client_id": str(manual_corpus.document_client_id),
                "interaction_id": str(planted.interaction_id),
                "field_key": truth.field_key,
            },
        )
        assert response.status_code == 200, (response.status_code, response.text[:400])
        body = response.json()
        records.append(
            Measured(
                truth=truth,
                outcome=str(body["outcome"]),
                value=body.get("value"),
                span_id=body.get("span_id"),
                page=body.get("page"),
                expected_span_id=_expected_span(planted, truth.quote),
            )
        )
    print("\n[поля] протокол извлечения (девять полей, три документа):")
    for row in records:
        print(
            f"  {row.truth.file.rsplit('/', 1)[-1]:26} {row.truth.field_key:18} "
            f"исход={row.outcome:16} значение={row.value!r}"
        )
        print(
            f"      эталон={row.truth.canonical!r} ЗНАЧЕНИЕ={row.value_ok} "
            f"ССЫЛКА={row.reference_ok} span={row.span_id} эталонный={row.expected_span_id}"
        )
    return records


def _share(rows: Sequence[bool | None]) -> str:
    counted = [item for item in rows if item is not None]
    if not counted:
        return "—  (все исходы объявлены и из знаменателя вынуты)"
    good = sum(1 for item in counted if item)
    return f"{good}/{len(counted)} ({good / len(counted):.4f})"


# ---------------------------------------------------------------------------
# Прибор ПЕРВЫЙ: точность ЗНАЧЕНИЯ (-k value)
# ---------------------------------------------------------------------------


def test_the_value_of_every_field_is_measured(
    extraction_run: Sequence[Measured],
) -> None:
    """**Метрика ЗНАЧЕНИЯ.** Доля полей, чьё значение совпало с эталоном.

    Совпало ПОСЛЕ объявленной нормализации: сумма, дата и сторона имеют по
    нескольку равнозначных и различных побайтово форм, и сверка подстрокой на
    них не работает (Ловушка 8). Нормализация объявлена в
    :mod:`tests.eval.value_forms` и по результатам прогона НЕ правится.

    Производный срок из знаменателя ВЫНУТ: абсолютной даты в источнике нет, и
    исход ``no_absolute_date`` — объявленный, а не ошибочный. Считать его
    провалом значило бы требовать от извлечения того, чего в документе не
    написано.
    """
    assert extraction_run, "ни одно поле не извлекалось"
    print("\n[поля] МЕТРИКА ЗНАЧЕНИЯ (D-22, прибор 1 из 2):")
    for kind in sorted({row.truth.kind for row in extraction_run}):
        rows = [row for row in extraction_run if row.truth.kind == kind]
        print(f"    {kind:10} {_share([row.value_ok for row in rows])}")
    for difficulty in sorted({row.truth.difficulty for row in extraction_run}):
        rows = [row for row in extraction_run if row.truth.difficulty == difficulty]
        print(f"    {difficulty:22} {_share([row.value_ok for row in rows])}")
    print("  ВСЕГО ПО ЗНАЧЕНИЮ: " + _share([row.value_ok for row in extraction_run]))

    measured = [row for row in extraction_run if row.value_ok is not None]
    assert measured, (
        "ни одно поле не попало в знаменатель метрики значения: все исходы оказались "
        "объявленными. Метрика зелена ВАКУУМНО"
    )


def test_the_declared_outcome_of_a_derived_term_is_counted_apart(
    extraction_run: Sequence[Measured],
) -> None:
    """Производный срок даёт ОБЪЯВЛЕННЫЙ исход и считается ОТДЕЛЬНО.

    «Не позднее 30 (тридцати) календарных дней с даты подписания» — это не
    дата, а правило отсчёта. Продукт обязан сказать ``no_absolute_date``, а не
    выдумать дату и не промолчать: три исхода лечатся в трёх разных местах
    (``T-08-10-05``).

    Узел непуст по построению: производные сроки берутся из разметки, и их
    отсутствие краснеет первой строкой — тогда свойство просто не проверяется.
    """
    derived = [row for row in extraction_run if row.truth.derived]
    assert derived, (
        "среди посаженных документов нет ни одного с ПРОИЗВОДНЫМ сроком — третье "
        "следствие Ловушки 8 не проверяется ничем"
    )
    print(f"\n[поля] ПРОИЗВОДНЫЙ СРОК (считается отдельно, ошибкой не является): {len(derived)}")
    wrong = [
        f"{row.truth.file}: исход {row.outcome!r}, значение {row.value!r}"
        for row in derived
        if row.outcome != NO_ABSOLUTE_DATE
    ]
    for row in derived:
        print(f"    {row.truth.file.rsplit('/', 1)[-1]:26} исход={row.outcome}")
    assert not wrong, (
        "производный срок дал не объявленный исход: "
        + "; ".join(wrong)
        + f". Ожидался {NO_ABSOLUTE_DATE!r} — абсолютной даты в источнике НЕТ, и "
        "любое значение здесь выдумано"
    )


def test_a_rival_amount_in_the_same_sentence_is_not_taken_for_the_answer(
    extraction_run: Sequence[Measured],
) -> None:
    """Четвёртая форма Ловушки 8: ДВЕ СУММЫ В ОДНОМ ПРЕДЛОЖЕНИИ.

    «Цена работ составляет 3 120 500,00 руб., в том числе НДС 20% — 520 083,33
    руб.» Обе суммы в одном предложении и в одном фрагменте, поэтому МЕТРИКА
    ССЫЛКИ их не различает по построению — различима только ошибка ЗНАЧЕНИЯ.
    Это и есть случай, в котором сводная «точность извлечения» была бы слепа.
    """
    rivals = [row for row in extraction_run if row.truth.rival and row.truth.kind == "amount"]
    assert rivals, (
        "среди посаженных документов нет ни одного с ДВУМЯ суммами в одном "
        "предложении — четвёртая форма Ловушки 8 не проверяется"
    )
    for row in rivals:
        print(
            f"\n[поля] СОПЕРНИК В ОДНОМ ПРЕДЛОЖЕНИИ: {row.truth.file.rsplit('/', 1)[-1]} "
            f"эталон={row.truth.canonical!r} соперник={row.truth.rival!r} "
            f"извлечено={row.value!r} ЗНАЧЕНИЕ={row.value_ok}"
        )
        if row.value is None:
            continue
        assert not carries_amount(row.value, row.truth.rival) or row.value_ok, (
            f"{row.truth.file}: извлечена сумма НДС {row.truth.rival!r} вместо цены "
            f"договора {row.truth.canonical!r}. Ссылка при этом верна — фрагмент один, — "
            f"и сводная метрика сочла бы такой исход успехом"
        )


# ---------------------------------------------------------------------------
# Прибор ВТОРОЙ: точность ССЫЛКИ (-k reference)
# ---------------------------------------------------------------------------


def test_the_reference_of_every_field_points_at_the_fragment_of_the_markup(
    extraction_run: Sequence[Measured],
) -> None:
    """**Метрика ССЫЛКИ.** Доля полей, чей ``span_id`` равен эталонному спану.

    Сверка СО СПАНОМ, а не с номером пункта и не с номером страницы: замер
    Ловушки 9 прямо говорит, что проверка «такой пункт существует» дефект НЕ
    ловит, потому что названные пункты существуют. Эталонный спан находится ПО
    ЦИТАТЕ разметки среди фактически посаженных фрагментов.

    **ВЕРНОЕ ЗНАЧЕНИЕ С НЕВЕРНОЙ ССЫЛКОЙ — ПРОВАЛ ЭТОЙ МЕТРИКИ И НЕ ПРОЩАЕТСЯ
    ЗА ВЕРНОЕ ЧИСЛО.** Пара печатается ниже обеими величинами именно затем,
    чтобы такой случай был виден строкой, а не выведен из двух отчётов.
    """
    assert extraction_run, "ни одно поле не извлекалось"
    print("\n[поля] МЕТРИКА ССЫЛКИ (D-22, прибор 2 из 2):")
    for kind in sorted({row.truth.kind for row in extraction_run}):
        rows = [row for row in extraction_run if row.truth.kind == kind]
        print(f"    {kind:10} {_share([row.reference_ok for row in rows])}")
    for difficulty in sorted({row.truth.difficulty for row in extraction_run}):
        rows = [row for row in extraction_run if row.truth.difficulty == difficulty]
        print(f"    {difficulty:22} {_share([row.reference_ok for row in rows])}")
    print("  ВСЕГО ПО ССЫЛКЕ: " + _share([row.reference_ok for row in extraction_run]))

    split = [
        f"{row.truth.file.rsplit('/', 1)[-1]}/{row.truth.field_key}: "
        f"значение {row.value!r} ВЕРНО, ссылка {row.span_id} != эталон {row.expected_span_id}"
        for row in extraction_run
        if row.value_ok is True and row.reference_ok is False
    ]
    if split:
        print("  ВЕРНОЕ ЗНАЧЕНИЕ, НЕ ТОТ ФРАГМЕНТ (провал по D-22):")
        for line in split:
            print("    " + line)

    measured = [row for row in extraction_run if row.reference_ok is not None]
    assert measured, "ни одно поле не попало в знаменатель метрики ссылки: метрика зелена ВАКУУМНО"
    assert all(row.expected_span_id is not None for row in measured), (
        "эталонный фрагмент не найден по цитате разметки у полей: "
        + str([row.truth.field_key for row in measured if row.expected_span_id is None])
        + ". Тогда метрика ссылки сравнивает с пустотой и краснеет не о том"
    )


def test_the_two_metrics_are_independent_instruments_and_the_split_case_is_visible(
    extraction_run: Sequence[Measured],
) -> None:
    """**ПРОБА СРЫВОМ приборов: «верное значение, не тот фрагмент» ОТЛИЧИМ.**

    План требовал обстановки, где значение встречается на двух страницах, а
    эталон указывает на вторую. **ТАКОЙ ОБСТАНОВКИ В ЗОЛОТОМ НАБОРЕ НЕТ, и это
    замер, а не отговорка:** цитата поля не встречается на второй странице СВОЕГО
    документа НИ РАЗУ — ноль случаев из всех 30 файлов набора (счёт 2026-09-14).
    Построить её подсадкой страницы значило бы дописать эталон руками — ровно
    то, что ``D-02`` запрещает.

    Поэтому независимость приборов доказывается ПОДСТАНОВКОЙ РЕЗУЛЬТАТА, а не
    подсадкой корпуса: у настоящего измерения подменяется ТОЛЬКО ``span_id`` —
    на спан другого фрагмента ТОГО ЖЕ документа. Значение остаётся тем же.
    Метрика значения обязана остаться зелёной, метрика ссылки — покраснеть.
    Обе строки печатаются: узел, показавший одну, не доказал разделения.

    Узел, который нельзя испортить, ничего не охраняет — а испортить здесь надо
    ИМЕННО ОДНУ из двух величин.
    """
    grounded = [row for row in extraction_run if row.value_ok is True and row.reference_ok is True]
    assert grounded, (
        "ни одно поле не извлечено с ВЕРНЫМ значением и ВЕРНОЙ ссылкой — подменять "
        "нечего, и проба была бы холостой"
    )
    sample = grounded[0]
    other = uuid.uuid5(uuid.NAMESPACE_URL, f"не-тот-фрагмент/{sample.span_id}")
    spoiled = Measured(
        truth=sample.truth,
        outcome=sample.outcome,
        value=sample.value,
        span_id=str(other),
        page=sample.page,
        expected_span_id=sample.expected_span_id,
    )
    print(
        f"\n[поля] ПРОБА СРЫВОМ приборов на {sample.truth.field_key} "
        f"({sample.truth.file.rsplit('/', 1)[-1]}):"
    )
    print(f"    ДО подмены   : ЗНАЧЕНИЕ={sample.value_ok}  ССЫЛКА={sample.reference_ok}")
    print(f"    ПОСЛЕ подмены: ЗНАЧЕНИЕ={spoiled.value_ok}  ССЫЛКА={spoiled.reference_ok}")
    assert spoiled.value_ok is True, (
        "подмена ССЫЛКИ испортила метрику ЗНАЧЕНИЯ — значит величины не независимы, и "
        "раздельность D-22 существует только на бумаге"
    )
    assert spoiled.reference_ok is False, (
        "подмена ССЫЛКИ метрику ССЫЛКИ НЕ испортила — значит вторая величина ничего не "
        "проверяет, и «верное значение с неверной ссылкой» прошло бы как успех"
    )


def test_the_alias_trap_is_absent_from_the_corpus_and_that_is_recorded_with_a_number(
    extraction_run: Sequence[Measured],
) -> None:
    """Псевдоним стороны: **ловушка в наборе НЕ ВОСПРОИЗВЕДЕНА, и это ЗАМЕРЕНО.**

    Четвёртое следствие Ловушки 8: «Заказчик»/«Исполнитель» определяются один
    раз на первой странице и употребляются на всех, поэтому фрагмент со ссылкой
    почти наверняка НЕ тот, где стороны названы. Метрика ссылки обязана это
    различать — и различила бы.

    **Проверить это на нашем наборе нечем, и вот число.** Генератор золотого
    набора пишет имя и псевдоним ОДНИМ предложением («ООО «Приморская
    Энергосеть», именуемое в дальнейшем «Заказчик»»), поэтому блоков, где
    псевдоним стоит БЕЗ имени, — **ноль**, и страниц, где псевдоним употреблён,
    а имя не названо, — тоже **ноль** (счёт по всем 54 страницам, 2026-09-14).
    Сверх того страница с текстовым слоем режется в ОДИН фрагмент, так что даже
    разные БЛОКИ одной страницы попадают в один спан.

    Узел считает это ЗДЕСЬ и краснеет в тот день, когда такая страница в наборе
    появится, — то есть ровно тогда, когда отдельный прибор станет и нужен, и
    возможен. Молчать об этом нельзя: ненаписанный узел через фазу читается как
    забытый, а не как невозможный.
    """
    import re

    alias = re.compile(r"именуем\w+ в дальнейшем\s+«([^»]+)»")
    quoted = re.compile(r"«[^»]+»")
    files = sorted({row.truth.file for row in extraction_run})
    assert files, "документов не посажено"
    without_name = 0
    uses_without_definition = 0
    for file in files:
        for page in _markup_of(file):
            for block in page.get("block", []):
                text = str(block["text"])
                aliases = alias.findall(text)
                if not aliases:
                    continue
                names = [q for q in quoted.findall(text) if q.strip("«»") not in aliases]
                if not names:
                    without_name += 1
            text = str(page["text"])
            if re.search(r"«(Заказчик|Исполнитель)»", text) and not alias.search(text):
                uses_without_definition += 1
    print(
        f"\n[поля] ЛОВУШКА ПСЕВДОНИМА в посаженных документах: блоков «псевдоним без "
        f"имени» = {without_name}; страниц «псевдоним употреблён, имя не названо» = "
        f"{uses_without_definition}. Отдельного прибора построить не на чем"
    )
    assert without_name == 0 and uses_without_definition == 0, (
        f"в наборе ПОЯВИЛАСЬ страница, воспроизводящая ловушку псевдонима "
        f"(блоков={without_name}, страниц={uses_without_definition}). Теперь отдельный "
        f"прибор и нужен, и возможен: метрика ссылки обязана показать, что фрагмент с "
        f"псевдонимом — не тот, где стороны названы. Узел заводится тем планом, который "
        f"эту страницу добавил"
    )


def test_the_two_lanes_run_apart_and_neither_name_hides_the_other() -> None:
    """``-k value`` и ``-k reference`` отбирают РАЗНЫЕ узлы, и оба непусты.

    Узел без базы и без модели: он про ИМЕНА, а имена — единственное, чем
    раздельность двух прогонов держится. Переименуй кто-нибудь узел метрики
    ссылки так, что он перестанет попадать под ``-k reference``, — и владелец
    получил бы зелёный прогон, в котором вторая величина не считалась вовсе.
    """
    import inspect

    import tests.eval.test_field_extraction as module

    names = [
        name
        for name, _ in inspect.getmembers(module, inspect.isfunction)
        if name.startswith("test_")
    ]
    value_lane = [name for name in names if "value" in name]
    reference_lane = [name for name in names if "reference" in name]
    assert value_lane, f"под `-k value` не попадает ни один узел: {names}"
    assert reference_lane, f"под `-k reference` не попадает ни один узел: {names}"
    assert not set(value_lane) & set(reference_lane), (
        f"узел попадает в ОБА прогона: {sorted(set(value_lane) & set(reference_lane))}. "
        f"Тогда две величины считаются на одном множестве, и раздельность D-22 мнимая"
    )
    print(f"\n[поля] -k value -> {value_lane}\n       -k reference -> {reference_lane}")
