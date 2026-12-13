"""Вторая половина критерия 1: скан попадает в ленту И В ИНДЕКС.

**Что этот модуль закрывает и почему его не мог закрыть ни один прежний узел.**
Критерий фазы читается дословно: «документ загружается, В ТОМ ЧИСЛЕ СКАН, — и
попадает в историю и в индекс». Первая половина закрыта планом ``08-03``:
загруженный файл становится строкой ленты. Вторая до этого плана не была
закрыта ничем, и не по недосмотру, а по построению — движковый ``extract``
выбрасывает страницу без текстового слоя целиком (Ловушка 1 замера ``08-02``:
16 страниц на 8 файлах из 30 при нуле исключений), поэтому скан давал НОЛЬ
фрагментов и состояние ``failed``. Полоса ``test_document_parse.py`` этого не
видела и видеть не могла: она подменяет разбор двойником, а двойник отдаёт
текст из разметки — то есть ровно то, чего у скана нет.

**Поэтому здесь разбор НАСТОЯЩИЙ, и вот чем он позван.** ``D-16`` запрещает
ставить два пакета в одно окружение, и прежняя редакция соседнего модуля
записывала это как «позвать разбор отсюда нечем». Нечем БЫЛО В ПРОЦЕССЕ; в
ДРУГОМ процессе — есть: у воркера своё окружение, и его интерпретатор лежит в
дереве. Узел запускает разбор подпроцессом в окружении воркера и получает
страницы JSON'ом. Это не обход границы, а её признание: два пакета остаются
двумя процессами, и разговаривают они так же, как на контуре, — формой ответа,
а не общей памятью.

**Узел требует бинаря Tesseract и БЕЗ него пропускается ПРОМОТИРУЕМОЙ причиной**
(:func:`tests.conftest.tesseract_absent_reason`). Это не осторожность:
непромотируемый пропуск здесь означал бы, что вторая половина критерия 1
«доказана» непрогоном — pytest отдал бы 0, отслеживаемый вход напечатал бы
«OK», и никто бы не заметил. Объявленный способ запуска:

``CORECRM_EVAL_REQUIRE_LIVE=1 uv run pytest tests/integration/test_scan_intake.py -q``

Под ``sh bin/corecrm-test`` переменной нет, и там узел пропускается ЧЕСТНО, с
названной причиной. Это объявленная граница, а не дыра.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters import doc_consumer
from corecrm.adapters.db.uow import Database
from corecrm.adapters.doc_consumer import DocOutcome
from corecrm.adapters.document_worker import ParsedDocument, ParsedPage, ParseReport
from corecrm.app.documents.intake import document_id
from corecrm.app.documents.report import STATE_CLEAN, STATE_FAILED
from tests.conftest import tesseract_absent_reason
from tests.integration import test_auth, test_document_parse

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_document_parse.domain
owner = test_document_parse.owner
database = test_document_parse.database
store_root = test_document_parse.store_root
client = test_document_parse.client
attached = test_document_parse.attached
deps_with = test_document_parse.deps_with

REPO: Final[Path] = Path(__file__).resolve().parents[3]

#: Скан без текстового слоя из золотого набора: две страницы, у обеих ноль
#: символов у движка. Класс `scan_no_text_layer` назван замером в `ocr_classes`,
#: а не выбран этим узлом.
SCAN_PDF: Final[Path] = (
    Path(__file__).resolve().parents[1] / "eval" / "golden_pages" / "files" / "contract-scan-01.pdf"
)

#: Интерпретатор ОКРУЖЕНИЯ ВОРКЕРА. Путь вычисляется, а не задаётся: раскладка
#: ``.venv`` разная на Windows и на POSIX, и захардкоженная ветка сделала бы узел
#: непрогоняемым на половине машин молча.
_WORKER_PYTHON: Final[tuple[Path, ...]] = (
    REPO / "worker" / ".venv" / "Scripts" / "python.exe",
    REPO / "worker" / ".venv" / "bin" / "python",
)

#: Программа подпроцесса: разобрать файл НАСТОЯЩИМ разбором и отдать JSON.
#:
#: Печатается ровно то, что нужно бэкендовому DTO, и ничего сверх: сетки таблиц
#: в ``ParsedDocument`` бэкенда нет, и тащить их через границу значило бы
#: объявить поле, которое некому прочитать.
_PARSE_PROGRAM: Final = """
import json, sys
from pathlib import Path
from corecrm_worker.parse import parse_document

