"""У модели НЕ спрашивают, откуда она взяла значение. Это замер, а не осторожность.

Дословно из ``service/structure.py::clause_bodies`` движка — того самого, который
стоит в нашем стеке (замер **2026-08-03**):

    «Measured 2026-08-03: GigaChat3.1's risk lines on a lease contract were
    labelled п. 1-4 while their wording came from clauses 4, 10, 5 and 9 —
    **every citation wrong**. Checking that the cited clause EXISTS would not
    have caught it, because clauses 1-4 do exist there; only comparing the line
    against that clause's text does.»

Четыре ссылки из четырёх неверны. Следующему, кому захочется «просто спросить у
модели, из какого пункта», адресовано ЧИСЛО, а не запрет: цитата стоит в
докстроке гейта, и узел ниже требует её присутствия — проза без узла
выветривается вместе с первым рефакторингом.

ЧТО ГЕЙТ ДОКАЗЫВАЕТ
-------------------

Две половины, и вторая не выводится из первой:

* **отрицательная** — ни в одном описании поля, ни в одном промпте двух модулей
  извлечения нет просьбы назвать источник;
* **положительная** — адрес фрагмента ПРИСВАИВАЕТСЯ из попадания retrieval.

Гейт, ловящий только запрещённое, зелен и на дереве, где извлечения нет вовсе, —
то есть ровно в тот день, когда механизм выкинули, а гейт остался.

ЧЕГО ГЕЙТ НЕ ДОКАЗЫВАЕТ — ГРАНИЦА ОБЪЯВЛЕНА УЗЛОМ
--------------------------------------------------

Он разбирает ИСХОДНИКИ и видит только литералы. Строка, собранная из кусков
(``"укажи " + "номер пункта"``), f-строка с подстановкой и текст, приехавший из
базы или из настроек, ему не видны. Слепая зона, объявленная узлом, — факт;
необъявленная — ложное спокойствие (образец —
``test_span_source_kind.py::test_the_gate_declares_the_boundary_of_its_own_proof``).

КАНАРЕЙКИ — ДВЕ, И ВТОРАЯ ВАЖНЕЕ ПЕРВОЙ
----------------------------------------

Первая: подсаженное во ВРЕМЕННУЮ копию описание поля со словами «укажи номер
пункта» обязано находиться. Вторая: те же слова В КОММЕНТАРИИ, объясняющем
запрет, гейт краснить НЕ должны — иначе прибор покраснеет о собственное
пояснение. Этот класс дефекта наступал в проекте четырежды за один план
(``Pitfall 5``), и правило «гейт, который нельзя объяснить, выключают» стоило
дороже самого гейта.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import pytest

REPO: Final = Path(__file__).resolve().parents[3]

#: Два модуля извлечения. Гейт единственный в проекте, кому нужны ОБА дерева:
#: промпт собирается в воркере, а зовёт его бэкенд, и просьба назвать источник
#: может приехать с любой стороны.
WORKER_EXTRACT: Final = REPO / "worker" / "src" / "corecrm_worker" / "extract.py"
BACKEND_TURN: Final = REPO / "backend" / "src" / "corecrm" / "app" / "agent" / "document_fields.py"

#: Закрытый список признаков просьбы назвать источник. У каждого — свой довод, и
#: довод не украшение: список без доводов через план превращается в список, из
#: которого «лишнее» вычёркивают.
#:
#: Признаки — КОРНИ слов, а не точные формы: «пункт», «пункта», «пункте» — одна и
#: та же просьба, и словарь точных форм разошёлся бы с русской морфологией на
#: первом же падеже.
FORBIDDEN: Final[dict[str, str]] = {
    # Прямо тот дефект, который измерен: модель называет номер пункта, и он
    # неверен в четырёх случаях из четырёх.
    "пункт": "номер пункта — ровно то, что модель называет неверно (замер 2026-08-03)",
    "раздел": "номер раздела — тот же промах, что номер пункта, другой уровень нумерации",
    "стать": "номер статьи — то же самое в лексике нормативного документа",
    "абзац": "номер абзаца — та же нумерация, ещё мельче и ещё ненадёжнее",
    "страниц": "номер страницы известен У СПАНА; спросить его у модели значит завести второй дом",
    "откуда": "«откуда взято» — просьба назвать источник открытым текстом",
    "источник": "просьба назвать источник своими словами",
    "цитат": "просьба процитировать — то есть назвать место словами модели",
    "ссылк": "просьба дать ссылку — адрес, который известен по построению",
    "cite": "то же по-английски: chat-шаблон GGUF понимает оба языка",
    "source": "то же по-английски",
    "quote": "то же по-английски",
    "reference": "то же по-английски",
}

#: Где искать. Текст, который ВИДИТ МОДЕЛЬ, живёт ровно в двух местах: строковые
#: литералы (описания полей, системные промпты) и докстроки, если бы их кто-то
#: подставил в промпт. Комментарии и докстроки МОДУЛЯ в промпт не уезжают — на
#: них гейт и не смотрит, и это вторая канарейка.
_MODEL_FACING_DICTS: Final = ("FIELD_DESCRIPTIONS", "FIELD_QUERIES")


def model_facing_strings(source: str) -> dict[str, str]:
    """Строки, которые МОГУТ доехать до модели, — из разбора, а не из поиска.

    Берутся значения словарей, объявленных как обращённые к модели
    (:data:`_MODEL_FACING_DICTS`), и все литералы, переданные в вызовы
    ``extract_fields``. Комментарии и докстроки не берутся НАМЕРЕННО: они не
    уезжают в промпт, и их разбор покрасил бы гейт о пояснение к нему самому.

    Ключ результата — имя места (для сообщения об отказе), значение — текст.
    """
    tree = ast.parse(source)
    found: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign | ast.Assign):
            names = _names_of(node)
            if not names & set(_MODEL_FACING_DICTS):
                continue
            value = node.value
            if not isinstance(value, ast.Dict):
                continue
            for key, item in zip(value.keys, value.values, strict=True):
                label = ast.unparse(key) if key is not None else "?"
                text = _joined_constant(item)
                if text is not None:
                    found[f"{sorted(names)[0]}[{label}]"] = text

        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "extract_fields":
            for index, argument in enumerate(node.args):
                text = _joined_constant(argument)
                if text is not None:
                    found[f"extract_fields[{index}]"] = text

    return found


def _names_of(node: ast.AnnAssign | ast.Assign) -> set[str]:
    targets = [node.target] if isinstance(node, ast.AnnAssign) else list(node.targets)
    return {target.id for target in targets if isinstance(target, ast.Name)}


def _joined_constant(node: ast.expr) -> str | None:
    """Литерал или СКЛЕЙКА литералов — одной строкой. Иначе ``None``.

    Склейка разбирается затем, что описания полей в продукте набраны в две-три
    строки по ширине: гейт, читающий только один ``ast.Constant``, увидел бы
    первую треть описания и промолчал бы о второй.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _joined_constant(node.left), _joined_constant(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_joined_constant(value) for value in node.values]
        return "".join(part or "" for part in parts)
    return None


