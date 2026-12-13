"""app.agent_feed_triage: «разобрано» переживает перезагрузку, не трогая журнал

Revision ID: 0024_agent_feed_triage
Revises: 0023_agent_eval_case
Create Date: 2026-09-07

AUDIT-09 требует ОЧЕРЕДЬ, а не лог: «очередь, которая никогда не пустеет,
очередью не является». Значит у каждого хода агента обязано быть состояние
«разобран человеком», и оно обязано пережить перезагрузку страницы — то есть
быть СТРОКОЙ, а не состоянием компонента.

## Отвергнутый путь и его цена, названная вслух

Колонка ``app.action_log.triaged_at`` выглядит дешевле: ни таблицы, ни ключа, ни
политики. Цена у неё другая и она не в байтах. BEFORE-триггер ревизии ``0004``
разрешает менять в журнале РОВНО ТРИ колонки — ``outcome``, ``finished_at``,
``undone_by``, — и рубеж «журнал append-only» силён ровно тем, что этот набор
узок и перечислим. Четвёртая изменяемая колонка, добавленная ради состояния
ИНТЕРФЕЙСА, делает доказательство слабее навсегда: следующий читатель добавит
пятую по тому же прецеденту, и через три плана «append-only» станет словом, а не
свойством. Плюс разбор адресует ХОД, а колонка журнала адресует ДЕЙСТВИЕ — то
есть один ход из трёх действий получил бы три независимых состояния разбора там,
где решение человека одно.

Узел ``tests/integration/test_agent_feed_queue.py::
test_the_append_only_set_of_the_journal_did_not_grow_for_the_triaged_state``
читает ТЕЛО действующей функции из каталога и краснеет в день, когда набор
вырастет.

## Почему ключ — ПАРА, а не суррогат

``primary key (tenant_id, run_id)`` — потому что «разобрано» есть свойство ХОДА
(``06-UI-SPEC`` P6-10): человек принимает ОДНО решение об одном ходе, «прочитал,
что агент сделал по этому письму, вопросов нет». Суррогатный ключ сделал бы
представимым состояние «ход разобран дважды», а вместе с ним — вопрос «какая из
двух пометок действует», на который нечем отвечать. Пара же делает повторную
пометку ОБНОВЛЕНИЕМ по построению: ``on conflict (tenant_id, run_id) do update``.

## Почему внешнего ключа на ``app.agent_run`` НЕТ

Тот же довод, что у ``app.agent_eval_case`` (ревизия ``0023``) и у
``app.agent_run.trigger_action_id`` (ревизия ``0016``): композитная ссылка на ход
потребовала бы НОВОГО уникального индекса ``(tenant_id, id)`` на чужой таблице,
то есть правки ревизии ``0014`` ради ссылки, которую никто не разрешает в
обратную сторону. Что помечаемый ход ведёт в названную карточку, проверяет
обработчик команды — там, где он ещё может ответить человеку текстом, а не
нарушением целостности.

Ссылка на АВТОРА при этом композитная и настоящая: «кто разобрал» — часть
записи, и автор из чужого тенанта здесь был бы межтенантной строкой, от которой
RLS не защищает (целостность проверяется системой от имени владельца).

## Аудит у таблицы ЕСТЬ, и он несущий

``zz_audit`` стоит ради generic-отката: без образа ``op = 'I'`` (и ``op = 'U'``
у повторной пометки) команда была бы объявлена обратимой и не откатывалась бы
ничем. Ключ у таблицы составной, поэтому триггеру называются ОБЕ колонки —
``audit.log_change('tenant_id', 'run_id')``: аргумент ``'id'`` дал бы
``pk = {"id": null}``, то есть строки аудита этой таблицы стали бы
неоткатываемыми (урок ``app.role_capability``, ревизия ``0004``). ``row_id``
останется пустым — это нормально и означает лишь, что строки выбираются по
``pk``, как их и выбирает ``action_revert``.

Гранты ``update`` и ``delete`` прикладной роли выданы ровно ради обратного
диффа: ``delete`` — обратное к ``I``, ``update`` — обратное к ``U``.

## Права выдаются ОБЕИМИ половинами, и первая несущая

Форма и довод — ревизии ``0022`` и ``0023`` дословно. ``app/defaults.py``
(``DEFAULT_ROLES``) — отсюда права берут онбординг, сид (``seed/generator.py``)
и актор ПРОЦЕССА агента (``cli.py``, ``loop.py``), который строит набор В КОДЕ и
в базу за ним не ходит; эта ревизия — отсюда права получают уже заведённые
тенанты. На свежем контуре ``bin/corecrm dev`` ревизия проходит по ПУСТОМУ
множеству и выдаёт ноль строк: миграции отрабатывают ДО того, как сид создаст
тенанта. Одна половина без другой даёт 403 на кнопке «Разобрано» при зелёных
интеграционных узлах — они строят актора руками (Pitfall 8).

**Агенту право НЕ выдаётся, и это решение.** Очередь существует ровно затем,
чтобы её разбирал ЧЕЛОВЕК: очередь, которую модель разбирает сама, пустеет сама
и разбором не является. Декоративное право здесь было бы не бесполезным, а
вредным.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0024_agent_feed_triage"
down_revision: str | None = "0023_agent_eval_case"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0023. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Гранты прикладной роли. ``update`` и ``delete`` выданы ради обратного диффа
#: (``U`` возвращается обновлением, ``I`` — удалением), а не ради второго пути
#: записи: пишет в таблицу ровно один обработчик, и он ходит через шину.
TRIAGE_GRANTS = "select, insert, update, delete"

#: Право, которое получают ВСЕ роли людей. Перечислены кодами, а не «все, кроме
#: agent»: последнее выдало бы право любой роли, которую заведут потом.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")
TRIAGE_CAPABILITY = "agent_feed:triage"


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019``–``0023`` дословно: предиката по тенанту нет
    (миграция исполняется владельцем, предмет — весь кластер),
    ``on conflict do nothing`` делает операцию повторяемой и делает законными оба
    порядка первого развёртывания — миграции до сида и сид до миграций.
    """
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах.

    Удаление идёт ЧЕРЕЗ соединение с ``app.role``, а не по одной capability:
    удаление «всех строк с таким правом» унесло бы право у трёх ролей людей
    заодно, если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ------------------------------------------------------------ 1. таблица
    op.execute(
        """
        create table app.agent_feed_triage (
          tenant_id  uuid        not null references app.tenant(id),
          run_id     uuid        not null,
          triaged_at timestamptz not null default now(),
          triaged_by uuid        not null,
          constraint agent_feed_triage_pkey primary key (tenant_id, run_id),
          constraint agent_feed_triage_author_same_tenant_fk
            foreign key (tenant_id, triaged_by) references app.app_user (tenant_id, id)
        )
        """
    )
    op.execute(
        "comment on table app.agent_feed_triage is"
        " 'Состояние разбора хода агента в очереди «Что происходит» (AUDIT-09)."
        " Отдельная таблица, а не колонка app.action_log: разрешённый набор"
        " изменяемых колонок append-only-триггера (outcome, finished_at,"
        " undone_by) — рубеж, который силён своей узостью, и расширять его ради"
        " состояния интерфейса значило бы ослабить доказательство «журнал"
        " append-only» навсегда.'"
    )
    op.execute(
        "comment on column app.agent_feed_triage.run_id is"
        " 'Ход, а не действие (06-UI-SPEC P6-10): человек принимает ОДНО решение"
        " об одном ходе. Отметка на каждом действии заставила бы ставить три"
        " галочки там, где решение одно. Внешнего ключа на app.agent_run нет"
        " намеренно — довод в докстроке ревизии.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Отдельных индексов НОЛЬ, и это утверждение, а не пропуск. Единственный
    # читатель таблицы — проекция очереди, соединяющая её с ходом по
    # `(tenant_id, run_id)`; ровно эта пара и есть первичный ключ, то есть
    # индекс под соединение уже создан ограничением. Индекс «на будущее»
    # платился бы на каждой пометке.

    # -------------------------------------------------------- 3. RLS и гранты
    #
    # Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    # индексы → enable → force → политика → гранты.
    op.execute("alter table app.agent_feed_triage enable row level security")
    op.execute("alter table app.agent_feed_triage force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.agent_feed_triage
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {TRIAGE_GRANTS} on app.agent_feed_triage to {APP_ROLE}")

    # ------------------------------------------------------ 4. триггер аудита
    #
    # Ключ СОСТАВНОЙ, поэтому триггеру называются обе колонки: аргумент 'id' дал
    # бы `pk = {"id": null}` и `row_id = NULL`, то есть строки аудита этой
    # таблицы стали бы неоткатываемыми (урок `app.role_capability`, ревизия
    # 0004). `row_id` останется пустым и при верных аргументах — он заполняется
    # только у одноколоночного ключа, — а предикат отката строится из `pk`.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.agent_feed_triage
          for each row execute function audit.log_change('tenant_id', 'run_id')
        """
    )

    # --------------------------------------------------------------- 5. ДАННЫЕ
    for code in HUMAN_ROLE_CODES:
        _grant(code, TRIAGE_CAPABILITY)


def downgrade() -> None:
    """Снять право и таблицу в обратном порядке.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет право разбирать
    очередь, объявляет откат существующим и им не является. Контур, откатанный
    до ``0023``, обязан стать контуром, в котором состояния разбора не
    существует вовсе.

    Строки журнала о самих пометках откат НЕ трогает и трогать не может:
    ``app.action_log`` бессрочен и append-only (D-15). Состояние уходит, след
    того, что его ставили, остаётся — это и есть правильный порядок.
    """
    for code in HUMAN_ROLE_CODES:
        _revoke(code, TRIAGE_CAPABILITY)

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.agent_feed_triage")
    op.execute(f"revoke {TRIAGE_GRANTS} on app.agent_feed_triage from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.agent_feed_triage")
    op.execute("alter table app.agent_feed_triage no force row level security")
    op.execute("alter table app.agent_feed_triage disable row level security")
    op.execute("drop table app.agent_feed_triage")
