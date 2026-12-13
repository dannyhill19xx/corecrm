"""import_batch_parsing_tenants: дверь фонового разбора — ТРЕТЬЯ под фоновую задачу

Revision ID: 0038_import_parsing_door
Revises: 0037_import_batch
Create Date: 2026-09-27

## Зачем нужна отдельная дверь, если у таблицы уже есть одна

Ревизия ``0037`` завела ``app.import_batch_expired_tenants(p_now)`` — предфильтр
по ``expires_at`` под процесс сметания. Разбор спрашивает ДРУГОЕ: тенантов, у
которых есть строка в состоянии ``parsing``. Предикаты не пересекаются и не
выводятся друг из друга: свежий предпросмотр не просрочен, а просроченный
разбирать незачем.

Звать существующую дверь с подставным ``p_now`` (скажем, «сейчас плюс двое
суток», чтобы она назвала всех) было бы обходом её контракта: дверь,
работающая от лжи в параметре, перестаёт быть объявленной — её предикат
написан в одном месте, а смысл вызова в другом.

## Почему дверь вообще нужна — та же причина, что у релея и ingest'а

Разбор (``corecrm importparse``) — КРОСС-тенантный процесс: он обходит всех
тенантов, у которых есть неразобранные предпросмотры, и не может жить под
per-tenant GUC, а политика ``app.import_batch`` per-tenant. Без обхода процесс
видел бы ноль тенантов и «работал» с пустым результатом — тот самый тихий
отказ (Pitfall 6 фазы 3), и это ровно ``D-09-28`` другой дорогой: предпросмотры
не разбираются нигде, а экран показывает «Загружается» вечно при зелёных узлах.

Форма — ``app.mailbox_list`` (``0013``) и ``app.import_batch_expired_tenants``
(``0037``): дверь НАЗЫВАЕТ тенантов, работа идёт под их RLS транзакцией
``_ingest_uow``. Дверь возвращает только идентификаторы тенантов и ничего не
пишет. Объявлена в ``SECURITY_DEFINER_FUNCTIONS`` (``test_db_guards.py``) с
причиной.

## Параметров у двери НЕТ, и это решение

У двери сметания момент приезжает параметром — там предикат про ЧАСЫ, и проход
обязан мерить всё одним «сейчас». Здесь предикат про СОСТОЯНИЕ, и состояние не
едет со временем: параметр ``p_state`` сделал бы дверь универсальным
перечислителем тенантов по любому состоянию, то есть обходом RLS более широким,
чем нужно хоть одному вызывающему.

## Строк ревизия НЕ вставляет и схемы НЕ трогает

Ни колонки, ни констрейнта, ни гранта на таблицу: ревизия добавляет ровно одну
функцию и право её исполнять. Ревизия, вставляющая доменную строку, делает это
мимо шины команд и мимо ``action_log`` — второй путь записи (довод
``api/documents.py:1-21``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0038_import_parsing_door"
down_revision: str | None = "0037_import_batch"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Имя двери читают ``cli.py`` (вызов) и ``test_db_guards.py`` (контракт
#: definer-функций). Одно слово на все три места.
PARSING_TENANTS_DOOR = "app.import_batch_parsing_tenants"

#: Состояние неразобранного предпросмотра — то же слово, что в ``CHECK``
#: ревизии ``0037`` и в ``app/imports/parse_run.PARSING``.
PARSING_STATE = "parsing"


def upgrade() -> None:
    # `distinct` + `order by` — детерминированный порядок обхода: два прохода
    # не должны расходиться в том, чей тенант разбирается первым.
    op.execute(
        f"""
        create function {PARSING_TENANTS_DOOR}()
        returns table (tenant_id uuid)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select distinct b.tenant_id
            from app.import_batch as b
           where b.state = '{PARSING_STATE}'
           order by b.tenant_id
        $$
        """
    )
    op.execute(f"revoke all on function {PARSING_TENANTS_DOOR}() from public")
    op.execute(f"grant execute on function {PARSING_TENANTS_DOOR}() to {APP_ROLE}")


def downgrade() -> None:
    """Снять дверь. Пишется руками: автогенерации в проекте нет и не будет."""
    op.execute(f"drop function {PARSING_TENANTS_DOOR}()")
