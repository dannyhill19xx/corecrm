"""Тема контура как читаемый факт — для ``GET /api/me`` и ``GET /api/tenant/logo`` (план ``12-09``).

UI-SPEC фазы 12 § «Данные, которые UI обязан получить», P12-15; решение владельца B2.

**Читателей два, и запросов два — намеренно.** Сессия (``/api/me``) спрашивает тему
при КАЖДОМ чтении сессии и получает метаданные: четыре значения акцента и
``{sha256, width, height}`` логотипа. Байты — до 256 КБ — ей не нужны: их отдаёт
отдельная ручка с адресом по содержимому, которую браузер кэширует навсегда
(P12-15). Один запрос на оба случая возил бы байты логотипа в каждое чтение
сессии.

**Тенант ставит RLS транзакции спрашивающего, И предикат GUC здесь** (``IN-B03``,
план ``12.1-24``). У ``app.tenant_config`` и ``app.tenant_logo`` политика
``using``/``with check`` по ``app.tenant_id`` с ``FORCE`` (ревизия ``0045``) — она
держит роль приложения. Но под владельцем (``BYPASSRLS``: сид, CLI) политики нет, и
``fetchone()`` без предиката отдавал строку СЛУЧАЙНОГО контура (``D-12-20``). Поэтому
у обоих запросов — та же форма, что у ``identity_keys._CONFIG_SQL`` и
``tenant_layer._ENABLED_SQL``: ``where c.tenant_id = nullif(current_setting('app.tenant_id',
true), '')::uuid``. Предикат читает ТОТ ЖЕ GUC, что и политика, — второго источника
правды о том, чей контур, он не заводит; без GUC темы нет. Соединение конфигурации с
байтами — по ПАРЕ ``(tenant_id, sha256)``, ровно по внешнему ключу ``tenant_config_logo_fk``.

**Отсутствие говорится ``None``, и у каждого из двух — одно отсутствие.** Строки
конфигурации нет или четыре колонки акцента пусты — акцента нет; колонки логотипа
пусты — логотипа нет. CHECK-и ``0045`` держат «все четыре или ни одного» у обоих
наборов, поэтому половинчатого ответа здесь не бывает.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, LiteralString

from corecrm.app.ports import UnitOfWork
from corecrm.app.theme.rules import Accent, LogoFacts

__all__ = ["LogoBytes", "TenantThemeFacts", "current_logo", "tenant_theme"]

_THEME_SQL: Final[LiteralString] = (
    "select accent_light, accent_foreground_light, accent_dark, accent_foreground_dark,"
    " logo_sha256, logo_mime, logo_width, logo_height"
    " from app.tenant_config c"
    " where c.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
)

_LOGO_SQL: Final[LiteralString] = (
    "select c.logo_sha256, l.mime, l.bytes"
    " from app.tenant_config c"
    " join app.tenant_logo l on l.tenant_id = c.tenant_id and l.sha256 = c.logo_sha256"
    " where c.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
)


@dataclass(frozen=True, slots=True)
class TenantThemeFacts:
    """Тема контура спрашивающего: акцент и метаданные логотипа, каждое — либо ``None``."""

    accent: Accent | None
    logo: LogoFacts | None


@dataclass(frozen=True, slots=True)
class LogoBytes:
    """Байты текущего логотипа контура, их хэш и СОХРАНЁННЫЙ тип (не догадка по байтам).

    Хэш — тот, что ``/api/me`` кладёт в адрес ``?v=``: по нему ручка решает, вправе ли ответ
    называться неизменным под этим адресом (WR-B03).
    """

    sha256: str
    mime: str
    data: bytes


async def tenant_theme(uow: UnitOfWork) -> TenantThemeFacts:
    """Тема контура спрашивающего. Нет строки конфигурации — темы нет."""
    cursor = await uow.execute(_THEME_SQL)
    row = await cursor.fetchone()
    if row is None:
        return TenantThemeFacts(accent=None, logo=None)
    light, light_text, dark, dark_text, sha256, mime, width, height = row
    accent = (
        None
        if light is None
        else Accent(
            accent_light=str(light),
            accent_foreground_light=str(light_text),
            accent_dark=str(dark),
            accent_foreground_dark=str(dark_text),
        )
    )
    logo = (
        None
        if sha256 is None
        else LogoFacts(sha256=str(sha256), mime=str(mime), width=int(width), height=int(height))
    )
    return TenantThemeFacts(accent=accent, logo=logo)


async def current_logo(uow: UnitOfWork) -> LogoBytes | None:
    """Байты логотипа, который тема контура называет СЕЙЧАС; ``None`` — логотипа нет.

    Байты прежних логотипов в ``app.tenant_logo`` остаются (строки неизменны), но
    наружу уходит только тот, на который указывает строка конфигурации: снятая тема
    логотипа не отдаёт.
    """
    cursor = await uow.execute(_LOGO_SQL)
    row = await cursor.fetchone()
    if row is None:
        return None
    sha256, mime, data = row
    return LogoBytes(sha256=str(sha256), mime=str(mime), data=bytes(data))
