"""Отчёты: фиксированные срезы Экрана 40. Только ``GET``.

Форма — ``api/deals.py`` и ``api/pipeline.py`` дословно: ``_authorize`` первой
строкой, ``database.unit_of_work(profile.actor)`` (он и ставит ``SET LOCAL
app.tenant_id``), возврат модели ЗАПРОСА без перекладывания полей.
``response_model`` объявлен моделью запроса, а не отдельной моделью роутера:
вторая модель на границе — это второе объявление контракта.

МУТАЦИЙ ЗДЕСЬ НЕТ ПО ПОСТРОЕНИЮ
-------------------------------

Срез ничего не меняет, и ни одна команда через этот роутер не ездит: команды
получают свои адреса из реестра (``api/commands.py``). Поверхность, у которой
нет ни одного ``POST``, нельзя использовать для правки — это свойство
конструкции, а не проверка.

ПРАВО — ``client:read``, ТО ЖЕ, ЧТО У ДОСКИ
-------------------------------------------

Срез — это те же сделки, сложенные по стадиям, и видит его каждый, кто видит
карточки. Скоуп видимости внутри среза держит ЗАПРОС (``join public.client``
под RESTRICTIVE-политикой), а не право: отдельное право «читать отчёты» было бы
декоративным — оно создавало бы ложное представление о рубеже, ничего не
ограничивая (дословный довод ``api/deals.py``). Новое право потребовало бы
ревизии, backfill'а и сдвига трёх пиннингов ради нуля различий в модели прав.

ВЫГРУЗКА ТРЁХ СРЕЗОВ В ФАЙЛ (``DATA-05``, закрытие ``D-10-35``)
---------------------------------------------------------------

Три ручки ``…/export`` рядом с тремя ручками чтения. Ни дом формата, ни дом
потока здесь не заводятся: файл собирает ``api/clients.py::csv_download`` —
то же единственное место продукта, где транзакция держится ВСЁ ВРЕМЯ ОТДАЧИ
ТЕЛА, потому что ``set_config('app.tenant_id', …, is_local=true)`` действует
ровно одну транзакцию. Вторая сборка ответа-файла здесь означала бы второй
дом этого рубежа, а он теряется МОЛЧА: пустой файл либо чужие строки при
``200`` и правильных заголовках.

**Право — ТО ЖЕ, что у чтения среза** (``client:read``), и скоуп тот же:
запросы выгрузки приклеены к тем же CTE, что читает экран, поэтому проба
срывом ``join`` → ``left join`` красит их вместе с чтением.

**Окно считает БАЗА и считает его ОДИН раз** — ``report_window`` в отдельной
короткой транзакции ДО потока. Дальше границы едут в запрос уже значениями,
поэтому разойтись с прочитанными строками они не могут. Окно при этом есть
ровно у ОДНОГО среза из трёх — у «Активности» («видит активность ЗА ПЕРИОД»,
``REPORT-02``); «Воронка» и «Нагрузка» суть снимки, и день снимка считает
``now()`` внутри их собственного оператора.

ПРЕСЕТОВ ПЕРИОДА НА СЕРВЕРЕ НЕТ
--------------------------------

«За неделю», «за месяц», «за квартал» — это ДВЕ ДАТЫ, которые считает экран и
присылает явно. Пресет, заведённый параметром ручки, стал бы вторым местом, где
решается, что такое «месяц»: первое — маска «ДД.ММ.ГГГГ» на экране, — и два
места разошлись бы молча на первой правке. Границы при этом считает БАЗА
(:func:`~corecrm.app.queries.reports.report_window`): дата становится моментом
только вместе с поясом, и пояс процесса был бы вторым источником времени рядом
с часами базы.

Неверная дата отвергается рубежом типов FastAPI — ``422`` с указанием
параметра, а не ``500``: экран печатает на него существующий
``FIELD_ERROR_DATE`` (состояние 5 Экрана 40).
"""

from __future__ import annotations

from datetime import date
from typing import Final

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse

