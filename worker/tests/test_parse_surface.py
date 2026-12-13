"""Разбор в воркере: страницы, отчёт числами и ЧЕТЫРЕ разных отказа.

**Почему разбор вообще живёт здесь.** Движок импортирует ровно один процесс
продукта (``D-16``, заголовок ``worker/pyproject.toml``), и вторая копия
политики чтения документа была бы форком де-факто. Нарезка при этом остаётся в
бэкенде (``corecrm.app.chunking``, ``D-11``), поэтому между ними нужен шов:
воркер отдаёт СТРАНИЦЫ своей внутренней поверхностью — так же, как уже отдаёт
решения агента, — а нарезает их бэкендовый процесс.

**Что этот модуль доказывает.**

1. ``report.pages_total`` считается НЕЗАВИСИМО от выдачи движка. Это Ловушка 1
   замера ``08-02``: ``extract_pdf`` выбрасывает страницу без текстового слоя
   целиком (``if txt:``), и сорокастраничный скан приезжает трёхстраничным
   документом без единого исключения. Разница обязана доехать в отчёт ЧИСЛОМ, а
   не быть сглаженной.
2. ``pipeline_version`` ОТЛИЧЕН от ``ACTIVE_CHUNKER_VERSION``. У документа
   источников деградации два — разбор файла и нарезка текста (``D-17``), — и
   одно поле на двоих означало бы, что «ответы изменились» разбирать нечем.
3. ``approx`` доезжает до отчёта. Псевдостраница DOCX/TXT, доехавшая до экрана
   настоящей, — молчаливая ложь про адрес цитаты (Ловушка 3).
4. Отказ ГРОМКИЙ и типизированный: файла нет · формат не читается · файл битый
   · страниц слишком много. Тихий отказ выглядит как пустой документ.
5. Форма ``content_hash`` и ``tenant_id`` проверяется ДО обращения к диску. Путь,
   собранный из непроверенного аргумента, есть чтение произвольного файла
   (``T-08-04-02``); тенант — первая ступень пути (план ``12.1-07``,
   ``T-12.1-07-01``), и его форма — каноническая печать UUID.
6. Тяжёлая работа берёт слот допуска НИЖЕ вопроса человека (``OPS-08``).

**Полосы ``sdoc`` у модуля нет намеренно.** Он читает несколько файлов золотого
набора и разбирает их — 48 страниц набора разбираются за 0.86 с (замер этого
плана, 55.5 страниц/с). Прибор ``08-02`` вынесен из умолчания потому, что
гоняет ДВЕ нарезки по всему корпусу и дважды строит BM25; здесь этого нет.
"""

from __future__ import annotations

import hashlib
import inspect
import re
import tempfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi.testclient import TestClient

from corecrm_worker import parse as parse_module
from corecrm_worker.admission import ASK, Admission, SlotLedger
from corecrm_worker.config import ACTIVE_CHUNKER_VERSION
from corecrm_worker.http import PARSE_PATH, build_app
from corecrm_worker.parse import (
    MAX_PAGES_PER_DOCUMENT,
    PARSE_CLASS,
    PIPELINE_BRANCH,
    SAMPLE_HASH,
    SAMPLE_PATH,
    SAMPLE_TENANT,
    SCRATCH_PREFIX,
    BrokenDocument,
    DocumentNotStored,
    DocumentTooLong,
    ParseRefused,
    UnsupportedFormat,
    ocr_available,
    parse_document,
    pipeline_version,
    relative_path,
)

#: Золотой набор живёт в дереве БЭКЕНДА и читается ПО ПУТИ — тем же приёмом,
#: что ``tests/sdoc_support.py``: воркер не импортирует ``corecrm``, но файлы
#: репозитория ему видны.
REPO: Final = Path(__file__).resolve().parents[2]
GOLDEN_SET_DIR: Final = REPO / "backend" / "tests" / "eval" / "golden_pages" / "files"

#: Скан без текстового слоя: две страницы в файле, НОЛЬ в выдаче движка.
SCAN_FILES: Final = ("contract-scan-01.pdf", "contract-scan-02.pdf")

#: Договор с текстовым слоем: страницы доезжают целиком.
TEXT_FILE: Final = "contract-nested-01.pdf"

TENANT: Final = "7e000000-0000-4000-8000-00000000007e"

