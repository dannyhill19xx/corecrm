"""Рёбра объединения: список сверен с живой базой, и у каждого проверен откат.

**Узлы стоят ДО команды, и это прескриптивное требование карты фазы**
(``10-PATTERNS § 2.3``, дословно): «Обратный дифф из ``audit.change_log`` вернёт
каждое ребро — если и только если **каждая тронутая таблица несёт триггер
``zz_audit``**. Проверить это таблица за таблицей ДО выбора ``REVERSIBLE``;
таблица без триггера делает объявление ложью, и ``REVERSIBLE`` нарисует кнопку
«Откатить», падающую в рантайме».

Отсюда порядок: сначала СПИСОК и эти узлы, потом выбор класса обратимости,
потом команда. Узел, поставленный после объявления, доказывает согласие
объявления с собой.

ЧТО ИМЕННО ДОКАЗЫВАЕТСЯ — ЧЕТЫРЬМЯ РАЗНЫМИ ВОПРОСАМИ
-----------------------------------------------------

1. **Полнота.** Множество внешних ключей на ``public.client`` в ЖИВОЙ базе равно
   ``EDGE_TABLES`` плюс ``JOURNAL_TABLES``. Таблица, появившаяся будущей
   ревизией и не разнесённая по одному из двух списков, краснит узел СВОИМ
   ИМЕНЕМ — а не оставляет часть истории на поглощённой карточке молча.
2. **Обратимость каждого ребра.** У КАЖДОЙ таблицы ``EDGE_TABLES`` есть
   ``zz_audit``. Текст отказа называет цену: без триггера обратный дифф не
   вернёт рёбра этой таблицы.
3. **Честность исключения — в ОБРАТНУЮ сторону.** У каждой таблицы
   ``JOURNAL_TABLES`` триггера аудита действительно НЕТ. Без этого узла список
   исключений стал бы местом, куда сносят таблицы, мешающие узлу 2 быть
   зелёным: «исключено, потому что иначе красно» — это и есть ослабление,
   которое невозможно увидеть в диффе.
4. **Журнал не переписывается — ЗАМЕРОМ, а не чтением триггера.**
   ``public.history_event`` физически отказывает в смене ``client_id``
   (``restrict_violation`` BEFORE-триггера ``aa_history_event_append_only``).
   Это тот факт, который делает исключение журнала ИЗМЕРЕНИЕМ, а не мнением, и
   он обязан краснеть в день, когда защищённый набор колонок кто-то сузит.

ИСТОЧНИК ПРАВДЫ — ЖИВАЯ БАЗА, И ЭТО ЗАПРЕТ
-------------------------------------------

Списки внешних ключей и триггеров читаются ТОЛЬКО из системного каталога
поднятого кластера. Собранный на месте из ``information_schema`` список рёбер
совпал бы с базой ВСЕГДА — в том числе в день, когда новая таблица появилась и
её забыли перевести. Поэтому в коде список объявлен РУКАМИ, а здесь сверяется
с базой; форма закрепа — ``test_revert_field_labels.py`` и ``test_db_guards.py``.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.clients.merge import (
    EDGE_TABLES,
    JOURNAL_TABLES,
    MERGE_COMMAND,
    NOT_AN_EDGE,
    MergeDirectionRejected,
    direction,
    edge_names,
)

#: Имя триггера аудита. Одно на весь проект — то же, что у ``test_db_guards``.
AUDIT_TRIGGER: Final[str] = "zz_audit"

#: Таблица, ссылки на которую и есть предмет: рёбра карточки клиента.
CLIENT_TABLE: Final[str] = "public.client"

#: Цена отсутствия триггера, названная словами. Текст отказа, который говорит
#: «нет триггера», но не говорит, ЧТО из-за этого сломается, чинят снятием узла.
PRICE_OF_NO_AUDIT: Final[str] = (
    "без zz_audit у таблицы нет before-образа, значит обратный дифф "
    "action.revert не вернёт её рёбра, а команда client.merge объявит класс "
    "обратимости и нарисует кнопку «Откатить», падающую в рантайме"
)

#: Исходник чистого модуля — предмет канарейки чистоты.
MERGE_MODULE: Final[Path] = (
    Path(__file__).resolve().parents[2] / "src" / "corecrm" / "app" / "clients" / "merge.py"
)


def foreign_keys_to_client(conn: psycopg.Connection[TupleRow]) -> dict[str, str]:
    """Таблицы с внешним ключом на ``public.client``: имя → колонка-ссылка.

    Читается ``pg_constraint`` живой базы. Композитная форма ключа
    ``(tenant_id, client_id)`` — единственная в дереве (ревизия ``0003``),
    поэтому колонкой-ссылкой считается та, что НЕ ``tenant_id``: ссылка по
    одному ``client_id`` допустила бы строку с чужим клиентом.
    """
    rows = conn.execute(
        "select n.nspname || '.' || child.relname, a.attname"
        "  from pg_constraint as con"
        "  join pg_class as child on child.oid = con.conrelid"
        "  join pg_namespace as n on n.oid = child.relnamespace"
        "  join pg_class as parent on parent.oid = con.confrelid"
        "  join pg_namespace as pn on pn.oid = parent.relnamespace"
        "  cross join lateral unnest(con.conkey) as k(attnum)"
        "  join pg_attribute as a"
        "    on a.attrelid = con.conrelid and a.attnum = k.attnum"
        " where con.contype = 'f'"
        "   and pn.nspname = 'public' and parent.relname = 'client'"
        "   and a.attname <> 'tenant_id'",
    ).fetchall()
    return {str(table): str(column) for table, column in rows}


def audit_triggers(conn: psycopg.Connection[TupleRow], names: set[str]) -> set[str]:
    """Из ``names`` — те, у кого есть триггер ``zz_audit``. Каталог, не список."""
    rows = conn.execute(
        "select n.nspname || '.' || c.relname"
        "  from pg_trigger as t"
        "  join pg_class as c on c.oid = t.tgrelid"
        "  join pg_namespace as n on n.oid = c.relnamespace"
        " where not t.tgisinternal and t.tgname = %s"
        "   and n.nspname || '.' || c.relname = any(%s)",
        (AUDIT_TRIGGER, sorted(names)),
    ).fetchall()
    return {str(row[0]) for row in rows}


# ---------------------------------------------------------------------------
# Узел 1 — полнота списка против ЖИВОЙ базы
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_the_declared_edges_and_journals_equal_the_live_foreign_keys(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Каждая ссылка на карточку разнесена по одному из ТРЁХ списков — ровно.

    Проба срывом (прогоняется вручную, вывод в SUMMARY плана): завести
    временную таблицу со ссылкой на ``public.client`` — узел обязан покраснеть
    её ИМЕНЕМ, а не числом.

    **Третий список заведён этим узлом, а не заранее.** Ревизия ``0039`` дала
    карточке ссылку на саму себя (``client_merged_into_fk``), и узел назвал
    ``public.client`` в первом же прогоне после миграции — ровно то, ради чего
    список объявлен руками, а не собран из ``information_schema`` на месте:
    собранный на месте промолчал бы и здесь.
    """
    live = foreign_keys_to_client(db)
    assert live, "живая база не отдала ни одной ссылки на public.client — узел в пустоте"

    declared = edge_names() | set(JOURNAL_TABLES) | set(NOT_AN_EDGE)
    unclassified = sorted(set(live) - declared)
    assert not unclassified, (
        f"на public.client ссылаются таблицы, не разнесённые ни в EDGE_TABLES, ни в "
        f"JOURNAL_TABLES, ни в NOT_AN_EDGE: {unclassified}. Таблица, забытая в списке, "
        f"оставляет часть истории на поглощённой карточке — и оставляет молча"
    )
    phantom = sorted(declared - set(live))
    assert not phantom, (
        f"объявлены таблицы, которые на public.client не ссылаются: {phantom}. "
        f"Список, переживший свою колонку, переводит рёбра, которых нет"
    )


