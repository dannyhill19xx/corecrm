"""Канал разбора документа к воркеру. Четвёртое и последнее место ``httpx``.

**Почему четвёртый клиент, а не метод у одного из трёх.** Список ``httpx``
закрыт узлом (``tests/integration/test_agent_process.py``), и закрытость себя
уже оправдала: канал Telegram приехал в него КРАСНЫМ, а не был дописан заранее.
Четвёртое вхождение приехало тем же путём и по той же причине, что второе: у
разбора своя физика и свой потребитель.

``worker_client.py`` обслуживает вопрос ЧЕЛОВЕКА и рвёт соединение, когда
читатель ушёл. ``agent_worker.py`` обслуживает ход агента: 8.3–67.1 с на
обращение, три обращения на ход. Разбор — фоновая работа по событию: он стоит в
той же очереди к модели и НИЖЕ обоих, то есть его ожидание складывается из
чужой работы целиком. Слить его с каналом агента значило бы дать ходу агента
таймаут разбора либо разбору — таймаут хода, и первый же документ, вставший за
живым ходом, оборвался бы по причине, не имеющей к нему отношения.

**Форма владения ресурсом — та же, что у двух соседей**, и по тем же трём
причинам: наружу отдаётся объект с методами, клиент лежит в приватном
``__``-атрибуте, адрес берётся из ``get_settings()``, а не принимается
аргументом. Куда ходит процесс — это топология контура, а не параметр вызова.

**Отказ НИКОГДА не превращается в разобранный документ.** 404, закрытый порт,
молчащая сеть, неразбираемое тело — всё это :class:`DocumentParseFailed` с
машинным именем причины, и состояние документа выводится из него, а не из
пустого отчёта. Свернуть отказ в «разобрали, страниц не нашлось» значило бы
сделать сломанный канал неотличимым от скана без текстового слоя — а лечатся
они противоположным.

**ЧИСЛА ЗДЕСЬ НЕ ЗНАЧАТ НИЧЕГО, И ЭТО РЕШЕНИЕ.** Адаптер везёт
``pages_total``, ``pages_without_text`` и версию конвейера как ЧИСЛА; что они
означают — «разобран чисто», «частично» или «не разобран» — выводит слой
``app`` одним порогом (``D-05``, план ``08-04`` задача 2). Решить это здесь
значило бы завести второй дом состояния: адаптер сказал бы одно, порог —
другое, и разошлись бы они на той единственной паре, ради которой порог и
существует.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import httpx

from corecrm.logging import get_logger
from corecrm.settings import get_settings

__all__ = [
    "PARSE_PATH",
    "PARSE_TIMEOUT_SECONDS",
    "DocumentParseFailed",
    "DocumentWorkerClient",
    "ParseReport",
    "ParsedDocument",
    "ParsedPage",
    "document_parser",
    "document_parser_available",
]

log = get_logger("corecrm.documents.channel")

#: Ручка разбора одного документа (план ``08-04``).
#:
#: **Объявлен здесь ВТОРОЙ раз** (первый — ``corecrm_worker.http.PARSE_PATH``),
#: и свести их в одно место нечем: пакеты не импортируют друг друга по
#: построению (``D-16``). Та же оговорка, что у ``DECIDE_PATH`` в
#: ``agent_worker.py`` и у ``STREAM_PATH`` в клиенте ASK.
#:
#: **Но здесь оговорки НЕ ДОСТАТОЧНО, и у пары стоит прибор.** Про ``DECIDE_PATH``
#: сказано «расхождение не тихое — оно даёт 404 на первом же ходе», и это правда:
#: ход агента идёт по письму и виден сразу. Разбор идёт ФОНОМ по событию, его
#: 404 не увидит никто, а документ останется в состоянии ``parsing`` навсегда —
#: и через неделю это прочтут как «загрузка сломалась». Пару сводит
#: ``tests/boundary/test_worker_path_parity.py`` разбором исходников ОБОИХ
#: деревьев плюс канарейка на подсаженном расхождении.
PARSE_PATH: Final = "/internal/documents/parse"

#: Сколько ждать ответа воркера на разбор одного документа, секунды.
#:
#: **Число выведено из очереди, а не из длительности работы.** Собственная
#: работа разбора ограничена потолком страниц: 2000 страниц при измеренных 55.5
#: страниц/с — это ~36 с. Но слот к модели один на контур, разбор стоит в нём
#: НИЖЕ вопроса человека и ниже хода агента, и до начала работы документ ждёт
#: ровно столько, сколько длится чужая. Ход агента ждёт своего ответа
#: :data:`~corecrm.adapters.agent_worker.TURN_TIMEOUT_SECONDS` = 600 с; клиент,
#: более строгий, обрывал бы документ, который просто стоит в очереди, и симптом
#: читался бы как «разбор не работает», а не «очередь занята».
#:
#: 660 = 600 (чужая работа впереди) + 60 (свои ~36 с с запасом). Соотношение
#: держит узел, импортирующий ОБЕ величины, а не этот абзац.
PARSE_TIMEOUT_SECONDS: Final = 660.0

#: Установление соединения внутри сети контура — дело миллисекунд. Короткий
#: connect отличает «воркера нет» от «воркер занят»: первое обязано отказать
#: сразу, второе — ждать столько, сколько объявлено выше. То же число, что у
#: канала агента.
_CONNECT_TIMEOUT: Final = 10.0

#: Печатается процессом разбора, когда адреса воркера нет. Ни адреса, ни пути:
#: строка уезжает в лог, а лог читают не только те, кому положено знать
#: топологию контура.
PARSE_CHANNEL_NOTICE: Final = (
    "document parsing disabled: the query worker address is not configured; "
    "uploaded documents will stay unparsed"
)

#: Машинное имя отказа, которого воркер не называл: сеть, закрытый порт,
#: нечитаемое тело. Отдельное от четырёх имён воркера намеренно — «воркер
#: сказал, что файл битый» и «воркера нет» чинятся в разных местах.
UNREACHABLE: Final = "worker-unreachable"


class DocumentParseFailed(RuntimeError):
    """Разбор не состоялся. ``status`` — машинное имя причины.

    Наследник ``RuntimeError``, а не порт-уровневого типа: ловит его КОНСЮМЕР,
    живущий в ``adapters`` рядом, и портового объявления для этого не требуется.
    Когда разбор понадобится слою ``app`` (а он понадобится, если появится
    ручка «разобрать заново»), тип переедет в ``app/ports.py`` вместе с
    объявлением порта — сейчас это было бы объявление без второго читателя.
    """

    def __init__(self, status: str, detail: str) -> None:
        super().__init__(f"[{status}] {detail}")
        self.status = status
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """Страница документа: номер, текст и признание в приблизительности номера."""

    page: int
    text: str

    #: Нумерация приблизительная. У формата без физических страниц её ставит
    #: разбор; потерять признак по дороге значит показать псевдостраницу
    #: настоящей, то есть соврать про адрес цитаты (Ловушка 3 замера ``08-02``).
    approx: bool

    #: Текст получен РАСПОЗНАВАНИЕМ (план ``08-05``). Умолчание ``False``, чтобы
    #: воркер поставки без бинаря не ломал форму ответа: отсутствие ключа там
    #: означает «распознавания не было», а не «ответ не той формы».
    ocr: bool = False


@dataclass(frozen=True, slots=True)
class ParseReport:
    """Числа разбора. Их ЗНАЧЕНИЕ выводит ``app``, а не этот модуль."""

    pages_total: int
    pages_with_text: int
    pages_without_text: int
    tables_found: int
    pipeline_version: str
    approximate_pages: bool

    #: Сколько страниц прошло распознавание (план ``08-05``).
    pages_ocr: int = 0


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    pages: tuple[ParsedPage, ...]
    report: ParseReport


def document_parser_available() -> bool:
    """Настроен ли путь к воркеру. Переключателя у этого нет.

    Функция, а не константа: процесс спрашивает про СОСТОЯНИЕ, и появление
    второго источника адреса не потребует править места вызова. Та же форма, что
    у ``agent_worker.agent_channel_available`` и ``outbox.relay_enabled``.
    """
    return bool(get_settings().worker_url.strip())


class DocumentWorkerClient:
    """Один метод: разобрать документ по адресу его байтов.

    Байтов клиент не видит и видеть не должен: они лежат в файловом хранилище
    контура, смонтированном ОБОИМ процессам одним томом, и адресуются
    содержимым (``D-08``). Гонять двадцать мегабайт по HTTP между двумя
    процессами одной машины ради того, что оба и так читают с диска, значило бы
    заплатить памятью за симметрию с чужими протоколами.
    """

    __slots__ = ("__base_url", "__http")

    def __init__(self) -> None:
        base_url = get_settings().worker_url.strip()
        if not base_url:
            # Явное падение, а не «походим на localhost». Умолчание адресом
            # означало бы, что содержимое договора уедет туда, куда случайно
            # ответят по этому порту.
            raise DocumentParseFailed(
                UNREACHABLE,
                "CORECRM_WORKER_URL не задан: документ разбирать нечем. "
                "Отсутствие настройки объявляется явно, а не подменяется localhost.",
            )
        self.__base_url = base_url.rstrip("/")
        self.__http = httpx.AsyncClient(
            timeout=httpx.Timeout(PARSE_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT),
        )

    def read_timeout(self) -> float:
        """Сколько живой клиент действительно ждёт ответа, секунды.

        Существует ради узла, и тот же довод, что у канала агента: константа,
        которую никто не передал в ``httpx.Timeout``, — это комментарий, и она
        осталась бы зелёной ровно в том рефакторинге, ради которого узел стоит.
        """
        return float(self.__http.timeout.read or 0.0)

    async def aclose(self) -> None:
        await self.__http.aclose()

    async def parse(self, *, tenant_id: UUID, content_hash: str) -> ParsedDocument:
        """Разобрать документ. Отказ — исключение, а не пустой документ."""
        payload = await self._post(
            PARSE_PATH, {"tenant_id": str(tenant_id), "content_hash": content_hash}
        )
        try:
            report = payload["report"]
            pages = payload["pages"]
            if not isinstance(pages, list) or not isinstance(report, Mapping):
                raise TypeError("страницы не списком либо отчёт не объектом")
            return ParsedDocument(
                pages=tuple(
                    ParsedPage(
                        page=int(page["page"]),
                        text=str(page["text"]),
                        approx=bool(page["approx"]),
                        ocr=bool(page.get("ocr", False)),
                    )
                    for page in pages
                ),
                report=ParseReport(
                    pages_total=int(report["pages_total"]),
                    pages_with_text=int(report["pages_with_text"]),
                    pages_without_text=int(report["pages_without_text"]),
                    tables_found=int(report["tables_found"]),
                    pipeline_version=str(report["pipeline_version"]),
                    approximate_pages=bool(report["approximate_pages"]),
                    pages_ocr=int(report.get("pages_ocr", 0)),
                ),
            )
        except (KeyError, TypeError, ValueError) as broken:
            # Ответ не той формы — это отказ КАНАЛА, а не разобранный документ с
            # пустым отчётом: последнее выглядело бы как «документ без текста».
            raise DocumentParseFailed(
                UNREACHABLE, f"ответ разбора не той формы: {type(broken).__name__} {broken}"
            ) from broken

    async def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Одно обращение к внутренней поверхности воркера.

        Единственное место модуля, где случается сеть, и единственное, где отказ
        превращается в объявленный тип. Тело отказа читается ровно на одно поле
        — машинное имя состояния: ``detail`` воркера называет пути и переменные
        окружения, и им незачем ехать даже в лог этого процесса.
        """
        try:
            response = await self.__http.post(f"{self.__base_url}{path}", json=dict(payload))
        except httpx.HTTPError as broken:
            # Адрес воркера входит в текст любой сетевой ошибки `httpx`; наружу
            # уезжает только имя класса исключения.
            log.warning("documents.channel.unreachable", path=path, error=type(broken).__name__)
            raise DocumentParseFailed(
                UNREACHABLE, f"воркер недоступен: {type(broken).__name__}"
            ) from broken

        if response.status_code >= 400:
            status = _status_of(response.text)
            log.warning(
                "documents.channel.refused", path=path, code=response.status_code, status=status
            )
            raise DocumentParseFailed(status, f"воркер ответил {response.status_code}")

        try:
            body = response.json()
        except ValueError as unreadable:
            raise DocumentParseFailed(
                UNREACHABLE, f"воркер ответил телом, которое не разбирается: {unreadable!r}"
            ) from unreadable
        if not isinstance(body, dict):
            raise DocumentParseFailed(UNREACHABLE, "воркер ответил не объектом")
        return body


def _status_of(body: str) -> str:
    """Машинное имя состояния из ответа воркера, или :data:`UNREACHABLE`.

    Читается ТОЛЬКО поле ``status`` — короткий код вида ``document-not-stored``.
    Поле ``detail`` не берётся намеренно: там текст, который писал воркер, и он
    называет пути в файловой системе контура.
    """
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return UNREACHABLE
    status = parsed.get("status") if isinstance(parsed, dict) else None
    return str(status) if isinstance(status, str) else UNREACHABLE


@asynccontextmanager
async def document_parser() -> AsyncIterator[DocumentWorkerClient]:
    """Клиент на время жизни процесса разбора, закрываемый выходом из контекста.

    Один на процесс, как у агента, а не один на документ, как у ASK: консюмер
    разбирает документы подряд, и новое соединение на каждый стоило бы установки
    там, где очередь на том конце всё равно обслуживает по одному.
    """
    client = DocumentWorkerClient()
    try:
        yield client
    finally:
        await client.aclose()