#: Тенант не той ФОРМЫ — вход из-за границы процесса (план ``12.1-07``,
#: ``T-12.1-07-01``). Каждый — отдельное утверждение: обход каталога, пустая
#: строка и три написания НАСТОЯЩЕГО тенанта, которые ``uuid.UUID`` принял бы
#: (верхний регистр, без дефисов, в фигурных скобках), а каноническая печать —
#: нет. Принять второе написание значило бы завести второй каталог одного
#: контура.
NOT_A_TENANT: Final[tuple[str, ...]] = (
    "",
    "../x",
    "../../etc",
    TENANT.upper(),
    TENANT.replace("-", ""),
    "{" + TENANT + "}",
    "urn:uuid:" + TENANT,
    " " + TENANT,
    TENANT + "/..",
)


def _hash_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def without_recognition(monkeypatch: pytest.MonkeyPatch) -> None:
    """Обстановка «бинаря Tesseract на машине нет» — ЯВНО, а не по состоянию.

    **Зачем фикстура, а не пропуск.** Утверждения про форму отчёта и форму
    ответа поверхности должны оставаться проверяемыми и там, где распознавания
    нет: это законная поставка, и именно в ней скан не имеет права выглядеть
    отказом. Проверять их «на машине без бинаря» значило бы иметь зелёную полосу
    на одной машине и красную на другой — то есть не иметь узла вовсе.

    Подменяется ФУНКЦИЯ-вопрос, а не переменная окружения: путь к бинарю ищет
    ``pytesseract``, и подделать его окружением надёжно нельзя (``PATH`` кэширует
    оболочка, ``TESSDATA_PREFIX`` отвечает за другое).
    """
    monkeypatch.setattr(parse_module, "ocr_available", lambda: False)


@pytest.fixture
def store(tmp_path: Path) -> Path:
    """Пустой корень хранилища. Раскладку внутри делает сам продукт."""
    root = tmp_path / "documents"
    root.mkdir()
    return root


def _place(root: Path, data: bytes) -> str:
    """Положить байты по ПРОДУКТОВОМУ адресу и вернуть их хэш.

    Адрес считается :func:`~corecrm_worker.parse.relative_path`, а не собирается
    здесь руками: фикстура, повторившая раскладку своими строками, осталась бы
    зелёной и на разъехавшейся раскладке.
    """
    content_hash = _hash_of(data)
    target = root / relative_path(TENANT, content_hash)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return content_hash


def _client(root: Path, *, admission: Admission | None = None) -> TestClient:
    return TestClient(
        build_app(
            is_ready=lambda: True,
            document_root=lambda: root,
            admission=admission,
        )
    )


def _tripwire_root() -> Callable[[], Path]:
    """Корень хранилища, обращение к которому само по себе есть провал.

    Так утверждается «до диска дело не дошло»: путь, который нельзя получить,
    нельзя и прочитать, и отказ наступает раньше всякой файловой операции.
    """

    def refuse() -> Path:
        raise AssertionError("хранилище тронуто — отказ по форме хэша опоздал")

    return refuse


# ---------------------------------------------------------------------------
# 1. Ловушка 1: число страниц В ФАЙЛЕ против числа страниц В ВЫДАЧЕ
# ---------------------------------------------------------------------------


def test_the_report_counts_the_pages_of_the_file_and_not_the_pages_of_the_output(
    without_recognition: None,
) -> None:
    """На скане ``pages_total`` строго больше числа отданных ДВИЖКОМ страниц.

    **Узел переписан планом ``08-05``, а не починен под зелёный.** До ветки OCR
    он предъявлял Ловушку 1 прямо на скане: движок выбрасывает страницу без
    текстового слоя под ``if txt:``, и выдача пуста. Ветка эту дыру закрыла —
    значит прежняя обстановка на исправном контуре больше не воспроизводится, и
    оставить узел как был значило бы требовать от продукта дефекта.

    Предмет узла при этом НЕ изменился: ``pages_total`` считается независимо от
    выдачи, и разница между ним и числом страниц с текстом есть ИЗМЕРЕНИЕ.
    Поэтому обстановка ставится явно — распознавания на машине нет, — и в ней
    Ловушка 1 видна ровно так же, как видна она у заказчика без бинаря.

    Исключений ноль, и это утверждается по ВСЕМ сканам набора, а не по одному:
    единственный файл мог бы оказаться особенным.
    """
    measured: dict[str, tuple[int, int]] = {}
    for name in SCAN_FILES:
        parsed = parse_document(GOLDEN_SET_DIR / name)
        measured[name] = (parsed.report.pages_total, len(parsed.pages))

    silent = {name: numbers for name, numbers in measured.items() if numbers[0] <= numbers[1]}
    assert silent == {}, (
        f"скан отдал столько же страниц, сколько лежит в файле: {silent}. "
        f"Либо движок починили (тогда это красный узел, а не находка через "
        f"полгода), либо число страниц перестало считаться независимо"
    )
    for name, (total, produced) in measured.items():
        assert total - produced > 0, f"{name}: {total} против {produced}"
        assert produced == 0, (
            f"{name}: у скана без текстового слоя выдача обязана быть ПУСТОЙ "
            f"(движок выбрасывает страницу под `if txt:`), получено {produced}"
        )
        assert total >= 2, f"{name}: страниц в файле {total}"