from corecrm.api.clients import (
    FORBIDDEN_DETAIL,
    NOT_FOUND_DETAIL,
    busy_denial,
    csv_download,
)
from corecrm.api.deps import Session, get_database
from corecrm.app.authz import Forbidden, require_capability
from corecrm.app.exports import TooManyExports
from corecrm.app.ports import UnitOfWork
from corecrm.app.queries.reports import (
    ActivitySlice,
    FunnelSlice,
    InvertedWindow,
    LoadSlice,
    Window,
    activity,
    activity_export,
    funnel,
    funnel_export,
    load,
    load_export,
    report_window,
)
from corecrm.domain.access import capability

__all__ = ["READ_REPORTS", "router"]

router = APIRouter(tags=["reports"])

#: Право поверхности — довод в докстроке модуля.
READ_REPORTS: Final = capability("client:read")

#: Отказ по перевёрнутому диапазону — СЛОВОМ и по-русски (``IN-02``).
#: Границы в тексте не называются: они приехали от спрашивающего, и повторять
#: их обратно незачем — он их и набрал.
INVERTED_WINDOW_DETAIL: Final = "Начало периода позже его конца"


def _authorize(profile: Session, command: str) -> None:
    """Пропустить или отказать. Проверка идёт ДО обращения к домену."""
    try:
        require_capability(profile.actor, READ_REPORTS, command=command)
    except Forbidden as denial:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=FORBIDDEN_DETAIL
        ) from denial


async def _window(uow: UnitOfWork, *, since: date | None, until: date | None) -> Window:
    """Окно среза или ``400``. Один дом отказа на ОБЕ ручки «Активности».

    Отказ живёт здесь, а не в каждой ручке: два ``try/except`` подряд — это два
    места, где текст и код ответа могут разойтись, и первым разойдётся тот,
    который припишут третьим. Ручка выгрузки ходит МИМО экрана, поэтому
    проверка обязана стоять на сервере, а не в ``ReportsLayout`` (``IN-02``).

    **Читателей было четыре, стало два** (2026-09-28): «Воронка» стала снимком
    и окна не принимает ни одной из двух своих ручек. Функция остаётся общей, а
    не переезжает в тело ручки: третий срез с периодом завели бы мимо неё.
    """
    try:
        return await report_window(uow, since=since, until=until)
    except InvertedWindow as inverted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=INVERTED_WINDOW_DETAIL
        ) from inverted


@router.get("/api/reports/funnel", response_model=FunnelSlice)
async def report_funnel(profile: Session) -> FunnelSlice:
    """Срез «Воронка»: что на каких стадиях, сколько висит, где нет активности.

    **Границ периода ручка НЕ принимает**, и это решение, а не пропуск.
    ``REPORT-01`` периода не называет ни словом: «N дней» в нём — порог тишины,
    а не окно наблюдения. Параметры ``since``/``until`` стояли здесь до
    2026-09-28 и отбирали сделки по дате рождения; верификация фазы сняла на
    умолчательном окне ШЕСТЬ СТРОК НУЛЕЙ при 560 живых сделках контура. День
    снимка едет полем ``observed_at`` и считает его база — та же форма, что у
    ``GET /api/reports/load``, и тот же довод.

    ``404`` — воронки у тенанта нет (состояние контура до ``corecrm pipeline
    init``), та же форма отказа, что у доски. Воронка без сделок отказом НЕ
    является: она отвечает ``200`` со строками стадий и нулями — «сделок нет
    вовсе» и «на этой стадии ничего нет» суть разные состояния экрана (2 и 3
    § Экрана 40), и различить их обязан ответ, а не браузер.
    """
    _authorize(profile, "reports.funnel")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        found = await funnel(connection)

    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    return found


@router.get("/api/reports/activity", response_model=ActivitySlice)
async def report_activity(
    profile: Session,
    since: date | None = None,
    until: date | None = None,
) -> ActivitySlice:
    """Срез «Активность»: что случилось за период и из чего состоит переписка.

    **``404`` здесь нет, и это решение, а не пропуск.** У «Воронки» отказ
    означает состояние контура до ``corecrm pipeline init`` — воронки нет как
    объекта. У «Активности» предпосылки такого рода не существует: пустой период
    есть наблюдение, и отвечает он ``200`` со строками нулей (состояние 2
    Экрана 40). Отказ на границе унёс бы различие между «ничего не было» и
    «сломалось» — а различить их обязан ответ, а не браузер.

    Окно и срез читаются в ОДНОЙ транзакции по тому же доводу, что у «Воронки»:
    границы, посчитанные одной транзакцией, и записи, прочитанные другой,
    разошлись бы ровно на границе периода.
    """
    _authorize(profile, "reports.activity")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        window = await _window(connection, since=since, until=until)
        return await activity(connection, window)


