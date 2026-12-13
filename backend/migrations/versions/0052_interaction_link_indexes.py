"""interaction_link_indexes: индексы связи записи ленты с письмом и звонком

Revision ID: 0052_interaction_link_indexes
Revises: 0051_messenger_sender_match_key
Create Date: 2026-11-30

## Ревизия существует потому, что у этих таблиц ЕСТЬ читатель, а индекса нет

Построитель записи ленты (``history_feed._ITEM_COLUMNS`` + ``_ITEM_SOURCE``) — общий кусок
ТРЁХ запросов страницы: лента вниз, догрузка вверх, окно вокруг цели (``?span=``, ``?event=``).
На каждой строке страницы он идёт в два канала по ``(tenant_id, interaction_id)``:

* ``app.mail_message`` — подзапрос контрагента (``_COUNTERPART``, ветвь 2): первый адрес
  провенанса ``order by m.created_at, m.id limit 1``;
* ``app.call`` — соединение длительности, состояния расшифровки и записи (``cl``) и подзапрос
  контрагента (ветвь 4, ``order by v.started_at, v.id limit 1``).

Индекса с таким началом у обеих таблиц не было: у письма — ``(tenant_id, external_key)``,
``(tenant_id, id)``, ``(tenant_id, group_id)`` (ревизия ``0013``), у звонка — ``(tenant_id,
call_id)``, ``(tenant_id, id)``, ``(tenant_id, client_id, started_at)`` (ревизия ``0031``).
Postgres индексов по внешним ключам сам не заводит. У документа такой индекс есть с ревизии
``0029`` (``document_tenant_interaction_ix``), у реплики мессенджера — с ``0026``; эта ревизия
закрывает два оставшихся канала той же формой.

## Замер, а не оценка (план ``12.1-22``, ``D-12-39``, критерий 26 § Phase 12.1)

``explain (analyze, buffers, settings)`` на ``demo`` профиля ``large`` (база разработки,
только чтение): ``GET …/history?span=`` — 13,06 / 12,75 / 12,60 с медианами. Главная причина —
НЕ эти индексы, а порядок соединений построителя (лечится в ``history_feed``, там же разбор).
После неё в плане окна остаются ``Seq Scan on call`` (240 строк × 13 петель) и ``Seq Scan on
mail_message``. На сиде это дёшево: ``app.mail_message`` пуст во всём кластере — сид кладёт
письма только во ``public.interaction``. На установке с почтовым ящиком каждое письмо лежит
строкой ``app.mail_message`` (профиль ``large`` — около 24 000 на контур), и подзапрос
контрагента без индекса читал бы всю почту контура на КАЖДУЮ строку страницы. Узел формы
плана ``tests/integration/test_history_span_plan.py`` держит индексы на контуре в 9 000
записей и краснеет, если один из них снять.

## Почему такие колонки

``tenant_id`` первым — довод ``0026``/``0029``: RLS-предикат стоит в каждом запросе к таблице,
и индекс по одному ``interaction_id`` читал бы чужие строки и отбрасывал их фильтром. Хвост
``created_at, id`` / ``started_at, id`` — ровно ``order by`` подзапроса контрагента: с ним
``limit 1`` берёт первую запись индекса, без сортировки. Соединение ``cl`` пользуется тем же
индексом префиксом, второго индекса звонку не нужно.

Не уникальные: ``interaction_id`` не уникален ни в ``0013``, ни в ``0031``, и оба подзапроса
контрагента сами пишут ``order by … limit 1`` — то есть не предполагают одной строки канала на
взаимодействие. Уникальный индекс стал бы утверждением, которого схема не делает (довод
``0029``). Не частичные — как образцы ``0026``/``0029``: одна форма на все каналы.

## Данных ревизия не трогает

Ни одной строки, ни одного гранта, ни одной политики — значит, и ни одного объекта пяти родов
узла отката (``test_upgrade_procedure.PHASE_OBJECTS``): индексы туда не входят. Единственный
эффект — план запроса. ``create index`` без ``concurrently``: ``alembic`` идёт одной
транзакцией, а ``concurrently`` в транзакции запрещён; на время построения (один проход по
таблице) запись в эти две таблицы ждёт.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0052_interaction_link_indexes"
down_revision: str | None = "0051_messenger_sender_match_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Имена — форма ``0026``/``0029``: ``{таблица}_{ключ}_{вид}``, ``ix`` — обычный индекс.
MAIL_LINK_INDEX = "mail_message_tenant_interaction_ix"
CALL_LINK_INDEX = "call_tenant_interaction_ix"


def upgrade() -> None:
    """Завести индексы связи письма и звонка с записью ленты."""
    op.execute(
        f"create index {MAIL_LINK_INDEX}"
        " on app.mail_message (tenant_id, interaction_id, created_at, id)"
    )
    op.execute(
        f"""
        comment on index app.{MAIL_LINK_INDEX} is
          'Строка ленты (три запроса страницы history_feed): контрагент письма — первый адрес '
          'провенанса по (tenant_id, interaction_id) order by created_at, id limit 1. '
          'Ревизия 0052, план 12.1-22 (D-12-39)'
        """
    )
    op.execute(
        f"create index {CALL_LINK_INDEX} on app.call (tenant_id, interaction_id, started_at, id)"
    )
    op.execute(
        f"""
        comment on index app.{CALL_LINK_INDEX} is
          'Строка ленты (три запроса страницы history_feed): длительность, расшифровка и запись '
          'звонка соединением по (tenant_id, interaction_id) и контрагент звонка order by '
          'started_at, id limit 1. Ревизия 0052, план 12.1-22 (D-12-39)'
        """
    )


def downgrade() -> None:
    """Снять индексы. Слепок схемы после отката совпадает со слепком ``0051``."""
    op.execute(f"drop index app.{CALL_LINK_INDEX}")
    op.execute(f"drop index app.{MAIL_LINK_INDEX}")
