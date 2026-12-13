"""contour_slug_door: дверь «машинное имя занято» для отказа контуру, заложенному не проходом

Revision ID: 0053_contour_slug_door
Revises: 0052_interaction_link_indexes
Create Date: 2026-11-30

## Предмет — ``D-12-38`` (критерий 26 § Phase 12.1, план ``12.1-23``)

``corecrm tenant configure --slug X`` берёт контур по идентификатору, ВЫВЕДЕННОМУ из слага
пространством онбординга (``onboarding.contour_id_for``): прикладная роль под RLS видит в
``app.tenant`` только строку своего тенанта и искать контур по слагу не может (это решение,
докстрока ``contour_id_for``). У контура, положенного ``corecrm seed`` (демо-контур разработки,
демо-установка заказчика), идентификатор — от генератора сида, а не от слага, и проход печатал
«контура «demo» нет — проверьте машинное имя»: неправду о контуре, который есть и обслуживается.

Решение владельца (``12.1-CONTEXT.md`` § «Веса, остаток фазы 12»): такой контур файлом не
настраивается, проход отказывает строкой «контур «X» заложен не командой tenant create — файл к
нему не применяется», RUNBOOK называет ограничение. Чтобы ОТЛИЧИТЬ «заложен не проходом» от
«нет такого», проходу нужен один факт, недоступный ему под RLS: занят ли слаг какой-либо строкой
реестра.

## Дверь ``app.contour_slug_taken(text)`` — форма ``app.telephony_list()`` (``0048``)

``language sql``, ``security definer``, ``search_path`` закреплён; ``EXECUTE`` отозван у
``PUBLIC`` и выдан роли приложения. Возвращает ОДИН булев признак и ничего больше: ни
идентификатора, ни имени, ни надгробия. Только чтение.

**Это не новый оракул чужого слага.** Ровно тот же признак роль приложения уже получает от
вставки: ``tenant.create`` (``insert (id, slug, display_name, timezone)``, колоночный грант
``0047``) на занятом слаге падает констрейнтом ``tenant_slug_key`` и отвечает ``SLUG_TAKEN``.
Дверь отвечает тем же «занято / свободно» без попытки вставки, без триггера аудита реестра и без
отката к точке сохранения. Поверхность ``api`` дверь не зовёт; её единственный читатель — проход
``tenant configure`` (``app/tenants/configure.py::_read``), и только после того, как строка по
выведенному идентификатору не нашлась.

Признак «занято» при строке по выведенному идентификатору не нужен (её проход читает сам), а
без неё значит ровно «контур с этим слагом заложен не проходом онбординга»: проход кладёт строку
реестра ТОЛЬКО под ``contour_id_for(slug)``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0053_contour_slug_door"
down_revision: str | None = "0052_interaction_link_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Имя двери читают ``app/tenants/configure.py`` (проход) и ``test_db_guards.py`` (контракт
#: SECURITY DEFINER-функций). Полная сигнатура — для ``revoke``/``grant``/``drop``.
SLUG_TAKEN_DOOR = "app.contour_slug_taken"
SLUG_TAKEN_SIGNATURE = f"{SLUG_TAKEN_DOOR}(text)"


def upgrade() -> None:
    """Завести дверь «слаг занят»: один булев признак, только чтение, роли приложения."""
    op.execute(
        f"""
        create function {SLUG_TAKEN_SIGNATURE}
        returns boolean
        language sql
        stable
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select exists (select 1 from app.tenant as t where t.slug = $1)
        $$
        """
    )
    op.execute(
        f"""
        comment on function {SLUG_TAKEN_SIGNATURE} is
          'Занят ли машинное имя строкой реестра (живой или надгробием). Тот же признак роль '
          'приложения получает отказом tenant_slug_key вставки tenant.create (SLUG_TAKEN); '
          'читатель — проход tenant configure, когда строки под выведенным идентификатором '
          'нет: так «контур заложен не командой tenant create» отличается от «контура нет». '
          'Ревизия 0053, план 12.1-23 (D-12-38)'
        """
    )
    op.execute(f"revoke all on function {SLUG_TAKEN_SIGNATURE} from public")
    op.execute(f"grant execute on function {SLUG_TAKEN_SIGNATURE} to {APP_ROLE}")


def downgrade() -> None:
    """Снять дверь. Проход прежнего выпуска её не зовёт; слепок схемы — как у ``0052``."""
    op.execute(f"drop function {SLUG_TAKEN_SIGNATURE}")
