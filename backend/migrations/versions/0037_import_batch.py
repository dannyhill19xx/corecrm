"""import_batch: дом предпросмотра импорта — доменная строка СО СРОКОМ

Revision ID: 0037_import_batch
Revises: 0036_deal
Create Date: 2026-09-23

## Два ``jsonb`` здесь ЗАКОННЫ — и законность объявлена раньше всего остального

Решение 10 владельца («только названные колонки, никаких мешков») действует на
всю фазу, и ``0035``/``0036`` исполняют его буквально: ноль колонок ``jsonb``.
Довод там дословный — гейт ``test_design_no_score.py`` читает ИМЕНА колонок, но
не содержимое мешка, и ``{"probability": 0.7}`` внутри ``metadata jsonb`` прошёл
бы зелёным. Решение адресовано СТАДИИ и СДЕЛКЕ — месту, где мешок выключил бы
половину запрета баллов.

``matched`` и ``errors`` у предпросмотра — другой предмет: это СТРОКИ ФАЙЛА
ЗАКАЗЧИКА (номер строки, что совпало и по какой идентичности; номер строки и
причина отказа), произвольные по составу и непригодные для колонок — файл
пишет посторонний, и состав его колонок не известен до разбора. Поля, за
которыми следит гейт баллов, здесь названы колонками ПОИМЁННО: три числа сводки
(``will_create``, ``will_match``, ``will_skip``), число строк, состояние. В
мешках лежат ТОЛЬКО номера строк файла, идентификаторы карточек, вид и значение
идентичности, ключ причины отказа — и узел плана ``10-16`` (там, где ключи
пишутся) утверждает, что ни один ключ внутри ``matched``/``errors`` не совпадает
с восьмью запрещёнными именами ``CONFIDENCE_SIGNALS``, спрашивая существующий
гейт, а не свой список. Без этого абзаца следующий читатель прочтёт ``jsonb``
как отмену решения 10; узел ``test_import_batch_schema.py`` требует, чтобы абзац
стоял первым, и сверяет ИМЕНА колонок ``jsonb``, а не их число.

## Аналога у этой строки в дереве НЕТ, и это сказано вслух

``10-PATTERNS § 4.1``: отложенная строка со сроком, применяемая ОТДЕЛЬНОЙ
командой, собрана из трёх половин. Форма доменной строки — ``app.email_draft``
(``0020``: строка, созданная одной командой и потреблённая другой; RLS,
``zz_audit``, per-tenant unique, композитная ссылка на автора). Колонка
``expires_at`` — форма ``app.session`` (``0002``), но у сессии нет ни аудита,
ни отката, а у предпросмотра есть оба: он ДОМЕН. Сметание — форма
``app/telephony/retention.py`` с периодическим вызывающим в поставке
(``corecrm sweep``, план ``10-15``, задача 2). Ни одна половина не покрывает
целого, и ревизия не выдаёт себя за существующий паттерн.

## Строка — НАМЕРЕНИЕ, ещё не ставшее записью

Строка содержит РЕЗУЛЬТАТ разбора и сопоставления (что создастся, что совпало,
что отвергнуто) — это намерение, «его класс — его СРОК» (``10-UI-SPEC``).
Доменные строки (клиенты, лица, идентичности) пишет команда ``import.apply``
плана ``10-16``, а не эта таблица и не ревизия. Поэтому у строки есть
``applied_at``: применённый предпросмотр — доказательство того, что импорт
БЫЛ, и сметание его не трогает (довод в ``app/imports/sweep.py``).

## ``expires_at not null`` — истечение есть ОБЪЯВЛЕННОЕ состояние, а не фильтр

Значение ставит команда создания (план ``10-16``) из ОДНОЙ константы сервера
(:data:`corecrm.app.imports.sweep.PREVIEW_TTL`, открытый вопрос 3 контракта:
число приезжает с сервера, литерала во фронтенде нет — правило ``05-14``).
Ревизия срока не ставит: умолчание в схеме было бы вторым домом числа. Запрос
чтения ОТДАЁТ ``expires_at``, а не молча фильтрует просроченное: экран, который
ГОВОРИТ «предпросмотр устарел» (P10-17, состояние 8 Экрана 37), и экран,
который просто пуст, — разные продукты. Право ``update`` на ``expires_at`` НЕ
выдано: срок не продлевается, иначе «предпросмотр хранится 24 часа» на экране
стало бы неправдой.

## ``state`` — закрытый перечень из четырёх, и ``parsing`` в нём не лишний

``parsing`` существует потому, что разбор идёт ФОНОМ (решение 11 владельца:
13,2 с на 50 000 строк — интерактивный ответ невозможен), и экран показывает
«Загружается» (состояние 3). ``ready`` — предпросмотр готов; ``failed`` — файл
не разобран, причина в ``parse_error``; ``applied`` — применён, и ``applied_at``
обязана быть заполнена ровно в этом состоянии (``import_batch_applied_ck``).

## Сводка держится ВТОРЫМ держателем — самой строкой

``will_create + will_match + will_skip = row_count`` — инвариант
``10-UI-SPEC § Данные``. Первый держатель — чистая ``summarise``
(``app/imports/parse.py``, план ``10-08``); второй — ``CHECK`` этой таблицы.
Сводка, не сходящаяся с файлом, скрывает потерянные строки, и на экране это
невидимо — база отказывает такой строке до того, как её кто-либо прочтёт.

## Дверь ``app.import_batch_expired_tenants`` — вторая definer-дверь под фоновую задачу

Сметание (``corecrm sweep``) — КРОСС-тенантный процесс, как релей и ingest:
оно обходит всех тенантов, у которых есть просроченные предпросмотры, и не
может жить под per-tenant GUC, а политика ``app.import_batch`` per-tenant.
Без обхода процесс видел бы ноль тенантов и «работал» с пустым результатом —
тот самый тихий отказ (Pitfall 6 фазы 3), и это ровно ``D-09-28`` другой
дорогой: сроки не сметаются нигде при зелёных узлах. Форма —
``app.mailbox_list`` (``0013``): дверь НАЗЫВАЕТ тенантов, работа идёт под их
RLS транзакцией ``_ingest_uow``. Дверь возвращает только идентификаторы
тенантов и ничего не пишет; правило «применённый не сметается» она не
повторяет — предфильтр по ``expires_at``, а правило живёт одним домом
(``app/imports/sweep.py``). Цена названа: процесс агента (``05-13``) отказался
заводить вторую дверь под watchdog, потому что у него была замена
(перевыдача JetStream); у сметания замены нет — без двери у него нет списка.
Объявлена в ``SECURITY_DEFINER_FUNCTIONS`` (``test_db_guards.py``) с причиной.

## ``delete`` выдан — под НАЗВАННУЮ операцию (форма ``0022:98-106``, ``0034``)

Единственный владелец ``delete`` — сметание просроченных предпросмотров
(``sweep_expired_imports``, процесс ``corecrm sweep``). Откат ``import.apply``
(``10-16``) ``delete`` на этой таблице не требует: применение — правка
``state``/``applied_at``, и обратный дифф — ``update``. Цена названа вслух:
роль приложения умеет удалить ЛЮБУЮ строку своего тенанта, а не только
просроченную; рубеж держит не грант, а единственность вызывающего (узел
``test_import_sweep.py`` считает продуктовых вызывающих: ровно один).

## Право ``client:import`` — ОБЕИМИ половинами, и в ЭТУ ревизию

Выдаётся ``admin`` и ``head`` здесь и в ``DEFAULT_ROLES`` (``app/defaults.py``)
— форма ``0036``. ``manager`` и ``agent`` — нет, и довод записан у декларации:
массовая заливка меняет СОСТАВ КОНТУРА, а не одну карточку. Команды импорта
(``import.preview``/``import.apply``, план ``10-16``) появятся уже с правом, и
до них оно стоит в ``AWAITING_A_COMMAND`` гейта полноты с названным сроком —
право без роли красило бы гейт, право без команды объявлено, а не умолчано.
Дописано в ``0037``, а не отдельной ревизией: на момент правки ревизия не
была применена ни на одном контуре (dev-контур стоял на ``0035`` 2026-09-23 —
проверено запросом к ``alembic_version`` ДО правки).

## Строк ревизия НЕ вставляет

Ревизия, вставляющая доменную строку, делает это мимо шины команд и мимо
``action_log`` — второй путь записи (довод ``api/documents.py:1-21``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0037_import_batch"
down_revision: str | None = "0036_deal"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0036. Одна форма на весь проект.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Имена констрейнтов и индексов — списком: их читают команды и узлы.
IMPORT_BATCH_TENANT_ID_UQ = "import_batch_tenant_id_uq"
IMPORT_BATCH_EXPIRY_IDX = "import_batch_expiry_idx"
IMPORT_BATCH_AUTHOR_SAME_TENANT_FK = "import_batch_author_same_tenant_fk"
IMPORT_BATCH_STATE_CK = "import_batch_state_ck"
IMPORT_BATCH_SUMMARY_ADDS_UP_CK = "import_batch_summary_adds_up_ck"
IMPORT_BATCH_COUNTS_NOT_NEGATIVE_CK = "import_batch_counts_not_negative_ck"
IMPORT_BATCH_APPLIED_CK = "import_batch_applied_ck"
IMPORT_BATCH_FILE_NAME_NOT_BLANK_CK = "import_batch_file_name_not_blank_ck"

#: Закрытый перечень состояний. Тот же, что :data:`STATES` в узлах схемы.
STATES: tuple[str, ...] = ("parsing", "ready", "failed", "applied")

#: Дверь перечисления тенантов с просроченными предпросмотрами. Имя читают
#: ``cli.py`` (вызов) и ``test_db_guards.py`` (контракт definer-функций).
EXPIRED_TENANTS_DOOR = "app.import_batch_expired_tenants"

#: Право импорта — ДАННЫМИ, второй половиной к ``DEFAULT_ROLES``. Роли —
#: ``admin`` и ``head``; ``manager`` и ``agent`` не получают (довод в докстроке).
IMPORT_CAPABILITY = "client:import"
IMPORT_ROLE_CODES: tuple[str, ...] = ("admin", "head")

#: Табличные гранты. ``delete`` ВЫДАН — под сметание срока, довод в докстроке.
TABLE_GRANTS = "select, insert, delete"

#: Колонки, доступные правке: исход разбора, сводка, мешки, применение и
#: отметка правки. ``expires_at`` НЕ входит (срок не продлевается),
#: ``created_by``/``file_*``/``content_hash`` не входят (файл — тот, что
#: загрузили). Узел равенства множеств — ``test_import_batch_schema.py``.
UPDATABLE_COLUMNS = (
    "state, parse_error, row_count, will_create, will_match, will_skip,"
    " matched, errors, applied_at, updated_at"
)


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизия ``0022`` ДОСЛОВНО: предиката по тенанту нет (миграция
    исполняется владельцем, предмет — весь кластер), ``on conflict do nothing``
    делает операцию повторяемой и делает законными оба порядка первого
    развёртывания — миграции до сида и сид до миграций.
    """
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах — через соединение с ``app.role``."""
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ---------------------------------------------------- 1. предпросмотр
    #
    # Два `jsonb` — ЗАКОННЫ, довод первым разделом докстроки. Мешки `not null`
    # с пустым списком по умолчанию: «совпадений нет» — это `[]`, а не NULL,
    # иначе состояние 6 Экрана 37 («секция отсутствует, число 0 остаётся»)
    # различало бы два одинаковых ответа.
    states = ", ".join(f"'{state}'" for state in STATES)
    op.execute(
        f"""
        create table app.import_batch (
          id              uuid        not null primary key,
          tenant_id       uuid        not null references app.tenant(id),
          created_by      uuid        not null,
          file_name       text        not null,
          file_size_bytes bigint      not null,
          file_format     text        not null,
          content_hash    text        not null,
          row_count       integer     not null default 0,
          will_create     integer     not null default 0,
          will_match      integer     not null default 0,
          will_skip       integer     not null default 0,
          state           text        not null default 'parsing',
          parse_error     text,
          matched         jsonb       not null default '[]'::jsonb,
          errors          jsonb       not null default '[]'::jsonb,
          expires_at      timestamptz not null,
          applied_at      timestamptz,
          created_at      timestamptz not null default now(),
          updated_at      timestamptz not null default now(),
          constraint {IMPORT_BATCH_AUTHOR_SAME_TENANT_FK}
            foreign key (tenant_id, created_by) references app.app_user (tenant_id, id),
          constraint {IMPORT_BATCH_STATE_CK}
            check (state in ({states})),
          constraint {IMPORT_BATCH_SUMMARY_ADDS_UP_CK}
            check (will_create + will_match + will_skip = row_count),
          constraint {IMPORT_BATCH_COUNTS_NOT_NEGATIVE_CK}
            check (row_count >= 0 and will_create >= 0 and will_match >= 0 and will_skip >= 0),
          constraint {IMPORT_BATCH_APPLIED_CK}
            check ((state = 'applied') = (applied_at is not null)),
          constraint {IMPORT_BATCH_FILE_NAME_NOT_BLANK_CK}
            check (btrim(file_name) <> '')
        )
        """
    )
    op.execute(
        "comment on table app.import_batch is"
        " 'Предпросмотр импорта клиентов из файла (DATA-03, DATA-04): НАМЕРЕНИЕ,"
        " ещё не ставшее записью — результат разбора и сопоставления, который"
        " применит отдельная команда import.apply (10-16). Его класс — его СРОК"
        " (expires_at). Аналога в дереве нет: форма строки — app.email_draft,"
        " срок — app.session, сметание — telephony/retention.py. DELETE выдан"
        " роли приложения под ОДНУ названную операцию — сметание просроченных"
        " предпросмотров (sweep_expired_imports, процесс corecrm sweep); применённый"
        " предпросмотр сметание не трогает. Два jsonb (matched, errors) — законное"
        " исключение из решения 10 владельца: строки файла заказчика произвольны"
        " по составу; поля сводки и состояние названы колонками поимённо.'"
    )
    op.execute(
        "comment on column app.import_batch.expires_at is"
        " 'Срок предпросмотра. NOT NULL: бессрочного предпросмотра не бывает."
        " Значение ставит команда создания из ОДНОЙ константы сервера"
        " (app.imports.sweep.PREVIEW_TTL), ревизия умолчания не даёт — второй дом"
        " числа. Истечение — ОБЪЯВЛЕННОЕ состояние экрана (P10-17, состояние 8"
        " Экрана 37: «Предпросмотр устарел»), а не фильтр: запрос чтения отдаёт"
        " expires_at, а не молча прячет просроченное. Право update на колонку не"
        " выдано — срок не продлевается.'"
    )
    op.execute(
        "comment on column app.import_batch.state is"
        " 'Закрытый перечень: parsing / ready / failed / applied. parsing существует"
        " потому, что разбор идёт ФОНОМ (решение 11 владельца: 13,2 с на 50 000"
        " строк), и экран показывает «Загружается». applied заполняется вместе с"
        " applied_at (import_batch_applied_ck) и не сметается по сроку.'"
    )
    op.execute(
        "comment on column app.import_batch.matched is"
        " 'Совпадения по идентичностям: список {row, client_id, identity_kind,"
        " identity_value}. jsonb ЗАКОНЕН (исключение из решения 10, довод в"
        " докстроке ревизии): это строки файла заказчика. Числа похожести внутри"
        " нет и быть не может — совпадение ТОЧНОЕ (решение 4 владельца), а ключи"
        " мешка сверяет с CONFIDENCE_SIGNALS узел плана 10-16.'"
    )
    op.execute(
        "comment on column app.import_batch.errors is"
        " 'Отказы строк: список {row, reason}, row — номер строки ФАЙЛА, reason —"
        " ключ закрытого перечня app.imports.parse.Reason (слово с сервера, P10-18)."
        " jsonb ЗАКОНЕН по тому же доводу, что matched. Строки с ошибками не"
        " применяются — это сказано на экране словом, а не молчанием.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Уникальность per-tenant — та же форма, что у `app.email_draft` и
    # `app.deal`: композитная ссылка на строку невыразима без неё, а глобальная
    # была бы каналом утечки факта существования чужой записи (STACK.md §6).
    op.execute(
        f"create unique index {IMPORT_BATCH_TENANT_ID_UQ} on app.import_batch (tenant_id, id)"
    )
    # Индекс сметания: проход спрашивает «просроченные этого тенанта», и без
    # индекса каждый проход был бы обходом всех предпросмотров тенанта.
    op.execute(
        f"create index {IMPORT_BATCH_EXPIRY_IDX} on app.import_batch (tenant_id, expires_at)"
    )

    # Порядок внутри таблицы ФИКСИРОВАН и проверяется guard-тестами:
    # таблица → индексы → enable → force → политика → гранты → триггер.
    op.execute("alter table app.import_batch enable row level security")
    op.execute("alter table app.import_batch force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.import_batch
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # delete — под сметание срока (владелец назван комментарием таблицы).
    # update КОЛОНОЧНЫЙ: довод при объявлении UPDATABLE_COLUMNS.
    op.execute(f"grant {TABLE_GRANTS} on app.import_batch to {APP_ROLE}")
    op.execute(f"grant update ({UPDATABLE_COLUMNS}) on app.import_batch to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.import_batch
          for each row execute function audit.log_change('id')
        """
    )

    # ------------------------------------------------------------- 3. дверь
    #
    # Кросс-тенантный обход для `corecrm sweep` — довод в докстроке. Только
    # `expires_at < p_now`: правило про применённый предпросмотр живёт одним
    # домом в `app/imports/sweep.py`. `distinct` + `order by` — детерминированный
    # порядок обхода, чтобы два прохода не расходились в порядке тенантов.
    op.execute(
        f"""
        create function {EXPIRED_TENANTS_DOOR}(p_now timestamptz)
        returns table (tenant_id uuid)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select distinct b.tenant_id
            from app.import_batch as b
           where b.expires_at < p_now
           order by b.tenant_id
        $$
        """
    )
    op.execute(f"revoke all on function {EXPIRED_TENANTS_DOOR}(timestamptz) from public")
    op.execute(f"grant execute on function {EXPIRED_TENANTS_DOOR}(timestamptz) to {APP_ROLE}")

    # ------------------------------------------------------------- 4. право
    #
    # Вторая половина выдачи — существующим тенантам. Первая — `DEFAULT_ROLES`.
    for code in IMPORT_ROLE_CODES:
        _grant(code, IMPORT_CAPABILITY)


def downgrade() -> None:
    """Снять предпросмотр — вместе с политикой, правами и триггером.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.

    Полон намеренно: контур, откатанный до ``0036``, обязан стать контуром, в
    котором предпросмотра не существует вовсе. Строки ``app.action_log`` и
    ``audit.change_log`` откат не трогает и трогать не может: журнал бессрочен
    и append-only (D-15). Схема уходит, след остаётся.
    """
    for code in IMPORT_ROLE_CODES:
        _revoke(code, IMPORT_CAPABILITY)
    op.execute(f"drop function {EXPIRED_TENANTS_DOOR}(timestamptz)")
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.import_batch")
    op.execute(f"revoke update ({UPDATABLE_COLUMNS}) on app.import_batch from {APP_ROLE}")
    op.execute(f"revoke {TABLE_GRANTS} on app.import_batch from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.import_batch")
    op.execute("alter table app.import_batch no force row level security")
    op.execute("alter table app.import_batch disable row level security")
    op.execute(f"drop index app.{IMPORT_BATCH_EXPIRY_IDX}")
    op.execute(f"drop index app.{IMPORT_BATCH_TENANT_ID_UQ}")
    op.execute("drop table app.import_batch")
