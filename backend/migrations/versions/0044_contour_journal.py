"""contour_journal: журнал отказов контура — тенантный дом отказа, видимого сегодня только в логе

Revision ID: 0044_contour_journal
Revises: 0043_contour_commands
Create Date: 2026-11-04

## Предмет — отказ, который сегодня виден ТОЛЬКО в логе контейнера

Живой прогон фазы 6 нашёл три дефекта эксплуатации (``ROADMAP.md`` § Phase 11), и
у всех трёх один корень. Потребитель агента после пересева базы держал **12
сообщений в работе, по 12 перевыдач**, индексатор — 7; ``digest.send`` против
недоступного SMTP оставил **21 строку** ``outcome='failed'``; интерфейс при этом
показывал агента живым. Причина каждого отказа лежала в логе процесса и нигде
больше.

**Числа брать у брокера нельзя** (P11-05): durable-консюмер ОДИН на весь стрим
``CORECRM``, и его ``num_pending`` растёт от работы ЛЮБОГО заказчика. Показанный
администратору контура A, он сообщал бы о работе контура B. Значит отказ обязан
доезжать до ТЕНАНТНОЙ строки, и класть её обязан тот, кто отказал.

**``app.action_log`` для этого не годится, и это не вкус.** В замеренном сценарии
ход НЕ СОЗДАВАЛСЯ вовсе (``ForeignKeyViolation: agent_run_client_same_tenant_fk``
либо «в тенанте … нет учётки с ролью agent»): команды не было, значит не было и
строки журнала действий. Дописать в командный журнал строку с выдуманным именем
команды значило бы испортить артефакт, на котором стоит откат.

## Строка СЫРАЯ: одно событие отказа — одна строка, счётчика нет

Группировку по ``(component, code)`` с ``repeats``, ``first_at`` и ``last_at``
делает ЗАПРОС экрана (план ``11-10``), а не эта таблица. Счётчик в строке сделал
бы узел «сумма повторов равна числу строк журнала» ТОЖДЕСТВОМ — зелёным по
построению, — и замеренный случай (21 отказ дайджеста → 21 строка → ОДНА группа)
перестал бы быть проверяемым. Сырая строка ещё и честнее к повторной выдаче
того же события: это события, а не состояние, и вторая выдача — вторая строка.

## Код закрыт ФОРМОЙ, а не множеством (P11-25)

``code ~ '^[a-z0-9_.]+$'`` — ``CHECK`` здесь и та же форма в питоне у двери
(``app/failures.py``): два независимых рубежа против «почти правильной» строки.
Свободный текст исключения, адрес, DSN и кавычки в код не попадают ПО
ПОСТРОЕНИЮ. Множества кодов база не знает и знать не должна: перечень живёт одним
домом рядом с писателями, а второй дом в ``CHECK`` разошёлся бы с первым на
первом новом коде. Компоненту ``CHECK`` нет по той же причине: реестр
компонентов — ``app/health.py::HEALTH_COMPONENTS``, и его ключи проверяет дверь.

## Изоляция — механизмом: ``enable`` + ``force`` + политика ``for all``

``using`` И ``with check`` по ``app.tenant_id`` — форма всех таблиц проекта.
Замер ``06-04`` (CLAUDE.md § 6) знать заранее: для политики ``for all`` при
ОТСУТСТВУЮЩЕМ ``with check`` Postgres переиспользует ``using`` как проверку
вставки, поэтому проба «удалить ``with check``» ХОЛОСТА; узел изоляции краснеет
только подменой на ``with check (true)``. Предиката по тенанту в запросах к
журналу нет нигде — его делает RLS (довод ``app/queries/index_state.py:8-18``).

## Гранты: ``select, insert, delete``; ``update`` НЕ выдан

**``delete`` выдан ОСОЗНАННО и точечно — на эту одну таблицу.** Это журнал
НАБЛЮДЕНИЙ, а не командный журнал: строка не откатывается, не показывается в
ленте действий и не является доказательством действия (то доказательство —
``app.action_log``, бессрочный и append-only, D-15). Своё окно журнал подрезает
САМ, на записи (``app/failures.py::RETENTION``): удаление строк старше окна идёт
в той же транзакции, что вставка новой. Периодического прохода без вызывающего
фаза не заводит — урок ``D-09-28`` («функция была написана, проверена и не звана
никем»): у подрезки на записи вызывающий есть всегда, ровно тогда, когда журнал
растёт. Цена названа: прикладная роль умеет удалить ЛЮБУЮ строку журнала своего
тенанта, а не только старую; рубеж держит единственность двери (узел-греп
``test_one_door_writes_the_journal``: удаление прикладной ролью в ``src`` одно —
подрезка окна; уборка сида ходит владельцем и названа в узле поимённо), а не грант.

**``update`` не выдан: наблюдение не правится.** Строка, переписанная задним
числом, сообщала бы на экране о том, чего не было.

## Аудита нет — запись в ``NOT_AUDITED``, форма ``app.outbox``

Строка журнала — НАБЛЮДЕНИЕ процесса, а не действие человека или агента:
before/after-образы не откатываются, в ленте не показываются, а триггер удвоил бы
объём на каждом отказе мёртвого потребителя — по строке на перевыдачу.

## Два индекса — под два вопроса экрана

``(tenant_id, occurred_at desc)`` — окно раздела «Ошибки» и подрезка окна на
записи (обе спрашивают «строки контура по времени»); ``(tenant_id, component,
code)`` — группировка запроса ``11-10``.

## Право ``contour:read`` — обеими половинами, в ЭТУ ревизию

Состояние контура — сведение АДМИНИСТРАТОРА, а не менеджера: оно говорит о
процессах, очередях и отказах всего контура, а не о записях, которые человек
ведёт. Прецедент выбора — ``api/settings_team.py`` с ``user:read`` (оргструктура
целиком — администратору). Первая половина — ``_ADMIN`` в ``app/defaults.py``
(новые контуры); вторая — здесь (контуры, заведённые до ревизии). Поверхность,
которая право ТРЕБУЕТ, приезжает планом ``11-11``; до неё право стоит в
``AWAITING_A_COMMAND`` гейта полноты с названным владельцем. Имя права повторено
ЛИТЕРАЛОМ: миграции не импортируют приложение.

## Строк ревизия НЕ вставляет

Строку журнала кладёт одна дверь (``app/failures.py::record_failure``) и только
она. Ревизия, вставившая строку, завела бы второй путь записи.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0044_contour_journal"
down_revision: str | None = "0043_contour_commands"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0043. Одна форма на весь проект.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Форма кода (P11-25). Та же строка — ``CODE_PATTERN`` двери в ``app/failures.py``;
#: узел схемы читает её в ``pg_get_constraintdef``.
CODE_FORM = "^[a-z0-9_.]+$"

#: Имена констрейнтов и индексов — списком: их читают узлы.
CONTOUR_ERROR_CODE_FORM_CK = "contour_error_code_form_ck"
CONTOUR_ERROR_REASON_NOT_BLANK_CK = "contour_error_reason_not_blank_ck"
CONTOUR_ERROR_WINDOW_IDX = "contour_error_window_idx"
CONTOUR_ERROR_GROUP_IDX = "contour_error_group_idx"

#: Табличные гранты. ``delete`` ВЫДАН — под подрезку окна на записи, довод в
#: докстроке; ``update`` не выдан.
TABLE_GRANTS = "select, insert, delete"

#: Право чтения журнала и состояния контура — ДАННЫМИ, второй половиной к
#: ``DEFAULT_ROLES``. Роль одна: довод в докстроке.
READ_CAPABILITY = "contour:read"
READ_ROLE_CODE = "admin"


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма ``0019``–``0043`` дословно: предиката по тенанту нет (миграция
    исполняется владельцем, предмет — весь кластер), ``on conflict do nothing``
    делает операцию повторяемой и законными оба порядка первого развёртывания.
    """
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах — ЧЕРЕЗ соединение с ролью."""
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ---------------------------------------------------- 1. журнал отказов
    #
    # Строка сырая: одно событие — одна строка (довод в докстроке). `id` —
    # identity, а не uuid: порядок вставки и есть порядок наблюдения, а строку
    # ни одна поверхность не адресует снаружи.
    op.execute(
        f"""
        create table app.contour_error (
          id           bigint      generated always as identity primary key,
          tenant_id    uuid        not null references app.tenant(id),
          component    text        not null,
          code         text        not null,
          reason       text        not null,
          occurred_at  timestamptz not null default now(),
          constraint {CONTOUR_ERROR_CODE_FORM_CK}
            check (code ~ '{CODE_FORM}'),
          constraint {CONTOUR_ERROR_REASON_NOT_BLANK_CK}
            check (btrim(reason) <> '')
        )
        """
    )
    op.execute(
        "comment on table app.contour_error is"
        " 'Журнал отказов контура (OPS-06): отказ процесса, который иначе был бы виден"
        " только в логе контейнера, — с компонентом (ключ реестра app/health.py), машинным"
        " кодом (форма ^[a-z0-9_.]+$) и готовой русской причиной. Строка СЫРАЯ: одно событие"
        " отказа — одна строка; группировку по (component, code) делает запрос экрана"
        " (11-10). Журнал НАБЛЮДЕНИЙ, а не командный: DELETE выдан роли приложения под ОДНУ"
        " операцию — подрезку собственного окна на записи (app/failures.py::RETENTION);"
        " UPDATE не выдан — наблюдение не правится. Пишет ТОЛЬКО дверь record_failure.'"
    )
    op.execute(
        "comment on column app.contour_error.code is"
        " 'Машинный код отказа, выведенный из ТИПА отказа, а не из текста исключения."
        " Форма закрыта CHECK-ом и питоном двери; множество кодов живёт одним домом рядом"
        " с писателями (app/failures.py). Подписи во фронтенде у кода нет (P11-25).'"
    )
    op.execute(
        "comment on column app.contour_error.reason is"
        " 'Готовая русская строка с сервера (прецедент kind_label, P10-18). Дверь"
        " отвергает пустую, слишком длинную и несущую следы сырого исключения.'"
    )

    # ------------------------------------------------------------- 2. индексы
    op.execute(
        f"create index {CONTOUR_ERROR_WINDOW_IDX}"
        " on app.contour_error (tenant_id, occurred_at desc)"
    )
    op.execute(
        f"create index {CONTOUR_ERROR_GROUP_IDX} on app.contour_error (tenant_id, component, code)"
    )

    # Порядок внутри таблицы ФИКСИРОВАН и проверяется guard-тестами:
    # таблица → индексы → enable → force → политика → гранты. Триггера аудита нет
    # (запись в NOT_AUDITED).
    op.execute("alter table app.contour_error enable row level security")
    op.execute("alter table app.contour_error force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.contour_error
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # delete — под подрезку окна на записи (владелец назван комментарием таблицы).
    op.execute(f"grant {TABLE_GRANTS} on app.contour_error to {APP_ROLE}")

    # ------------------------------------------------------------- 3. право
    #
    # Вторая половина выдачи — существующим контурам. Первая — `_ADMIN` в
    # `app/defaults.py`, и она уезжает ТЕМ ЖЕ коммитом.
    _grant(READ_ROLE_CODE, READ_CAPABILITY)


def downgrade() -> None:
    """Снять журнал — вместе с политикой, грантами и правом. Пишется руками.

    Полон намеренно: контур, откатанный до ``0043``, обязан стать контуром, в
    котором журнала отказов не существует вовсе, и у ролей которого нет права его
    читать. Строки журнала уходят вместе с таблицей: это наблюдения, а не след
    действий — след действий (``app.action_log``) откат не трогает (D-15).
    """
    _revoke(READ_ROLE_CODE, READ_CAPABILITY)
    op.execute(f"revoke {TABLE_GRANTS} on app.contour_error from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.contour_error")
    op.execute("alter table app.contour_error no force row level security")
    op.execute("alter table app.contour_error disable row level security")
    op.execute(f"drop index app.{CONTOUR_ERROR_GROUP_IDX}")
    op.execute(f"drop index app.{CONTOUR_ERROR_WINDOW_IDX}")
    op.execute("drop table app.contour_error")