def test_the_pages_without_text_are_a_number_in_the_report_and_not_an_absence(
    without_recognition: None,
) -> None:
    """Страницы, потерянные молча, названы ЧИСЛОМ, а не отсутствием записи.

    Отчёт — записанный сигнал качества (``D-05``), а не лог-строка: молчащий
    разбор делает историю дырявой, а на дырявой истории ASK врёт (``CHAN-12``).

    Обстановка та же, что у узла выше, и по той же причине: с распознаванием
    потерь на этом файле больше нет, а утверждение про ФОРМУ отчёта обязано
    оставаться проверяемым и в поставке без бинаря.
    """
    parsed = parse_document(GOLDEN_SET_DIR / SCAN_FILES[0])
    report = parsed.report
    assert report.pages_without_text == report.pages_total - report.pages_with_text
    assert report.pages_without_text > 0
    assert report.pages_with_text == len(parsed.pages)
    assert report.pages_ocr == 0, (
        "распознавания не было, а отчёт насчитал распознанные страницы — "
        "число распознанных перестало быть числом"
    )


def test_a_document_with_a_text_layer_loses_nothing() -> None:
    """Вторая половина: на исправном договоре потерь НЕТ.

    Без неё узел выше доказывал бы только «бывает плохо» и молчал бы о том,
    отличает ли отчёт плохое от хорошего.
    """
    parsed = parse_document(GOLDEN_SET_DIR / TEXT_FILE)
    assert parsed.report.pages_without_text == 0, parsed.report
    assert parsed.report.pages_total == parsed.report.pages_with_text == len(parsed.pages)
    assert all(page.text.strip() for page in parsed.pages)
    assert [page.page for page in parsed.pages] == list(range(1, len(parsed.pages) + 1))


# ---------------------------------------------------------------------------
# 2. Две версии, а не одна
# ---------------------------------------------------------------------------


def test_the_pipeline_version_is_not_the_chunker_version() -> None:
    """Разбор файла и нарезка текста — РАЗНЫЕ версии в РАЗНЫХ полях (``D-17``).

    Слить их значило бы получить документ, у которого «ответы изменились», и не
    иметь способа сказать, что именно изменилось — чтение файла или границы
    фрагментов.
    """
    version = pipeline_version()
    assert version != ACTIVE_CHUNKER_VERSION, version
    assert version.startswith(f"{PIPELINE_BRANCH}-"), version
    assert version.removeprefix(f"{PIPELINE_BRANCH}-"), (
        "версия движка не доехала в строку конвейера"
    )

    parsed = parse_document(GOLDEN_SET_DIR / TEXT_FILE)
    assert parsed.report.pipeline_version == version


# ---------------------------------------------------------------------------
# 3. Ловушка 3: приблизительная нумерация доезжает признаком
# ---------------------------------------------------------------------------


def test_approximate_page_numbering_reaches_the_report(tmp_path: Path) -> None:
    """Псевдостраница признаётся псевдостраницей.

    У ``.txt`` и ``.docx`` физических страниц не существует до вёрстки, и движок
    режет их по бюджету символов, помечая ``approx: True``. Признак обязан
    доехать до отчёта: псевдостраница, доехавшая до экрана настоящей, — это
    молчаливая ложь про адрес цитаты.
    """
    document = tmp_path / "договор.txt"
    document.write_text("Приёмку закрываем до 30 апреля.", encoding="utf-8")

    parsed = parse_document(document)
    assert parsed.pages, "текстовый файл не дал ни одной страницы"
    assert all(page.approx for page in parsed.pages)
    assert parsed.report.approximate_pages is True

    real = parse_document(GOLDEN_SET_DIR / TEXT_FILE)
    assert real.report.approximate_pages is False, (
        "у PDF номера страниц настоящие — признак приблизительности обязан "
        "различать два случая, иначе он не признак"
    )