def citation_requests(source: str) -> list[tuple[str, str]]:
    """Пары «место, признак» — просьбы назвать источник. Пусто — чисто.

    Функция уровня модуля, а не выражение в ``assert``: правило обязано быть
    прогоняемым на ПОДСАЖЕННОМ входе, иначе его правильность подтверждается
    только тем, что «на дереве всё зелено».
    """
    caught: list[tuple[str, str]] = []
    for where, text in sorted(model_facing_strings(source).items()):
        lowered = text.lower()
        for marker in FORBIDDEN:
            if marker in lowered:
                caught.append((where, marker))
    return caught


# ---------------------------------------------------------------------------
# 1. Отрицательная половина: просьбы назвать источник нет
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module", [WORKER_EXTRACT, BACKEND_TURN], ids=lambda path: path.name)
def test_no_prompt_of_the_extraction_asks_the_model_where_it_took_the_value(
    module: Path,
) -> None:
    """Ни одно описание поля и ни один промпт не просят назвать источник.

    Довод — замер движка в докстроке этого файла: та же модель промахивается
    ссылкой систематически, а не изредка. Адрес известен ПО ПОСТРОЕНИЮ, и
    спрашивать его — значит менять известный факт на предмет генерации.
    """
    caught = citation_requests(module.read_text("utf-8"))
    assert caught == [], (
        f"{module.name}: у модели спрашивают источник — {caught}. Замер "
        f"2026-08-03: четыре ссылки из четырёх неверны, и проверка «такой пункт "
        f"существует» этого не ловит"
    )