@router.get("/api/reports/load", response_model=LoadSlice)
async def report_load(profile: Session) -> LoadSlice:
    """Срез «Нагрузка»: сколько на ком клиентов, сделок и задач.

    **Границ периода ручка НЕ принимает**, и это решение, а не пропуск. Два
    других среза отвечают на вопрос «что случилось за период», этот — на вопрос
    «сколько на человеке СЕЙЧАС». Параметры ``since``/``until`` здесь были бы
    подписью, которой числа не подчиняются: «12 клиентов за март» означало бы
    приток марта, а подпись экрана говорит «клиентов». День снимка едет полем
    ``observed_at`` и считает его база.

    ``404`` нет: пустой список — состояние («спрашивающего нет в дереве»), а не
    отсутствие предмета. Одна строка — тоже законный ответ, и это состояние 4
    Экрана 40; числа «показано 1 из 4» в ответе нет ни одного.
    """
    _authorize(profile, "reports.load")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        return await load(connection)


@router.get("/api/reports/funnel/export")
async def report_funnel_export(profile: Session) -> StreamingResponse:
    """«Выгрузить в файл» среза «Воронка» (Экран 40, ``DATA-05``).

    **Параметры — ТЕ ЖЕ, что у чтения, и ни одного сверх** (``P10-26``): у
    чтения их нет ни одного, значит нет и здесь. Параметр ``since`` у выгрузки
    среза, который периода не принимает, был бы подписью, которой числа не
    подчиняются, — дословно тот же довод, что у выгрузки «Нагрузки». День
    снимка печатается первой колонкой файла.

    **``404`` здесь НЕТ, и это решение.** У чтения он означает «воронки у
    тенанта нет» (состояние контура до ``corecrm pipeline init``); выгрузка в
    том же состоянии отдаёт файл из одного заголовка. Кнопки на экране, который
    ответил ``404``, не существует — состояние достижимо только прямым
    обращением к адресу, и пустой файл там честнее отказа: он говорит ровно то,
    что есть, — строк нет.

    ``response_model`` не объявлен намеренно: тело — файл, а не модель, и
    выдуманная схема ответа уехала бы в OpenAPI и в типы браузера.
    """
    _authorize(profile, "reports.funnel.export")

    try:
        return csv_download(get_database(), profile.actor, funnel_export())
    except TooManyExports as busy:
        raise busy_denial() from busy


@router.get("/api/reports/activity/export")
async def report_activity_export(
    profile: Session,
    since: date | None = None,
    until: date | None = None,
) -> StreamingResponse:
    """«Выгрузить в файл» среза «Активность» (Экран 40, ``DATA-05``).

    **Уровни не смешиваются и в файле**: письмо одновременно является
    перепиской и приехало почтой, и один список сложил бы целое со своей
    частью. Уровень назван КОЛОНКОЙ — так различие живёт в данных, а не в
    пустой строке между блоками, которую разборщик не читает.
    """
    _authorize(profile, "reports.activity.export")

    database = get_database()
    async with database.unit_of_work(profile.actor) as connection:
        window = await _window(connection, since=since, until=until)

    try:
        return csv_download(database, profile.actor, activity_export(window))
    except TooManyExports as busy:
        raise busy_denial() from busy


@router.get("/api/reports/load/export")
async def report_load_export(profile: Session) -> StreamingResponse:
    """«Выгрузить в файл» среза «Нагрузка» (Экран 40, ``DATA-05``).

    **Границ периода ручка НЕ принимает**, ровно как чтение (``D-10-16``):
    четыре числа строки — снимок, и подпись периода над ними была бы ложью с
    точностью до дня. День снимка считает БАЗА и печатает его первой колонкой
    файла: снимок без названного дня несравним со вторым таким же.
    """
    _authorize(profile, "reports.load.export")

    try:
        return csv_download(get_database(), profile.actor, load_export())
    except TooManyExports as busy:
        raise busy_denial() from busy
