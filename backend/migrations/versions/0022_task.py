"""app.task: задача с исполнителем и сроком, плюс отметка о напоминании

Revision ID: 0022_task
Revises: 0021_client_brief
Create Date: 2026-09-07

TASK-01, TASK-02 и TASK-03 закрываются ОДНОЙ таблицей и двумя командами.
Ничего агент-специфичного в схеме нет и не появится: «задача поставлена
агентом» отвечается ``app.action_log.actor_kind`` через ``audit.change_log``,
а «из какого факта она выросла» — колонкой ``span_id``, которая у задачи
человека пуста законно.

## Почему `span_id` — колонка, а не строка ленты

Ссылка на первоисточник у задачи агента ОБЯЗАТЕЛЬНА (``06-UI-SPEC`` P6-21:
«задачи без факта у агента не бывает»), то есть она — часть самой записи, а не
пересказ о ней. Строка ленты бессрочна и append-only: положи ссылку туда, и
откат постановки задачи оставил бы факт висеть без задачи. Колонка уходит
вместе со строкой.

Внешнего ключа на ``public.content_span`` здесь НЕТ, и это решение, а не
пропуск. Нарезка версионируется: новая версия кладётся РЯДОМ со старой
(ревизия ``0003``), а старую переиндексация вправе убрать. Ключ сделал бы
бессрочную задачу препятствием переиндексации — то есть домен держал бы
служебный процесс. Форма разрешения та же, что у факта предложения фазы 5:
фрагмент, который не разрешился, оставляет задачу БЕЗ цитаты, а не прячет её.
Проверка «ссылка ведёт в историю ЭТОГО клиента» стоит в обработчике команды —
там, где она ещё может ответить человеку текстом.

## Почему отметка о напоминании — ОТДЕЛЬНАЯ таблица, а не колонка задачи

Соблазн очевиден: одна колонка ``reminded_on`` у задачи дешевле целой таблицы.
Цена измерена и она больше. У ``app.task`` стоит триггер аудита, значит правка
любой её колонки пишет строку в ``audit.change_log`` с тем же ``row_id``.
Обнаружение конфликта отката (``queries/revert_conflict._CONFLICTS_SQL``) для
строк ``op = 'I'`` считает конфликтом ЛЮБОЕ последующее изменение вставленной
строки — набор ``changed_cols`` у вставки пуст по построению, и ветка сравнения
берёт колонки поздней правки целиком. То есть первое же напоминание сделало бы
откат постановки задачи «конфликтным»: человеку показали бы диалог «после этого
запись меняли», и изменением оказалась бы отметка, которую поставил фоновый
цикл.

Обойти это можно было бы, дописав ``reminded_on`` в массив «бухгалтерских»
колонок функции ``audit.log_change`` — но это правка механики фазы 1, и она
сделала бы общий аудит знающим про колонку одной прикладной таблицы. Отдельная
таблица без аудита дешевле по обеим статьям.

``app.task_reminder`` намеренно не аудируется и намеренно не несёт ``action_id``:
напоминание НЕ является действием агента по домену (плановое требование), у него
нет ни автора, ни отката, и в ленту оно не попадает. Ключ ``(tenant_id, task_id,
reminded_on)`` и есть идемпотентность «одно напоминание на задачу в сутки»:
перезапуск процесса упирается в ``on conflict do nothing``.

## Права выдаются ОБЕИМИ половинами, и первая несущая

Права в этом продукте — данные, а не код (``Pitfall 8``), но читают их ДВА
разных потребителя:

* ``app/defaults.py`` (``DEFAULT_ROLES``) — отсюда права берут онбординг, сид
  (``seed/generator.py``) и актор ПРОЦЕССА агента (``cli.py``, ``loop.py``),
  который строит набор В КОДЕ и в базу за ним не ходит. Правка только этой
  половины оставила бы без прав СУЩЕСТВУЮЩИЕ контуры;
* эта ревизия — отсюда права получают уже заведённые тенанты. Правка только её
  оставила бы без прав процесс агента: он читает код.

Порядок при первом развёртывании назван прямо: миграции отрабатывают ДО того,
как сид создаст тенанта, — то есть на свежем контуре ``bin/corecrm dev`` эта
ревизия проходит по пустому множеству и выдаёт ноль строк, а всё нужное новый
тенант берёт из ``DEFAULT_ROLES``. ``on conflict do nothing`` делает оба порядка
законными.

**``task:close`` агенту не выдаётся.** Он ставит задачи, а «сделано» говорит
тот, кто делал. Декоративное право хуже отсутствующего — тот же довод, по
которому агент до сих пор не имеет ни одной read-capability и не получил
``action:revert``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0022_task"
down_revision: str | None = "0021_client_brief"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0021. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Гранты прикладной роли на задачу. ``update`` — ради ``task.close`` и ради
#: обратного диффа, снимающего ``closed_at``; ``delete`` — ради отката
#: постановки, который удаляет строку целиком.
TASK_GRANTS = "select, insert, update, delete"

#: Гранты на отметку о напоминании. ``update`` НЕ выдан: отметка не правится, а
#: ставится, и день у неё — часть ключа. ``delete`` — ради будущей чистки старых
#: отметок, которую сделает тот же цикл, а не отдельный сервис.
REMINDER_GRANTS = "select, insert, delete"

#: Право, которое получает роль ``agent``. Ровно одно — довод в докстроке.
AGENT_CAPABILITY = "task:create"

#: Права, которые получают ВСЕ роли людей. Перечислены кодами, а не «все, кроме
#: agent»: последнее выдало бы права любой роли, которую заведут потом.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")
HUMAN_CAPABILITIES: tuple[str, ...] = ("task:create", "task:close")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019`` и ``0020`` дословно: предиката по тенанту
    нет (миграция исполняется владельцем, предмет — весь кластер),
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
    удаление «всех строк с таким правом» унесло бы ``task:create`` у трёх ролей
    людей заодно с агентской.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ---------------------------------------------------------- 1. сама задача
    op.execute(
        """
        create table app.task (
          id               uuid        not null primary key,
          tenant_id        uuid        not null references app.tenant(id),
          client_id        uuid        not null,
          title            text        not null,
          due_at           timestamptz not null,
          assignee_user_id uuid        not null,
          span_id          uuid,
          closed_at        timestamptz,
          created_at       timestamptz not null default now(),
          constraint task_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint task_assignee_same_tenant_fk
            foreign key (tenant_id, assignee_user_id) references app.app_user (tenant_id, id)
        )
        """
    )
    op.execute(
        "comment on table app.task is"
        " 'Задача с исполнителем и сроком (TASK-01…03). Кто её поставил —"
        " человек или агент — отвечается app.action_log.actor_kind через"
        " audit.change_log, а не колонкой: второй дом того же факта разошёлся бы"
        " с журналом при первом сбое.'"
    )
    op.execute(
        "comment on column app.task.span_id is"
        " 'Фрагмент-первоисточник, из которого выросла задача. У задачи АГЕНТА"
        " обязателен (06-UI-SPEC P6-21: задачи без факта у агента не бывает),"
        " у задачи человека пуст законно — он и есть источник. Внешнего ключа"
        " нет намеренно: нарезка версионируется, и ключ сделал бы бессрочную"
        " задачу препятствием переиндексации.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Уникальность per-tenant — та же форма, что у `public.client` и
    # `app.email_draft`: без неё композитная ссылка на задачу невыразима, а
    # глобальная уникальность была бы каналом утечки факта существования чужой
    # записи (STACK.md §6: ошибки целостности RLS не подавляет).
    op.execute("create unique index task_tenant_id_uq on app.task (tenant_id, id)")
    # ОДИН частичный индекс на ОБЕ полосы экрана 21. Плана просили два —
    # «просроченные» и «на сегодня», — и разрешили обойтись одним, если один
    # закрывает оба запроса. Закрывает: обе полосы отбираются одним предикатом
    # `closed_at is null` и одним диапазоном по `due_at`, различаясь лишь
    # границей ВНУТРИ диапазона; запрос экрана берёт их одним проходом и делит
    # `case`-ом. Второй индекс был бы копией первого с другим комментарием и
    # платился бы на каждой вставке.
    op.execute(
        "create index task_tenant_due_open_ix on app.task"
        " (tenant_id, due_at) where closed_at is null"
    )

    # ------------------------------------------------------- 3. RLS и гранты
    #
    # Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    # индексы → enable → force → политика → гранты.
    op.execute("alter table app.task enable row level security")
    op.execute("alter table app.task force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.task
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {TASK_GRANTS} on app.task to {APP_ROLE}")

    # --------------------------------------------------- 4. триггер аудита
    #
    # Ключ одноколоночный ⇒ `row_id` заполнится, и строки аудита останутся
    # выбираемыми по индексу `change_log_tenant_row_idx`. Без триггера
    # generic-откат не нашёл бы ни одного образа: обе команды были бы объявлены
    # обратимыми и не откатывались бы ничем.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.task
          for each row execute function audit.log_change('id')
        """
    )

    # --------------------------------------------- 5. отметка о напоминании
    #
    # Ключ И ЕСТЬ идемпотентность: «одно напоминание на задачу в сутки»
    # выражено первичным ключом, а не проверкой в коде. Перезапуск процесса
    # упирается в `on conflict do nothing` и не порождает второй отметки.
    op.execute(
        """
        create table app.task_reminder (
          tenant_id   uuid        not null references app.tenant(id),
          task_id     uuid        not null,
          reminded_on date        not null,
          created_at  timestamptz not null default now(),
          primary key (tenant_id, task_id, reminded_on),
          constraint task_reminder_task_same_tenant_fk
            foreign key (tenant_id, task_id) references app.task (tenant_id, id)
              on delete cascade
        )
        """
    )
    op.execute(
        "comment on table app.task_reminder is"
        " 'Отметка «этой задаче за этот день уже напомнили». Ключ и есть"
        " идемпотентность. Аудита у таблицы нет НАМЕРЕННО: напоминание не"
        " действие по домену, у него нет автора и отката, а колонка у задачи"
        " попала бы в audit.change_log под тем же row_id — и обнаружение"
        " конфликта сочло бы напоминание чужой правкой, сделав откат постановки"
        " задачи конфликтным после первого же срока.'"
    )
    op.execute("alter table app.task_reminder enable row level security")
    op.execute("alter table app.task_reminder force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.task_reminder
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {REMINDER_GRANTS} on app.task_reminder to {APP_ROLE}")

    # ------------------------------------------------------------- 6. ДАННЫЕ
    _grant("agent", AGENT_CAPABILITY)
    for code in HUMAN_ROLE_CODES:
        for capability in HUMAN_CAPABILITIES:
            _grant(code, capability)


def downgrade() -> None:
    """Снять права и обе таблицы в обратном порядке.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет право ставить задачи,
    объявляет откат существующим и им не является. Контур, откатанный до
    ``0021``, обязан стать контуром, в котором задач не существует вовсе.

    Строки журнала о поставленных задачах откат НЕ трогает и трогать не может:
    ``app.action_log`` бессрочен и append-only (D-15). Задача уходит, след её
    постановки остаётся — это и есть правильный порядок.
    """
    for code in HUMAN_ROLE_CODES:
        for capability in HUMAN_CAPABILITIES:
            _revoke(code, capability)
    _revoke("agent", AGENT_CAPABILITY)

    op.execute(f"revoke {REMINDER_GRANTS} on app.task_reminder from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.task_reminder")
    op.execute("alter table app.task_reminder no force row level security")
    op.execute("alter table app.task_reminder disable row level security")
    op.execute("drop table app.task_reminder")

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.task")
    op.execute(f"revoke {TASK_GRANTS} on app.task from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.task")
    op.execute("alter table app.task no force row level security")
    op.execute("alter table app.task disable row level security")
    op.execute("drop index app.task_tenant_due_open_ix")
    op.execute("drop index app.task_tenant_id_uq")
    op.execute("drop table app.task")