def test_the_rule_is_not_blind_and_not_greedy() -> None:
    """Канарейка правила: подсаженная просьба находится, чистое описание — нет.

    Обе половины, потому что слепое правило (не находит ничего) и жадное
    (находит всегда) одинаково бесполезны.
    """
    planted = (
        "FIELD_DESCRIPTIONS = {\n"
        '    "contract_amount": "цена договора числом; укажи номер пункта, откуда взято",\n'
        "}\n"
    )
    clean = (
        'FIELD_DESCRIPTIONS = {\n    "contract_amount": "цена договора числом: только цифры",\n}\n'
    )
    assert citation_requests(planted) == [
        ("FIELD_DESCRIPTIONS['contract_amount']", "пункт"),
        ("FIELD_DESCRIPTIONS['contract_amount']", "откуда"),
    ]
    assert citation_requests(clean) == []


def test_the_same_words_in_a_comment_that_explains_the_ban_do_not_redden_the_gate() -> None:
    """ВТОРАЯ канарейка, и она важнее первой.

    Модуль извлечения обязан объяснять, ПОЧЕМУ у модели не спрашивают источник,
    — и объяснение неизбежно содержит слова «номер пункта». Гейт, краснеющий о
    собственное пояснение, выключают быстрее, чем чинят: этот класс дефекта
    наступал в проекте четырежды за один план (``Pitfall 5``).

    Проверяются ТРИ места, в которых запрещённые слова законны: комментарий,
    докстрока модуля и докстрока функции.
    """
    explained = (
        '"""Модуль извлечения.\n\n'
        "У модели НЕ спрашивают номер пункта: замер 2026-08-03 показал, что\n"
        "она называет источник неверно в четырёх случаях из четырёх.\n"
        '"""\n'
        "# Ни «укажи пункт», ни «откуда взято» в описании поля стоять не может.\n"
        "FIELD_DESCRIPTIONS = {\n"
        '    "contract_amount": "цена договора числом: только цифры",\n'
        "}\n\n\n"
        "def extract():\n"
        '    """Адрес берётся у попадания, а не из ответа модели про пункт."""\n'
        "    return None\n"
    )
    assert citation_requests(explained) == [], (
        "гейт покраснел о пояснение к самому себе: прибор, который нельзя объяснить, выключают"
    )


# ---------------------------------------------------------------------------
# 2. Положительная половина: адрес ПРИСВАИВАЕТСЯ из попадания
# ---------------------------------------------------------------------------


def address_assignments(source: str) -> list[str]:
    """Выражения, которыми присваивается ``span_id`` извлечённого значения."""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg == "span_id":
                found.append(ast.unparse(keyword.value))
    return found


def test_the_address_is_assigned_from_the_retrieval_hit_and_not_from_the_answer() -> None:
    """Адрес фрагмента ПРИСВАИВАЕТСЯ из спана, который скормили модели.

    Половина положительная, и без неё гейт зелен на дереве, где извлечения нет
    вовсе. Проверяется ВЫРАЖЕНИЕ присвоения, а не факт наличия поля: значение,
    пришедшее из ответа модели, дало бы другое выражение при том же имени поля.
    """
    assignments = address_assignments(WORKER_EXTRACT.read_text("utf-8"))
    assert assignments == ["span.ref_id"], (
        f"адрес присваивается не от попадания retrieval: {assignments}. Пустой "
        f"список означает, что присвоения нет вовсе"
    )


def test_removing_the_assignment_reddens_the_positive_half() -> None:
    """Канарейка положительной половины: снятое присвоение находится.

    Без неё «список равен ожидаемому» был бы утверждением о константе: правило,
    возвращающее пустой список ВСЕГДА, прошло бы узел выше ровно в тот день,
    когда разбор сломается.
    """
    with_address = "Extracted(value=canonical, span_id=span.ref_id, page=span.page)\n"
    without = "Extracted(value=canonical, page=span.page)\n"
    from_the_model = 'Extracted(value=canonical, span_id=named["clause"], page=span.page)\n'

    assert address_assignments(with_address) == ["span.ref_id"]
    assert address_assignments(without) == []
    assert address_assignments(from_the_model) == ["named['clause']"]


def test_the_turn_takes_the_address_from_the_channel_and_never_builds_one() -> None:
    """Ход по документу адреса не СОЧИНЯЕТ: он берёт его у канала.

    Предмет — второй модуль пары. Присвоение ``span_id`` там ровно одно, и его
    источник — поле ответа канала, а не что-либо, вычисленное на месте: адрес,
    собранный в бэкенде, был бы третьим домом факта, у которого их уже два
    (фрагмент и строка полки).
    """
    assignments = address_assignments(BACKEND_TURN.read_text("utf-8"))
    assert assignments == ["found.field.span_id"], (
        f"ход по документу присваивает адрес иначе: {assignments}"
    )