# ---------------------------------------------------------------------------
# 4. Четыре отказа, и каждый называет себя
# ---------------------------------------------------------------------------


def test_every_refusal_names_itself_and_no_two_share_a_name() -> None:
    """Четыре исхода — четыре машинных имени, и ни одно не совпадает.

    Один общий ``500`` на всё означал бы, что «файла нет» и «файл битый»
    читаются в логе одинаково, а чинятся по-разному.
    """
    statuses = [
        DocumentNotStored.status,
        UnsupportedFormat.status,
        BrokenDocument.status,
        DocumentTooLong.status,
    ]
    assert len(set(statuses)) == 4, statuses
    assert all(
        issubclass(kind, ParseRefused)
        for kind in (
            DocumentNotStored,
            UnsupportedFormat,
            BrokenDocument,
            DocumentTooLong,
        )
    )
    assert all(re.fullmatch(r"[a-z][a-z-]+", status) for status in statuses), statuses


def test_a_file_that_is_not_in_the_store_is_refused_by_its_own_type(tmp_path: Path) -> None:
    parse_me = tmp_path / "00" / "11" / ("0" * 64)
    with pytest.raises(DocumentNotStored):
        parse_document(parse_me)


def test_a_format_the_parser_cannot_read_is_refused_by_its_own_type(tmp_path: Path) -> None:
    """Опознание идёт по СИГНАТУРЕ, а не по имени файла.

    Имя в хранилище — это хэш без расширения вовсе, и верить расширению здесь
    физически нечему. Ровно тот же довод, по которому поверхность загрузки
    (``api/documents.py``) не верит ``file.content_type``.
    """
    alien = tmp_path / ("a" * 64)
    alien.write_bytes(b"PK\x03\x04 \xd0\xbd\xd0\xb5 PDF")
    with pytest.raises(UnsupportedFormat):
        parse_document(alien)


def test_a_broken_file_is_refused_by_its_own_type(tmp_path: Path) -> None:
    """Обрезанный PDF — отказ, а не пустой документ.

    Тихая пустота здесь неотличима от скана без текстового слоя, а лечатся они
    противоположным: один надо распознать, другой — перезалить.
    """
    broken = tmp_path / ("b" * 64)
    broken.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n")
    with pytest.raises(BrokenDocument):
        parse_document(broken)


def test_the_page_ceiling_is_a_number_and_the_refusal_says_it() -> None:
    """``T-08-04-01``: потолок страниц объявлен и назван в тексте отказа.

    Потолок ВЫВЕДЕН, а не выбран: замер этого плана дал 55.5 страниц/с на
    золотом наборе, значит потолок держит слот не дольше ~36 с — то есть не
    дольше одного хода агента (8.3–67.1 с, замер SC1 фазы 4), который тот же
    слот держит законно.
    """
    assert MAX_PAGES_PER_DOCUMENT == 2000
    assert str(MAX_PAGES_PER_DOCUMENT) in str(DocumentTooLong(MAX_PAGES_PER_DOCUMENT + 1)), (
        "отказ по потолку обязан назвать ЧИСЛО: «слишком много» без числа "
        "нельзя ни проверить, ни поднять осознанно"
    )


# ---------------------------------------------------------------------------
# 5. Форма хэша проверяется ДО диска
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "../../etc/passwd",
        "0" * 63,
        "0" * 65,
        "0" * 63 + "Z",
        "A" * 64,  # верхний регистр: два написания одного содержимого
    ],
)
def test_a_content_hash_that_is_not_sixty_four_hex_never_reaches_the_disk(bad: str) -> None:
    """Отказ наступает раньше файловой операции — утверждается ловушкой.

    Корень хранилища подменён функцией, которая ПАДАЕТ при обращении. Если
    отказ по форме опоздал бы хоть на одну строку, узел покраснел бы
    ``AssertionError``, а не кодом ответа.
    """
    with TestClient(build_app(is_ready=lambda: True, document_root=_tripwire_root())) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": bad})
    assert response.status_code == 422, response.text


