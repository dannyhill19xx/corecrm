"""``GET /api/tenant/logo?v={sha256}`` — байты логотипа контура вошедшего (план ``12-09``).

UI-SPEC фазы 12 § «Данные, которые UI обязан получить», P12-15; решение владельца B2;
§ Density 8. Форма — ``api/telephony.py::recording_of_record``: байты отдаются через
ТОТ ЖЕ рубеж, что остальные чтения контура, — единицу работы сессии под RLS.

Пять свойств, и у каждого свой довод.

1. **Без сессии — 401** (зависимость :data:`~corecrm.api.deps.Session`). До входа
   логотип не узнать: бренд на экране входа сделал бы его оракулом существования
   контура (B2, T-12-09-02).
2. **Байты — только своего контура, и выбирает их RLS, а не адрес.** Запрос
   :func:`~corecrm.app.queries.tenant_theme.current_logo` идёт в транзакции
   вошедшего; политика ``app.tenant_logo`` (ревизия ``0045``) с ``FORCE`` не даёт
   прочитать чужую строку ни при каком параметре. Байтов параметр ``v`` НЕ выбирает:
   чтение «по ``sha256`` из ``v``» сделало бы адрес ключом выбора байтов, и вместе с
   ролью, обходящей RLS, отдало бы логотип соседа (проба срывом плана ``12-09``,
   T-12-09-01). ``v`` нужен кэшу браузера — адрес по содержимому позволяет кэшировать
   навсегда и сменить картинку сразу после смены файла (P12-15).
3. **Байты не исполняются браузером** (T-12-09-03): тип — СОХРАНЁННЫЙ при записи
   (PNG или WebP, SVG не принимается правилом ``12-08``), ``nosniff`` не даёт
   додумать тип, ``Content-Security-Policy: default-src 'none'`` гасит любое
   содержимое, открытое как документ. ``Cache-Control: private`` — ответ сессии
   не уходит в общий кэш прокси.
4. **Логотипа нет — 404 тем же текстом, что у остальных чтений** (``NOT_FOUND_DETAIL``,
   D-18): «у контура нет логотипа» и «логотип сняли» отвечают одинаково.
5. **Неизменным ответ называется только под адресом СВОИХ байтов** (WR-B03 = WR-F01).
   Ручка сверяет ``v`` с хэшем отданного логотипа — не для выбора, а для кэша: ``?v=A``,
   пришедший после смены логотипа на B (вкладка ещё держит старый ``/api/me``), или
   смена контура в соседней вкладке получили бы байты B под адресом A с ``immutable`` на
   год — и после возврата темы к A браузер показывал бы B. Поэтому несовпавший или
   отсутствующий ``v`` — те же байты своего контура с ``Cache-Control: no-store``
   (:data:`UNBOUND_LOGO_HEADERS`), а не 404 или перенаправление: картинка на экране
   верна СЕЙЧАС, слот логотипа не переходит в «не загрузился», и следующее чтение
   ``/api/me`` даёт адрес, который закэшируется честно.

**Отдельного права нет, и это решение.** Логотип — часть темы, которую уже получает
``GET /api/me`` любого вошедшего (``logo.sha256``); право на ручку было бы правом на
половину одного факта, и менеджер видел бы адрес картинки, которую ему не отдают.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query, Response, status

from corecrm.api.clients import NOT_FOUND_DETAIL
from corecrm.api.deps import Session, get_database
from corecrm.app.queries.tenant_theme import current_logo

__all__ = ["LOGO_HEADERS", "LOGO_PATH", "UNBOUND_LOGO_HEADERS", "router"]

#: Адрес ручки. Фронтенд держит ту же строку одной константой в ``lib/api.ts``.
LOGO_PATH: Final = "/api/tenant/logo"

#: Заголовки ответа с байтами — дословно UI-SPEC § «Данные…». Год кэша — предел
#: ``max-age``, и он честен: под адресом своего хэша байты не меняются.
LOGO_HEADERS: Final[dict[str, str]] = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=31536000, immutable",
    "Content-Security-Policy": "default-src 'none'",
}

#: Заголовки ответа, чей адрес НЕ называет отданные байты (``v`` нет или он не равен хэшу
#: текущего логотипа, WR-B03): те же два заголовка безопасности, кэша — никакого.
UNBOUND_LOGO_HEADERS: Final[dict[str, str]] = {
    **LOGO_HEADERS,
    "Cache-Control": "no-store",
}

router = APIRouter(tags=["tenant"])


@router.get(
    LOGO_PATH,
    response_class=Response,
    responses={
        status.HTTP_200_OK: {
            "content": {"image/png": {}, "image/webp": {}},
            "description": "Байты логотипа контура вошедшего, тип — сохранённый при записи",
        },
        status.HTTP_401_UNAUTHORIZED: {"description": "Сессии нет"},
        status.HTTP_404_NOT_FOUND: {"description": "У контура нет логотипа"},
    },
)
async def tenant_logo(
    profile: Session,
    v: Annotated[
        str | None,
        Query(
            description="sha256 логотипа из /api/me — адрес для кэша: байтов не выбирает; "
            "не равен хэшу текущего логотипа — ответ не кэшируется"
        ),
    ] = None,
) -> Response:
    """Логотип своего контура — байтами, с заголовками, которые не дают их исполнить."""
    # `v` байтов не выбирает (их выбирает RLS); он решает только, вправе ли ответ
    # называться неизменным под этим адресом (WR-B03).
    async with get_database().unit_of_work(profile.actor) as connection:
        found = await current_logo(connection)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL)
    headers = LOGO_HEADERS if v == found.sha256 else UNBOUND_LOGO_HEADERS
    return Response(content=found.data, media_type=found.mime, headers=headers)