# ---------------------------------------------------------------------------
# 3. Граница гейта и его собственный довод — под узлами, а не в прозе
# ---------------------------------------------------------------------------


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Слепая зона объявлена узлом: гейт видит ЛИТЕРАЛЫ и не видит склеек извне.

    Объявление, оставшееся прозой, выпадает молча вместе с первым
    рефакторингом докстроки.
    """
    doc = __doc__ or ""
    _, _, boundary = doc.partition("ЧЕГО ГЕЙТ НЕ ДОКАЗЫВАЕТ")
    assert "собранная из кусков" in boundary, "объявление о слепой зоне исчезло"
    assert "из настроек" in boundary, "объявление про внешний текст исчезло"

    # И то же — ЗАМЕРОМ, а не обещанием: строка, собранная в рантайме, гейту
    # действительно не видна, и это надо показать, а не написать.
    assembled = (
        "def build():\n"
        "    part = 'номер пункта'\n"
        "    return {'contract_amount': 'укажи ' + part}\n"
        "FIELD_DESCRIPTIONS = build()\n"
    )
    assert citation_requests(assembled) == [], (
        "гейт внезапно видит склейку через переменную — границу надо переписать, "
        "а не оставлять объявление, которое перестало быть правдой"
    )


def test_the_gate_carries_the_measurement_it_stands_on() -> None:
    """Цитата замера с датой — в докстроке, и это проверяется.

    Следующему, кому захочется спросить у модели номер пункта, адресовано
    ЧИСЛО. Пересказ выветривается; число — нет.
    """
    doc = __doc__ or ""
    assert "2026-08-03" in doc, "дата замера исчезла из довода гейта"
    assert "every citation wrong" in doc, "цитата замера заменена пересказом"
    assert "clauses 4, 10, 5 and 9" in doc, "числа замера исчезли — остался запрет без довода"


def test_the_engine_still_carries_the_measurement_this_gate_quotes() -> None:
    """Цитата сверяется с ЖИВЫМ исходником движка, если он в дереве.

    Довод, списанный однажды и не сверяемый, через версию движка становится
    цитатой из документа, которого нет. Отсутствие исходника — законный
    ``skip``: бэкендовое окружение движка не содержит (``D-16``), и требовать
    его здесь значило бы сделать гейт неисполнимым в быстрой полосе.
    """
    engine = REPO / "worker" / ".venv" / "Lib" / "site-packages" / "service" / "structure.py"
    if not engine.is_file():  # pragma: no cover - зависит от наличия окружения воркера
        pytest.skip(f"исходников движка нет в дереве ({engine}) — сверять цитату не с чем")

    # ПРОБЕЛЫ СХЛОПЫВАЮТСЯ С ОБЕИХ СТОРОН, и это не мелочь: в докстроке движка
    # фраза разорвана переносом строки ровно посередине, и побайтовая сверка
    # покраснела бы на ПЕРВОМ же прогоне — о ширину чужой строки, а не о
    # пропавший замер. Ровно это и случилось при написании узла.
    source = _one_line(engine.read_text("utf-8"))
    for fragment in ("every citation wrong", "clauses 4, 10, 5 and 9", "Measured 2026-08-03"):
        assert fragment in source, (
            f"движок больше не несёт замера, на котором стоит форма извлечения "
            f"(пропало «{fragment}»): довод надо перепроверить, а не унаследовать"
        )

    # И обратная половина: цитата в докстроке ЭТОГО файла совпадает с движком
    # дословно, а не пересказывает его. Без неё узел выше был бы зелен и у
    # гейта, который цитирует движок неточно.
    quoted = _one_line(__doc__ or "")
    assert "GigaChat3.1's risk lines on a lease contract were labelled п. 1-4" in quoted
    assert "GigaChat3.1's risk lines on a lease contract were labelled п. 1-4" in source


def _one_line(text: str) -> str:
    """Текст со схлопнутыми пробелами — единица сравнения двух докстрок.

    Существует потому, что одна и та же фраза в двух файлах разорвана переносом
    в РАЗНЫХ местах: ширина строки — свойство редактора, а не цитаты.
    """
    return " ".join(text.split())