def test_the_relative_path_is_computed_from_the_tenant_and_the_hash_and_from_nothing_else() -> None:
    """Путь считается, а не принимается. И у формы адреса дверь одна.

    Параметров у :func:`~corecrm_worker.parse.relative_path` ровно два — тенант и
    хэш: подставить в путь имя файла пользователя нечем, и это утверждается
    подписью, а не дисциплиной автора (``T-08-04-02``).
    """
    assert relative_path(SAMPLE_TENANT, SAMPLE_HASH).as_posix() == SAMPLE_PATH
    assert list(inspect.signature(relative_path).parameters) == ["tenant_id", "content_hash"]
    for bad in ("", "..", "0" * 63, "A" * 64, "0" * 64 + "0"):
        with pytest.raises(ValueError):
            relative_path(TENANT, bad)


@pytest.mark.parametrize("bad", NOT_A_TENANT)
def test_a_tenant_that_is_not_a_canonical_uuid_is_refused_before_the_path(bad: str) -> None:
    """Форма тенанта проверяется ДО сборки пути (``T-12.1-07-01``).

    ``tenant_id`` приходит из-за границы процесса строкой. Проверка — та же, что
    держит бэкенд типом: ``uuid.UUID(value)`` И каноническая печать равна входу.
    Одного разбора мало — ``uuid.UUID`` принимает и верхний регистр, и форму без
    дефисов, и фигурные скобки.
    """
    with pytest.raises(ValueError):
        relative_path(bad, SAMPLE_HASH)


@pytest.mark.parametrize("bad", NOT_A_TENANT)
def test_a_parse_request_with_a_malformed_tenant_never_reaches_the_disk(bad: str) -> None:
    """Отказ по форме тенанта — 422 ручки, и корень хранилища не тронут.

    Ловушка та же, что у формы хэша: корень подменён функцией, которая ПАДАЕТ
    при обращении. Ответ — существующая форма отказа валидации ручки, без пути
    хранилища в тексте.
    """
    with TestClient(build_app(is_ready=lambda: True, document_root=_tripwire_root())) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": bad, "content_hash": SAMPLE_HASH})
    assert response.status_code == 422, response.text
    assert "documents" not in response.text, response.text


def test_bytes_of_another_tenant_are_not_found_by_this_tenant(store: Path) -> None:
    """Байты, лежащие под чужим тенантом, этому тенанту не находятся — 404.

    Тенанты разделены в самом хранилище (``D-09-20``): воркер, собравший путь без
    тенанта, нашёл бы байты соседа.
    """
    content_hash = _place(store, b"%PDF-1.7 only for 7e")
    neighbour = "7f000000-0000-4000-8000-00000000007f"

    with _client(store) as client:
        response = client.post(
            PARSE_PATH, json={"tenant_id": neighbour, "content_hash": content_hash}
        )
    assert response.status_code == 404, response.text
    assert response.json()["status"] == DocumentNotStored.status


# ---------------------------------------------------------------------------
# 6. Слот допуска
# ---------------------------------------------------------------------------


def test_parsing_takes_an_admission_slot_below_the_human_question(store: Path) -> None:
    """Разбор встаёт в очередь, и очередь ставит его НИЖЕ вопроса человека.

    Утверждается СВОЙСТВО («вопрос вытесняет разбор»), а не литерал класса:
    равенство с именем класса осталось бы зелёным в день, когда класс
    переставят в кортеже приоритета, — то есть проверяло бы написание, а не
    порядок.
    """
    ledger = SlotLedger()
    queue = Admission(ledger=ledger)
    data = (GOLDEN_SET_DIR / TEXT_FILE).read_bytes()
    content_hash = _place(store, data)

    with _client(store, admission=queue) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": content_hash})
    assert response.status_code == 200, response.text

    granted = [grant["cls"] for grant in ledger.snapshot()]
    assert granted == [PARSE_CLASS], (
        f"разбор прошёл мимо очереди к модели: выдач слота {granted}. "
        f"Не встать в очередь значит съесть время интерактивного ответа"
    )
    assert queue.busy_with is None, "слот не отдан после разбора"