parsed = parse_document(Path(sys.argv[1]))
json.dump(
    {
        "pages": [
            {"page": p.page, "text": p.text, "approx": p.approx, "ocr": p.ocr}
            for p in parsed.pages
        ],
        "report": {
            "pages_total": parsed.report.pages_total,
            "pages_with_text": parsed.report.pages_with_text,
            "pages_without_text": parsed.report.pages_without_text,
            "tables_found": parsed.report.tables_found,
            "pipeline_version": parsed.report.pipeline_version,
            "approximate_pages": parsed.report.approximate_pages,
            "pages_ocr": parsed.report.pages_ocr,
        },
    },
    sys.stdout,
)
"""


def worker_python() -> Path | None:
    """Интерпретатор окружения воркера, если он собран. Иначе ``None``."""
    for candidate in _WORKER_PYTHON:
        if candidate.is_file():
            return candidate
    return None


class RealWorkerParser:
    """Разбор НАСТОЯЩИМ конвейером — подпроцессом в окружении воркера.

    Форма та же, что у ``FakeParser`` соседнего модуля, и это намеренно: узел
    подменяет ИСТОЧНИК страниц, а не путь записи. Всё, что после разбора —
    страницы, фрагменты, отчёт, состояние, событие, — идёт продуктовым кодом.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls = 0

    async def parse(self, *, tenant_id: uuid.UUID, content_hash: str) -> ParsedDocument:
        self.calls += 1
        interpreter = worker_python()
        assert interpreter is not None, "окружение воркера не собрано: uv sync в worker/"
        completed = subprocess.run(  # интерпретатор из дерева, аргумент собран узлом
            [str(interpreter), "-c", _PARSE_PROGRAM, str(self.path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(REPO / "worker"),
            check=False,
        )
        assert completed.returncode == 0, (
            f"разбор в окружении воркера не состоялся ({completed.returncode}):\n"
            f"{completed.stderr[-2000:]}"
        )
        payload: dict[str, Any] = json.loads(completed.stdout)
        report = payload["report"]
        return ParsedDocument(
            pages=tuple(
                ParsedPage(
                    page=int(page["page"]),
                    text=str(page["text"]),
                    approx=bool(page["approx"]),
                    ocr=bool(page["ocr"]),
                )
                for page in payload["pages"]
            ),
            report=ParseReport(
                pages_total=int(report["pages_total"]),
                pages_with_text=int(report["pages_with_text"]),
                pages_without_text=int(report["pages_without_text"]),
                tables_found=int(report["tables_found"]),
                pipeline_version=str(report["pipeline_version"]),
                approximate_pages=bool(report["approximate_pages"]),
                pages_ocr=int(report["pages_ocr"]),
            ),
        )


def _requirements() -> None:
    """Обстановка узла: бинарь и собранное окружение воркера.

    Причина бинаря — ТА ЖЕ строка, которую промотирует ``conftest``. Своя копия
    текста здесь разошлась бы с набором причин на первой же правке, и пропуск
    перестал бы краснеть, оставшись на вид тем же.
    """
    if shutil.which("tesseract") is None:
        pytest.skip(tesseract_absent_reason())
    if worker_python() is None:
        pytest.skip(
            "окружение воркера не собрано: настоящий разбор звать нечем. "
            "Собрать: uv sync --project worker"
        )


@pytest.mark.slow
@pytest.mark.db
async def test_a_scan_reaches_the_feed_and_the_index_with_real_recognition(
    client: AsyncClient,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Скан даёт фрагменты в индексе, состояние не ``failed``, текст — на странице.

    Три утверждения, и ни одно не выводится из другого:

    1. фрагментов документа больше нуля — то есть по скану СТАЛО ЧЕМ отвечать;
    2. ``parse_state`` не ``failed`` — то есть документ участвует в ответах, а
       не помечен непрочитанным;
    3. текст распознанной страницы лежит в ``app.document_page`` — то есть
       координата цитаты у скана существует так же, как у договора со слоем.

    До плана ``08-05`` тот же документ давал ноль фрагментов и ``failed``:
    страницы не было в выдаче движка вовсе. Узел различает «скан лежит в ленте»
    и «скан отвечает».
    """
    _requirements()
    trigger, _client_id, content_hash = await attached(
        client, owner, domain, "Скан договора.pdf", payload=SCAN_PDF.read_bytes()
    )
    target = document_id(domain.tenant_id, content_hash)

    parser = RealWorkerParser(SCAN_PDF)
    outcome = await doc_consumer.parse_one(trigger, deps_with(database, parser))
    assert outcome is DocOutcome.RECORDED, outcome
    assert parser.calls == 1

    state, report = test_document_parse.rows_of(
        owner,
        "select parse_state, parse_report from app.document where id = %s",
        target,
    )[0]
    assert state != STATE_FAILED, (
        f"скан по-прежнему объявлен неразобранным: {state}, отчёт {report}. "
        "До этого плана здесь стояло ровно это — и именно оно означало, что "
        "вторая половина критерия 1 не закрыта"
    )
    assert state == STATE_CLEAN, f"часть страниц скана осталась без текста: {report}"
    assert isinstance(report, dict)
    assert report["pages_ocr"] == report["pages_total"] > 0, report
    assert report["pages_without_text"] == 0, report

    pages = test_document_parse.rows_of(
        owner,
        "select page, length(text) from app.document_page where document_id = %s order by page",
        target,
    )
    assert [row[0] for row in pages] == list(range(1, report["pages_total"] + 1)), (
        f"страницы скана доехали не все: {pages}"
    )
    assert all(row[1] > 0 for row in pages), f"страница скана приехала пустой: {pages}"

    spans = test_document_parse.rows_of(
        owner,
        "select id, page, char_from from public.content_span"
        " where tenant_id = %s and source_kind = 'document' order by ord",
        domain.tenant_id,
    )
    assert spans, (
        "фрагментов документа нет вовсе: скан доехал до ленты и не доехал до индекса — "
        "ровно то состояние, ради выхода из которого написан этот план"
    )
    assert all(row[1] is not None for row in spans), "фрагмент скана без страницы"

    # Согласие координат — тем же запросом, что у договора со слоем: у скана оно
    # не должно держаться хуже только потому, что текст приехал распознаванием.
    mismatched = test_document_parse.rows_of(
        owner,
        "select s.id, s.page, s.char_from from public.content_span s"
        " where s.tenant_id = %s and s.source_kind = 'document'"
        "   and not exists ("
        "     select 1 from app.document_page p"
        "      where p.document_id = %s and p.page = s.page"
        "        and s.char_from >= p.char_from"
        "        and s.char_from < p.char_from + length(p.text))",
        domain.tenant_id,
        target,
    )
    assert mismatched == [], f"координаты фрагментов скана не попали в свои страницы: {mismatched}"


def test_the_reason_this_node_skips_by_is_the_one_the_harness_promotes() -> None:
    """Пропуск этого узла ОБЯЗАН краснеть под ``CORECRM_EVAL_REQUIRE_LIVE``.

    Узел без базы и без бинаря: он спрашивает не про разбор, а про ПРОВОДКУ
    механизма. Без него обещание «не имеет права пропускаться молча» осталось бы
    прозой — ровно тем классом дефекта, который однажды уже спрятал вторую
    половину критерия 1.

    Сверка идёт точным равенством, потому что точным равенством сверяет и сам
    механизм: подстрока однажды поймала бы чужой пропуск, и красный стал бы не
    про то.
    """
    from tests.conftest import (
        EVAL_REQUIRE_LIVE_ENV,
        promote_skip_to_failure,
        service_absent_reasons,
    )

    reason = tesseract_absent_reason()
    assert reason in service_absent_reasons(), (
        "причина, по которой этот узел пропускается, не входит в набор "
        "промотируемых — значит его непрогон выглядит как прогон"
    )
    assert promote_skip_to_failure(reason, {EVAL_REQUIRE_LIVE_ENV: "1"}) is not None
    assert promote_skip_to_failure(reason, {}) is None

    # Вторая половина: ЧУЖОЙ пропуск красным НЕ становится. Точное равенство
    # заведено ради этого, и без узла оно недоказуемо.
    foreign = "docker не найден в PATH — контур поднимать нечем (состояние машины, не дефект)"
    assert promote_skip_to_failure(foreign, {EVAL_REQUIRE_LIVE_ENV: "1"}) is None


def test_the_worker_environment_is_the_only_place_the_real_parse_is_called_from() -> None:
    """Настоящий разбор зовётся ИЗ ОКРУЖЕНИЯ ВОРКЕРА, а не импортом сюда.

    ``D-16`` — не стилистика: движок и бэкенд не ставятся в одно окружение, и
    импорт ``corecrm_worker`` отсюда просто не состоится. Узел утверждает это
    прямо, чтобы следующая правка не «упростила» подпроцесс до импорта и не
    обнаружила границу отказом сборки на чужой машине.
    """
    assert "corecrm_worker" not in sys.modules, (
        "пакет воркера импортирован в процесс бэкенда — граница D-16 нарушена"
    )
    with pytest.raises(ImportError):
        __import__("corecrm_worker.parse")
