"""pipeline_and_stages: воронка и её стадии — дом настраиваемого порядка

Revision ID: 0035_pipeline_and_stages
Revises: 0034_retention_deletes_the_cache
Create Date: 2026-09-22

``DEAL-02`` требует настраиваемых СТАДИЙ, а не воронок, и решение 1 владельца
читает это буквально: воронка у тенанта одна, схема закладывается под многие.
Отсюда две таблицы, а не одна с перечислением: вторая воронка становится
СТРОКОЙ, а не миграцией, и стоит это ровно одного внешнего ключа.

## Форма взята у ``app.custom_field_def``, а не у HubSpot

Роадмап назвал референсом HubSpot Pipelines API, и разведка подтвердила, что
его ``displayOrder`` — правильная форма: целое, индексируемое, переживающее
вставку в середину. Но **эта форма уже лежит в дереве** — ревизия ``0006``,
«настраиваемость полей», тот же класс задачи: ``position int not null``,
``archived_at`` вместо удаления, ``tenant_id`` первой колонкой каждого индекса.
Референс подтверждает, что форма верна; дерево даёт её уже проверенной под RLS,
под аудит-триггер и под гейты.

## Чего у HubSpot НЕ берётся, и первое — прямая угроза

**``metadata jsonb`` у стадии НЕ ЗАВОДИТСЯ** (решение 10 владельца). Довод —
дыра в ДЕЙСТВУЮЩЕМ гейте, найденная замером: ``test_design_no_score.py`` читает
ИМЕНА колонок DDL и ИМЕНА свойств OpenAPI, но не содержимое ``jsonb``. Значит
колонка-мешок, в которой через полгода окажется ``{"probability": 0.7}``,
прошла бы оба его узла ЗЕЛЁНЫМИ, и число вероятности доехало бы до экрана через
поверхность, которую гейт считает чистой. А у HubSpot ``metadata.probability``
для сделок **обязателен** — то есть копирование формы внесло бы ровно то поле,
которое продукт запретил трижды (критерий 1 роадмапа, ``AGENT-17``, гейт).

Нужные поля объявляются колонками ПОИМЁННО — тогда их видит гейт. Шестая
колонка будет стоить миграции, и это правильная цена за то, что запрет держит
гейт, а не нрав.

**Блокировка удаления непустой стадии тоже не берётся.** HubSpot не даёт убрать
стадию, пока на ней есть записи; наш контракт решил обратное и записал довод
(P10-16): «стадия, которую нельзя убрать, пока на ней хоть одна сделка, не
убирается никогда — сделки на доске есть всегда». Диалог Экрана 36 — ВЫБОР
ПРЕДМЕТА: он называет число сделок и требует стадию-приёмник, а перенос и
архивация едут ОДНОЙ командой в ОДНОЙ транзакции.

## Уникальность позиции — `deferrable initially immediate`, и это ЗАМЕР

Кнопки «Выше»/«Ниже» порождают транспозицию соседей, и одним ``UPDATE`` она
проходит через состояние, где две позиции совпадают. Замер на PostgreSQL 18.4
(``tests/integration/test_pipeline_order.py``):

* обычный ``unique`` падает ``duplicate key value violates unique constraint``
  на ЛЮБОЙ транспозиции — и соседей, и крайних;
* ``deferrable initially immediate`` пропускает обмен ОДНИМ оператором **без**
  ``set constraints``: у отложенного констрейнта проверка уходит на конец
  оператора, а не идёт построчно;
* два отдельных ``UPDATE`` в одной транзакции падают и на нём — вот здесь
  ``set constraints app.stage_tenant_pipeline_position_uq deferred`` становится
  единственным средством.

``initially immediate``, а НЕ ``initially deferred``: немедленная проверка
остаётся умолчанием, и откладывает её только тот, кто попросил явно.
``initially deferred`` отложил бы проверку у ВСЕХ писателей — то есть у всех
вынес бы отказ на ``COMMIT``, далеко от оператора, который его вызвал.

Отложенность выражается только КОНСТРЕЙНТОМ: у уникального ИНДЕКСА её нет, и
``alter table … alter constraint … not deferrable`` уникальностям недоступен —
PostgreSQL 18.4 отвечает ДОСЛОВНО ``constraint
"stage_tenant_pipeline_position_uq" of relation "stage" is not a foreign key
constraint`` — имя таблицы БЕЗ схемы, и цитата выписана с замера, а не по
памяти: пересказанное сообщение об ошибке не находится грепом тем, кто на
него наткнулся.

## Уникальность имени среди живых — решение, а не аккуратность

``10-UI-SPEC § Экран 36`` требует доступных имён кнопок «Поднять стадию
„{Переговоры}“». Три одинаково названные стадии дают три неразличимые кнопки, а
меню «Перенести на стадию» — три неразличимых пункта. HubSpot одинаковые
``label`` разрешает и разводит их алфавитом, то есть не решает эту задачу
вовсе. Индекс ЧАСТИЧНЫЙ (``where archived_at is null``): архивированная стадия
имя отпускает, иначе «убрать и завести заново» перестало бы быть возможным.

## `delete` не выдан ни одной из двух таблиц

Дословная копия решения ``0006``: «архивация — единственный способ убрать поле
с поверхностей. Отсутствие права делает утверждение „определение переживает
откат“ свойством конструкции, а не дисциплины: команду физического удаления
просто некому исполнить». Следствие для плана ``10-04``: ``stage.create``
объявляется ``COMPENSATABLE``, продуктовая компенсация — ``stage.archive``.

``update`` сужен КОЛОНКАМИ (приём ``0030``/``0031``): ``pipeline_id`` в список
не входит — перенести стадию в другую воронку значило бы поменять состав ОБЕИХ,
и это не правка поля.

## Строку-дефолт воронки ревизия НЕ заводит

Ревизия, вставляющая доменную строку, делает это мимо шины команд и мимо
``action_log`` — то есть заводит ВТОРОЙ путь записи (дословный довод
``api/documents.py:1-21``). Дефолтную воронку со стадиями заводит онбординг и
сид (планы ``10-05`` и ``10-26``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0035_pipeline_and_stages"
down_revision: str | None = "0034_retention_deletes_the_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0034. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Предел длины названия — ТОТ ЖЕ, что ``STAGE_NAME_MAX`` в
#: ``app/deals/stages.py``. Приложение обязано отказать раньше и понятнее, база
#: — отказать вообще всегда (``app/custom_fields.py:81-83`` дословно).
NAME_MAX = 60

#: Имена констрейнтов и индексов — списком, потому что их будут читать КОМАНДЫ.
#: Конфликт по ИМЕНИ констрейнта — приём ``custom_field_create.py:186-189``, и
#: второй список имён в обработчике был бы вторым домом того же решения.
PIPELINE_TENANT_ID_UQ = "pipeline_tenant_id_uq"
STAGE_TENANT_ID_UQ = "stage_tenant_id_uq"
STAGE_TENANT_ID_PIPELINE_UQ = "stage_tenant_id_pipeline_uq"
STAGE_TENANT_PIPELINE_POSITION_UQ = "stage_tenant_pipeline_position_uq"
STAGE_LIVE_NAME_UQ = "stage_live_name_uq"
STAGE_PIPELINE_SAME_TENANT_FK = "stage_pipeline_same_tenant_fk"

#: Табличные гранты. ``delete`` не выдан НИ ОДНОЙ — довод в докстроке.
TABLE_GRANTS = "select, insert"

#: Колонки, доступные правке. Один список на обе таблицы: у воронки и у стадии
#: правятся ровно название, порядок и отметка архивации — и это совпадение, а
#: не общность, поэтому список объявлен один раз и назван по обеим.
UPDATABLE_COLUMNS = "name, position, archived_at, updated_at"

#: Роль, которой достаются права стадий. ОДНА, и это решение.
#:
#: Состав воронки — настройка контура, а не работа с записями: тот же класс, что
#: ``custom_field:create``, и тот же владелец. Ни руководитель, ни менеджер их не
#: получают — иначе «поменять порядок стадий» стало бы действием, доступным
#: каждому, кто видит доску, а доску видят все.
#:
#: **Агенту не выдаётся ни одно, и довод дословный**
#: (``commands/custom_field_create.py:8-12``): «агент не заводит себе
#: инструменты… в фазе 5 это же ограничение не даст промпт-инжекшну „заведи поле
#: и запиши туда“ стать путём обхода валидации». Стадия — та же поверхность:
#: агент, умеющий завести стадию, умеет обойти любую проверку состава воронки.
STAGE_ROLE_CODE = "admin"

#: Три права, а не одно. Завести стадию, переставить её и убрать — разные
#: действия с разной обратимостью, и одно право на все три сделало бы
#: перестановку неотличимой от убирания в журнале (та же причина, по которой
#: ``task:create`` отделено от ``task:close``).
STAGE_CAPABILITIES: tuple[str, ...] = ("stage:create", "stage:reorder", "stage:archive")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизия ``0022`` ДОСЛОВНО: предиката по тенанту нет (миграция
    исполняется владельцем, предмет — весь кластер), ``on conflict do nothing``
    делает операцию повторяемой и делает законными оба порядка первого
    развёртывания — миграции до сида и сид до миграций.

    Копируется, а не пишется своими словами, намеренно: переписанная функция
    выдачи прав — это второе место, где выдача может разойтись с первым.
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
    удаление «всех строк с таким правом» унесло бы право у любой другой роли,
    которой его выдали бы потом.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ------------------------------------------------------------ 1. воронка
    op.execute(
        f"""
        create table app.pipeline (
          id          uuid        not null primary key,
          tenant_id   uuid        not null references app.tenant(id),
          name        text        not null
            check (length(btrim(name)) > 0 and length(btrim(name)) <= {NAME_MAX}),
          position    int         not null default 0,
          archived_at timestamptz,
          created_at  timestamptz not null default now(),
          updated_at  timestamptz not null default now()
        )
        """
    )
    op.execute(
        "comment on table app.pipeline is"
        " 'Воронка продаж (DEAL-02). У тенанта она одна, и строку-дефолт заводит"
        " онбординг, а не эта ревизия: ревизия, вставляющая доменную строку,"
        " делает это мимо шины команд и мимо action_log. Схема заложена под"
        " многие — вторая воронка становится СТРОКОЙ, а не миграцией.'"
    )

    # Уникальность per-tenant: без неё композитная ссылка на воронку невыразима,
    # а глобальная была бы каналом утечки факта существования чужой записи
    # (STACK.md §6: ошибки целостности RLS не подавляет).
    #
    # Индекса по `position` у воронки НЕТ, и это утверждение, а не пропуск: у
    # тенанта одна строка, и индекс под сортировку одной строки платился бы на
    # каждой вставке, ничего не ускоряя. Он приедет вместе с переключателем
    # воронок, если тот приедет.
    op.execute(f"create unique index {PIPELINE_TENANT_ID_UQ} on app.pipeline (tenant_id, id)")

    # Порядок внутри таблицы ФИКСИРОВАН и проверяется guard-тестами:
    # таблица → индексы → enable → force → политика → гранты → триггер.
    op.execute("alter table app.pipeline enable row level security")
    op.execute("alter table app.pipeline force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.pipeline
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {TABLE_GRANTS} on app.pipeline to {APP_ROLE}")
    op.execute(f"grant update ({UPDATABLE_COLUMNS}) on app.pipeline to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.pipeline
          for each row execute function audit.log_change('id')
        """
    )

    # ------------------------------------------------------------- 2. стадия
    #
    # Ни одной колонки `jsonb`: решение 10 владельца, довод — в докстроке
    # модуля. Поля объявляются поимённо, потому что поимённые видит гейт.
    op.execute(
        f"""
        create table app.stage (
          id          uuid        not null primary key,
          tenant_id   uuid        not null references app.tenant(id),
          pipeline_id uuid        not null,
          name        text        not null
            check (length(btrim(name)) > 0 and length(btrim(name)) <= {NAME_MAX}),
          position    int         not null,
          archived_at timestamptz,
          created_at  timestamptz not null default now(),
          updated_at  timestamptz not null default now(),
          constraint {STAGE_PIPELINE_SAME_TENANT_FK}
            foreign key (tenant_id, pipeline_id) references app.pipeline (tenant_id, id),
          constraint {STAGE_TENANT_PIPELINE_POSITION_UQ}
            unique (tenant_id, pipeline_id, position) deferrable initially immediate
        )
        """
    )
    op.execute(
        "comment on table app.stage is"
        " 'Стадия воронки (DEAL-02). Колонок jsonb у неё НЕТ и не будет: гейт"
        " test_design_no_score.py читает имена колонок, но не содержимое мешка,"
        ' и {"probability": 0.7} внутри него прошёл бы зелёным. Убирание'
        " стадии — архивация: delete прикладной роли не выдан.'"
    )
    op.execute(
        "comment on column app.stage.position is"
        " 'Порядок ЗАДАН, а не выведен: у стадии нет машинного ключа, и"
        " сортировка (position, name) меняла бы порядок колонок доски при"
        " переименовании. Тотальность держит уникальность"
        " (tenant_id, pipeline_id, position), а она DEFERRABLE INITIALLY"
        " IMMEDIATE — обмен двух СОСЕДНИХ позиций одним UPDATE проходит через"
        " состояние, где они совпадают. INITIALLY DEFERRED отложил бы проверку"
        " у ВСЕХ писателей; откладывает её только тот, кто попросил явным"
        " SET CONSTRAINTS внутри своей транзакции.'"
    )

    op.execute(f"create unique index {STAGE_TENANT_ID_UQ} on app.stage (tenant_id, id)")
    # Под КОМПОЗИТНЫЙ внешний ключ сделки (план 10-04): сделка обязана ссылаться
    # и на стадию, и на её воронку одной ссылкой, иначе перенос между воронками
    # оставил бы сделку на стадии чужой воронки — и RLS такую строку ПОКАЗАЛА
    # БЫ, потому что предикат смотрит на tenant_id.
    op.execute(
        f"create unique index {STAGE_TENANT_ID_PIPELINE_UQ}"
        f" on app.stage (tenant_id, id, pipeline_id)"
    )
    # Частичный: архивированная стадия имя ОТПУСКАЕТ. `lower(name)` — потому что
    # «Переговоры» и «переговоры» неразличимы на слух скринридера и в меню
    # «Перенести на стадию».
    op.execute(
        f"create unique index {STAGE_LIVE_NAME_UQ}"
        f" on app.stage (tenant_id, pipeline_id, lower(name))"
        f" where archived_at is null"
    )

    op.execute("alter table app.stage enable row level security")
    op.execute("alter table app.stage force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.stage
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {TABLE_GRANTS} on app.stage to {APP_ROLE}")
    op.execute(f"grant update ({UPDATABLE_COLUMNS}) on app.stage to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.stage
          for each row execute function audit.log_change('id')
        """
    )

    # --------------------------------------------------------------- 3. ДАННЫЕ
    #
    # ВТОРАЯ половина выдачи прав. Первая — `app/defaults.py` (`DEFAULT_ROLES`):
    # отсюда права берут онбординг, сид и актор ПРОЦЕССА, который строит набор В
    # КОДЕ и в базу за ним не ходит. Правка только той половины оставила бы без
    # прав СУЩЕСТВУЮЩИЕ контуры — сид у них отработал, роли созданы, и декларация
    # до них не доедет никогда. Правка только этой — свежие контуры.
    #
    # Порядок при первом развёртывании законен любой: миграции отрабатывают ДО
    # того, как сид создаст тенанта, — то есть здесь ревизия проходит по пустому
    # множеству и выдаёт ноль строк, а всё нужное новый тенант берёт из
    # `DEFAULT_ROLES`. `on conflict do nothing` делает оба порядка законными.
    for capability in STAGE_CAPABILITIES:
        _grant(STAGE_ROLE_CODE, capability)


def downgrade() -> None:
    """Снять обе таблицы в обратном порядке — вместе с правами и политиками.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет таблицу, политику или
    право, объявляет откат существующим и им не является. Контур, откатанный до
    ``0034``, обязан стать контуром, в котором воронки не существует вовсе.

    Строки ``app.action_log`` о правках состава воронки откат НЕ трогает и
    трогать не может: журнал бессрочен и append-only (D-15). Схема уходит, след
    того, что ею пользовались, остаётся.

    Права снимаются ПЕРВЫМИ: контур, откатанный до ``0034``, — контур, в котором
    стадий не существует, и право настраивать их в нём декоративно. Ревизия, чей
    ``downgrade`` оставляет право, объявляет откат существующим и им не является.
    """
    for capability in STAGE_CAPABILITIES:
        _revoke(STAGE_ROLE_CODE, capability)

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.stage")
    op.execute(f"revoke update ({UPDATABLE_COLUMNS}) on app.stage from {APP_ROLE}")
    op.execute(f"revoke {TABLE_GRANTS} on app.stage from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.stage")
    op.execute("alter table app.stage no force row level security")
    op.execute("alter table app.stage disable row level security")
    op.execute(f"drop index app.{STAGE_LIVE_NAME_UQ}")
    op.execute(f"drop index app.{STAGE_TENANT_ID_PIPELINE_UQ}")
    op.execute(f"drop index app.{STAGE_TENANT_ID_UQ}")
    op.execute("drop table app.stage")

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.pipeline")
    op.execute(f"revoke update ({UPDATABLE_COLUMNS}) on app.pipeline from {APP_ROLE}")
    op.execute(f"revoke {TABLE_GRANTS} on app.pipeline from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.pipeline")
    op.execute("alter table app.pipeline no force row level security")
    op.execute("alter table app.pipeline disable row level security")
    op.execute(f"drop index app.{PIPELINE_TENANT_ID_UQ}")
    op.execute("drop table app.pipeline")