def test_the_parse_class_is_known_to_the_process_queue() -> None:
    """Класс разбора объявлен ТОЙ ЖЕ очередью, а не выдуман рядом.

    Класс, которого очередь не знает, роняет ``ValueError`` на первом же
    обращении — но роняет его в фоне, где это увидит только зависшее состояние
    ``parsing``. Поэтому утверждение стоит здесь, а не ждёт контура.
    """
    from corecrm_worker.admission import ADMISSION

    assert PARSE_CLASS in ADMISSION.classes, (
        f"класс {PARSE_CLASS!r} не объявлен в очереди процесса: {ADMISSION.classes}"
    )
    assert ADMISSION.classes.index(PARSE_CLASS) > ADMISSION.classes.index(ASK), (
        "разбор обязан стоять НИЖЕ вопроса человека: приоритет — это ПОРЯДОК "
        "в кортеже классов, и место в нём есть весь код приоритета"
    )


# ---------------------------------------------------------------------------
# 7. Поверхность целиком
# ---------------------------------------------------------------------------


def test_the_surface_hands_back_pages_and_the_report(store: Path) -> None:
    """Счастливый путь: страницы и отчёт доезжают до вызывающего в одной форме."""
    data = (GOLDEN_SET_DIR / TEXT_FILE).read_bytes()
    content_hash = _place(store, data)

    with _client(store) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": content_hash})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()

    assert set(body) == {"pages", "report"}
    assert body["pages"], "страниц в ответе нет вовсе"
    # Состав ключей ТОЧНЫМ равенством, а не включением: ключ, приехавший лишним,
    # это ключ, о котором не договаривались, и читать его будет некому.
    # План `08-05` добавил ровно два — `ocr` у страницы и `pages_ocr` в отчёте.
    assert [set(page) for page in body["pages"]] == [
        {"page", "text", "approx", "ocr"} for _ in body["pages"]
    ]
    assert set(body["report"]) == {
        "pages_total",
        "pages_with_text",
        "pages_without_text",
        "tables_found",
        "pipeline_version",
        "approximate_pages",
        "pages_ocr",
    }
    assert body["report"]["pages_total"] == len(body["pages"])
    assert body["report"]["pipeline_version"] == pipeline_version()


def test_a_scan_answers_with_an_empty_page_list_and_a_loud_report(
    store: Path, without_recognition: None
) -> None:
    """Скан БЕЗ распознавания — НЕ отказ поверхности, а документ с числами потерь.

    **Обстановка поставлена явно планом ``08-05``.** До ветки OCR она была
    единственно возможной; теперь на машине с бинарём тот же файл отвечает
    страницами, и без явного выключения узел утверждал бы, что распознавания
    нет. Утверждение же его — про ФОРМУ ответа поверхности: пустой список
    страниц есть ЗАКОННЫЙ 200, а не 500. Оно обязано оставаться проверяемым в
    поставке, где бинаря нет, — иначе документ там молча стал бы отказом.

    Свернуть этот случай в ошибку значило бы потерять единственный сигнал, по
    которому состояние документа выводится порогом (``D-05``): отчёт есть,
    страниц нет.
    """
    content_hash = _place(store, (GOLDEN_SET_DIR / SCAN_FILES[0]).read_bytes())

    with _client(store) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": content_hash})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pages"] == []
    assert body["report"]["pages_without_text"] == body["report"]["pages_total"] > 0
    assert body["report"]["pages_ocr"] == 0


def test_a_scan_with_recognition_answers_with_pages_and_says_how_many_were_recognised(
    store: Path,
) -> None:
    """Вторая половина: с бинарём тот же файл отвечает СТРАНИЦАМИ, и число едет.

    Узел закрывает разрыв, который иначе остался бы: полоса, где скан всегда
    пуст, зелена и на конвейере БЕЗ ветки OCR. Здесь утверждается обратное —
    ветка доезжает до ПОВЕРХНОСТИ, а не только до функции разбора, и число
    распознанных страниц уезжает в отчёт, который читает бэкенд.
    """
    if not ocr_available():
        pytest.skip(
            "tesseract не найден: вторую половину ответа поверхности проверить нечем. "
            "Поставить бинарь и rus.traineddata из tessdata_best; в образе это "
            "делает deploy/Dockerfile.worker"
        )
    content_hash = _place(store, (GOLDEN_SET_DIR / SCAN_FILES[0]).read_bytes())

    with _client(store) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": content_hash})
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["pages"]) == body["report"]["pages_total"] > 0
    assert body["report"]["pages_ocr"] == body["report"]["pages_total"]
    assert body["report"]["pages_without_text"] == 0
    assert all(page["ocr"] for page in body["pages"]), (
        "страницы приехали без признака распознавания — человек не отличит "
        "прочитанную страницу от распознанной"
    )


