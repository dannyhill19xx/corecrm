"""Читатели темы и логотипа отдают строку СВОЕГО контура и под сессией владельца (``IN-B03``).

План ``12.1-24``, ревью фазы 12, область B. ``identity_keys._CONFIG_SQL`` и
``tenant_layer._ENABLED_SQL`` с ``D-12-20`` читают строку конфигурации с предикатом
``where tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid``: под
владельцем (``BYPASSRLS``) ``fetchone()`` без предиката отдаёт строку СЛУЧАЙНОГО контура.
``tenant_theme._THEME_SQL`` и ``_LOGO_SQL`` читали ту же таблицу без предиката. Сегодня их
зовут только под ролью приложения (``/api/me``, ``/api/tenant/logo``) — первый же
вызывающий CLI или сид под владельцем получил бы тему и байты логотипа соседа.

Узлы ставят ОБОИМ контурам разные тему и логотип и читают под владельцем с GUC каждого из
двух: какую строку возьмёт ``fetchone()`` без предиката — случай, поэтому названы обе, и
каждая красит узел своим утверждением (форма узла ``D-12-20``). Обратная сторона — под ролью
приложения ответ прежний (держит политика RLS ``0045``).
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.queries.tenant_theme import current_logo, tenant_theme
from corecrm.seed import loader
from tests.integration import test_auth
from tests.unit import test_image_header as logos

Contour = test_auth.Contour
contour = test_auth.contour
neighbour = test_auth.neighbour
app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.db]

#: Две темы, различимые по каждому полю: акцент и логотип своего размера у каждого контура.
ACCENTS: Final = (
    ("#2d5bd1", "#ffffff", "#7aa5ff", "#111111"),
    ("#c0392b", "#ffffff", "#ff8a80", "#111111"),
)
LOGOS: Final = (logos.png(112, 24), logos.png(120, 24))
SIDES: Final = ((112, 24), (120, 24))


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца (``BYPASSRLS``) — то, каким ходят сид и CLI."""
    with psycopg.connect(migrated_db) as conn:
        yield conn


def _lay_theme(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, index: int) -> str:
    """Тема контура строкой конфигурации и байтами логотипа — владельцем; хэш логотипа."""
    data = LOGOS[index]
    sha = hashlib.sha256(data).hexdigest()
    width, height = SIDES[index]
    conn.execute(
        "insert into app.tenant_logo (tenant_id, sha256, mime, width, height, bytes)"
        " values (%s, %s, 'image/png', %s, %s, %s) on conflict do nothing",
        (tenant_id, sha, width, height, data),
    )
    conn.execute(
        "insert into app.tenant_config (tenant_id, accent_light, accent_foreground_light,"
        " accent_dark, accent_foreground_dark, logo_sha256, logo_mime, logo_width, logo_height)"
        " values (%s, %s, %s, %s, %s, %s, 'image/png', %s, %s)"
        " on conflict (tenant_id) do update set accent_light = excluded.accent_light,"
        " accent_foreground_light = excluded.accent_foreground_light,"
        " accent_dark = excluded.accent_dark,"
        " accent_foreground_dark = excluded.accent_foreground_dark,"
        " logo_sha256 = excluded.logo_sha256, logo_mime = excluded.logo_mime,"
        " logo_width = excluded.logo_width, logo_height = excluded.logo_height",
        (tenant_id, *ACCENTS[index], sha, width, height),
    )
    return sha


@pytest.fixture
def themed(
    migrated_db: str, contour: Contour, neighbour: Contour
) -> Iterator[tuple[Contour, Contour]]:
    """Оба контура с разными темами; после узла — строки темы сняты (контуры снимут фикстуры)."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        _lay_theme(conn, contour.tenant_id, 0)
        _lay_theme(conn, neighbour.tenant_id, 1)
    yield contour, neighbour
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        for laid in (contour, neighbour):
            conn.execute("delete from app.tenant_config where tenant_id = %s", (laid.tenant_id,))
            conn.execute("delete from app.tenant_logo where tenant_id = %s", (laid.tenant_id,))


def _accent_of(facts: object) -> tuple[str, str, str, str] | None:
    accent = getattr(facts, "accent", None)
    if accent is None:
        return None
    return (
        accent.accent_light,
        accent.accent_foreground_light,
        accent.accent_dark,
        accent.accent_foreground_dark,
    )


@pytest.mark.parametrize("index", [0, 1], ids=["contour", "neighbour"])
async def test_the_owner_session_reads_the_theme_of_the_contour_its_guc_names(
    owner: psycopg.Connection[TupleRow], themed: tuple[Contour, Contour], index: int
) -> None:
    laid = themed[index]
    with owner.transaction():
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(laid.tenant_id),))
        facts = await tenant_theme(loader._SeedUnitOfWork(owner))
    sha = hashlib.sha256(LOGOS[index]).hexdigest()
    assert facts.logo is not None and facts.logo.sha256 == sha, (
        f"сессия владельца с GUC контура №{index} получила логотип другого контура: {facts.logo}"
    )
    assert _accent_of(facts) == ACCENTS[index], (
        f"сессия владельца с GUC контура №{index} получила чужой акцент: {facts.accent}"
    )


@pytest.mark.parametrize("index", [0, 1], ids=["contour", "neighbour"])
async def test_the_owner_session_gets_the_logo_bytes_of_the_contour_its_guc_names(
    owner: psycopg.Connection[TupleRow], themed: tuple[Contour, Contour], index: int
) -> None:
    laid = themed[index]
    with owner.transaction():
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(laid.tenant_id),))
        logo = await current_logo(loader._SeedUnitOfWork(owner))
    assert logo is not None and logo.data == LOGOS[index], (
        f"сессия владельца с GUC контура №{index} получила байты логотипа другого контура"
    )


async def test_the_owner_session_without_a_tenant_reads_no_theme(
    owner: psycopg.Connection[TupleRow], themed: tuple[Contour, Contour]
) -> None:
    """Без GUC (сид, CLI до выбора контура) — темы нет, а не тема первого попавшегося."""
    with owner.transaction():
        facts = await tenant_theme(loader._SeedUnitOfWork(owner))
        logo = await current_logo(loader._SeedUnitOfWork(owner))
    assert facts.accent is None and facts.logo is None, facts
    assert logo is None


@pytest.mark.parametrize("index", [0, 1], ids=["contour", "neighbour"])
async def test_the_app_role_reads_its_own_theme_as_before(
    app_role_url: str, themed: tuple[Contour, Contour], index: int
) -> None:
    """Обратная сторона: роль приложения (RLS ``0045``) — свой контур, как и прежде."""
    laid = themed[index]
    with psycopg.connect(app_role_url) as conn, conn.transaction():
        conn.execute("select set_config('app.tenant_id', %s, true)", (str(laid.tenant_id),))
        facts = await tenant_theme(loader._SeedUnitOfWork(conn))
        logo = await current_logo(loader._SeedUnitOfWork(conn))
    assert _accent_of(facts) == ACCENTS[index]
    assert logo is not None and logo.data == LOGOS[index]