@pytest.mark.db
def test_every_declared_edge_names_the_column_the_live_key_uses(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Колонка-ссылка объявлена ТОЙ ЖЕ, что в ключе живой базы.

    Совпадение имён таблиц ничего не говорит про колонку: ``update`` по чужому
    имени не упадёт — он не найдёт ни одной строки и отчитается нулём.
    """
    live = foreign_keys_to_client(db)
    wrong = sorted(
        f"{edge.qualified}: объявлено {edge.column}, в ключе {live[edge.qualified]}"
        for edge in EDGE_TABLES
        if edge.qualified in live and live[edge.qualified] != edge.column
    )
    assert not wrong, (
        f"колонка-ссылка разошлась с внешним ключом живой базы: {wrong}. "
        f"Перевод по несуществующей колонке отчитается нулём перенесённых строк"
    )


# ---------------------------------------------------------------------------
# Узел 2 — у КАЖДОГО ребра есть zz_audit
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_every_edge_table_carries_the_audit_trigger(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Обратный дифф вернёт КАЖДОЕ переведённое ребро — потому что есть образ.

    Проба срывом (прогоняется вручную, вывод в SUMMARY плана): снять
    ``zz_audit`` с одной таблицы списка — узел обязан покраснеть её ИМЕНЕМ;
    вернуть.
    """
    names = edge_names()
    assert names, "EDGE_TABLES пуст — узел проверял бы пустое множество"
    audited = audit_triggers(db, names)
    naked = sorted(names - audited)
    assert not naked, f"рёбра без триггера аудита {AUDIT_TRIGGER}: {naked}. {PRICE_OF_NO_AUDIT}"


# ---------------------------------------------------------------------------
# Узел 3 — исключение честно и в ОБРАТНУЮ сторону
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_every_journal_table_really_has_no_audit_trigger(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Журнал исключён ПОТОМУ ЧТО журнал, а не потому что мешал узлу 2.

    Список исключений без этого узла — место, куда сносят таблицы, ломающие
    зелень: «исключено, потому что иначе красно» в диффе неотличимо от
    «исключено с доводом». Здесь исключение проверяется своим предметом: у
    таблицы-журнала триггера аудита действительно нет. Появился — значит
    решение об аудите пересмотрено, и таблица обязана переехать в EDGE_TABLES
    вместе с правом ``update`` и узлом обратимости.
    """
    names = set(JOURNAL_TABLES)
    assert names, "JOURNAL_TABLES пуст — исключений не бывает пустыми молча"
    audited = sorted(audit_triggers(db, names))
    assert not audited, (
        f"таблицы объявлены журналами, но несут {AUDIT_TRIGGER}: {audited}. Решение об "
        f"аудите пересмотрено — переведите их в EDGE_TABLES: их рёбра теперь откатываются, "
        f"и оставлять их непереводимыми значит терять историю там, где её можно вернуть"
    )


@pytest.mark.db
def test_the_history_journal_physically_refuses_to_be_re_pointed(
    db: psycopg.Connection[TupleRow],
) -> None:
    """ЗАМЕР, а не чтение триггера: ``client_id`` ленты сменить нельзя.

    Исключение ``public.history_event`` держится не на доводе, а на отказе
    сервера: BEFORE-триггер ``aa_history_event_append_only`` (ревизия ``0003``,
    сужен ревизией ``0013`` до ``undone_by_action_id`` и ``group_id``) поднимает
    ``restrict_violation``. Узел краснеет в день, когда защищённый набор колонок
    кто-то расширит на ``client_id``, — то есть в день, когда решение
    объединения обязано быть пересмотрено, а не молча унаследовано.

    Проба идёт по НАСТОЯЩЕЙ строке во временном тенанте: ``update … where false``
    был бы холостым — триггер не сработает на нуле строк, и узел оказался бы
    зелёным на любом триггере, включая снятый. Транзакция откатывается.
    """
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    client_id, other_id = uuid.uuid4(), uuid.uuid4()
    with db.transaction(force_rollback=True):
        db.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (tenant_id, f"t-{tenant_id.hex[:12]}", "Проба append-only"),
        )
        db.execute(
            "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
            (user_id, tenant_id, f"u-{user_id.hex[:12]}@example.test", "Менеджер"),
        )
        for name, ident in (("Останется", client_id), ("Поглощается", other_id)):
            db.execute(
                "insert into public.client"
                " (id, tenant_id, legal_name, short_name, responsible_user_id)"
                " values (%s, %s, %s, %s, %s)",
                (ident, tenant_id, name, name, user_id),
            )
        event_id = uuid.uuid4()
        db.execute(
            "insert into public.history_event"
            " (id, tenant_id, client_id, occurred_at, source_kind, source_id,"
            "  actor_kind, record_class, title)"
            " values (%s, %s, %s, now(), 'note', %s, 'human', 'observed', %s)",
            (event_id, tenant_id, other_id, uuid.uuid4(), "Запись поглощаемой карточки"),
        )
        with pytest.raises(psycopg.errors.RestrictViolation) as refusal:
            db.execute(
                "update public.history_event set client_id = %s where id = %s",
                (client_id, event_id),
            )
    assert "append-only" in str(refusal.value), (
        f"лента отказала не своим запретом, а чем-то другим: {refusal.value!r}. "
        f"Исключение history_event держится на ЭТОМ отказе — если отказ другой, "
        f"решение объединения опирается на факт, которого больше нет"
    )


# ---------------------------------------------------------------------------
# Сторожа: доводы, чистота модуля, направление
# ---------------------------------------------------------------------------


def test_every_declared_table_carries_a_reason() -> None:
    """У каждой строки ВСЕХ ТРЁХ списков есть непустой довод.

    Список без доводов через фазу становится местом, куда сносят неудобное, —
    та же дисциплина, что у ``NOT_AUDITED`` и ``EXCLUDED_COLUMNS``.
    """
    blank = sorted(edge.qualified for edge in EDGE_TABLES if not edge.why.strip())
    blank += sorted(
        name for name, why in (*JOURNAL_TABLES.items(), *NOT_AN_EDGE.items()) if not why.strip()
    )
    assert not blank, f"объявлены без довода: {blank}"


def test_the_module_is_pure() -> None:
    """Канарейка чистоты: ни драйвера, ни моделей ответа в модуле правил.

    Проба срывом (прогоняется вручную): подсадить ``import psycopg`` в
    ``merge.py`` — узел обязан покраснеть именем пакета.
    """
    source = MERGE_MODULE.read_text(encoding="utf-8")
    forbidden = sorted(
        package
        for package in ("psycopg", "pydantic", "fastapi", "sqlalchemy")
        if f"import {package}" in source
    )
    assert not forbidden, (
        f"чистый модуль правил объединения импортирует инфраструктуру: {forbidden}. "
        f"Правила направления и список рёбер — арифметика; проверять её на живом "
        f"PostgreSQL значило бы платить контейнером за список кортежей"
    )


def test_the_direction_refuses_a_card_merged_into_itself() -> None:
    """Направление — ВЫБОР человека, и одна карточка направлением не бывает."""
    keep, absorb = uuid.uuid4(), uuid.uuid4()
    chosen = direction(keep, absorb)
    assert (chosen.keep_id, chosen.absorb_id) == (keep, absorb)
    assert (chosen.swap().keep_id, chosen.swap().absorb_id) == (absorb, keep)
    with pytest.raises(MergeDirectionRejected):
        direction(keep, keep)


def test_the_command_name_lives_in_one_place() -> None:
    """Имя единственного писателя объявлено константой, а не повторено строкой.

    Комментарий гранта в ревизии и докстрока команды называют одно и то же имя;
    два литерала разъезжаются молча, и грант остаётся «на всякий случай».
    """
    assert MERGE_COMMAND == "client.merge"