def test_missing_bytes_answer_with_the_refusal_name_and_not_with_a_five_hundred(
    store: Path,
) -> None:
    """Отказ доезжает МАШИННЫМ именем: вызывающий читает ``status``, не прозу."""
    absent = _hash_of(b"\xd1\x8d\xd1\x82\xd0\xbe\xd0\xb3\xd0\xbe \xd0\xbd\xd0\xb5\xd1\x82")

    with _client(store) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": absent})
    assert response.status_code == 404, response.text
    assert response.json()["status"] == DocumentNotStored.status


def test_an_unreadable_format_answers_with_its_own_code(store: Path) -> None:
    content_hash = _place(store, b"PK\x03\x04 \xd1\x8d\xd1\x82\xd0\xbe zip")

    with _client(store) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": content_hash})
    assert response.status_code == 415, response.text
    assert response.json()["status"] == UnsupportedFormat.status


def test_a_broken_document_answers_with_its_own_code(store: Path) -> None:
    content_hash = _place(store, b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n")

    with _client(store) as client:
        response = client.post(PARSE_PATH, json={"tenant_id": TENANT, "content_hash": content_hash})
    assert response.status_code == 422, response.text
    assert response.json()["status"] == BrokenDocument.status


# ---------------------------------------------------------------------------
# 8. Раскладка хранилища — половина пары с бэкендом
# ---------------------------------------------------------------------------


def test_the_declared_layout_example_is_what_the_worker_actually_computes() -> None:
    """Пример раскладки — не комментарий, а то, что считает продукт.

    Пара объявлений (здесь и ``corecrm.app.documents.storage.path_for``) сводится
    узлом паритета ``backend/tests/boundary/test_worker_path_parity.py``: он
    зовёт бэкендовую функцию ЖИВЬЁМ и сверяет её с этим примером, прочитанным
    из исходника. Пример, разошедшийся с собственной функцией, сделал бы тот
    узел зелёным на разъехавшейся раскладке.
    """
    assert len(SAMPLE_HASH) == 64
    assert re.fullmatch(r"[0-9a-f]{64}", SAMPLE_HASH)
    assert str(uuid.UUID(SAMPLE_TENANT)) == SAMPLE_TENANT, "образец тенанта не каноничен"
    assert relative_path(SAMPLE_TENANT, SAMPLE_HASH).as_posix() == SAMPLE_PATH
    assert SAMPLE_PATH.startswith(f"{SAMPLE_TENANT}/"), (
        "первая ступень — каталог тенанта: тенанты разделены в самом хранилище"
    )
    assert SAMPLE_PATH.count("/") == 3, (
        "каталог тенанта и две ступени по два знака — ~65k корзин на контур; плоский "
        "каталог деградирует линейным поиском одинаково на ext4 и на NTFS"
    )


@pytest.fixture(autouse=True)
def _no_stray_temporaries() -> Iterator[None]:
    """Разбор не оставляет после себя каталогов во временной области.

    Движковый ``extract`` диспетчеризует по РАСШИРЕНИЮ, а имя файла в хранилище
    — хэш без расширения вовсе, поэтому разбор кладёт рядом временную копию с
    расширением. Копия, пережившая разбор, — это утечка диска на КАЖДОМ
    документе контура, и обнаружилась бы она местом, кончившимся на сервере.

    Считаются каталоги по объявленному префиксу
    (:data:`~corecrm_worker.parse.SCRATCH_PREFIX`), а не файлы в ``tmp_path``:
    продукт кладёт их во временную область процесса, а не в каталог прогона, и
    узел обязан смотреть туда же, куда смотрит продукт.
    """

    def scratch() -> set[str]:
        return {path.name for path in Path(tempfile.gettempdir()).glob(f"{SCRATCH_PREFIX}*")}

    before = scratch()
    yield
    leftovers = sorted(scratch() - before)
    assert leftovers == [], f"разбор оставил временные каталоги: {leftovers}"
