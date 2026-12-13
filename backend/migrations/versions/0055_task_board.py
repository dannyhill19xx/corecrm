"""task_board: этапы задач контура, ранг карточки и рубеж «закрыта ⇔ финальный этап»

Revision ID: 0055_task_board
Revises: 0054_contour_liveness
Create Date: 2026-12-07

## Предмет — фаза 12.2 «Доска задач», критерии 1, 5 и 6

Задачи контура получают то, что у сделок есть с фазы 10: этапы, которые контур настраивает
сам (``app.task_stage``), и ручной порядок карточек внутри этапа (``app.task.rank``). Сама
задача не меняется: «закрыта» остаётся колонкой ``closed_at`` — на ней держатся «На сегодня»,
напоминание и индекс ``task_tenant_due_open_ix``, — но становится СЛЕДСТВИЕМ этапа: задача на
финальном этапе закрыта, на рабочем — открыта. Этапы по умолчанию — «Новая · В работе · На
проверке · Готово», последний финальный (решения владельца 2026-12-07, B2).

## Шаги — в несущем порядке (форма ``0046``: колонка → засев → not null → индекс)

1. ``app.task_stage`` формой ``0035``: позиция уникальна ``deferrable initially immediate``
   (обмен соседей одним оператором), имя живого этапа уникально без учёта регистра, финальный
   этап у контура ровно один (частичный уникальный индекс) и в архив невыразим (``check``).
2. Засев: каждому ЖИВОМУ контуру (``deleted_at is null`` — надгробие ``0047`` этапов не
   получает, иначе уборка контура нашла бы остаток) — четыре этапа.
3. ``app.task.stage_id`` и ``app.task.rank`` — пустыми на миг засева.
4. Перенос задач на этапы при ПОГАШЕННОМ ``zz_audit`` на ``app.task``: открытые — на первый
   этап (порядок «ближайший срок выше»), закрытые — на финальный («последняя закрытая выше»).
5. ``not null`` обеим колонкам и композитный внешний ключ «тот же тенант».
6. Индекс окна колонки доски ``(tenant_id, stage_id, rank, id)`` и индекс закрытых: все
   закрытые задачи живут на финальном этапе вечно, и без него счёт «закрытые за 14 дней» читал
   бы всю историю закрытий.
7. RLS + ``FORCE`` + политика обеими половинами + гранты + ``zz_audit`` на ``app.task_stage``
   — ПОСЛЕ засева: засеянные строки образов не получают (довод (б) ниже).
8. ``update`` на ``app.task`` сужен колонками: ``client_id`` (``client.merge``), ``closed_at``,
   ``stage_id``, ``rank``. До ревизии он был табличным (``0022``).
9. Рубеж в базе — функция ``app.task_stage_fits()`` и неотложенный триггер ``task_stage_fits``.
10. Права, вторая половина (первая — ``app/defaults.py``): ``task:move`` — трём ролям людей и
    агенту, ``task_stage:create|rename|reorder|archive`` — администратору.

## Три довода, которые ревью обязано прочитать до того, как «починит»

**(а) Явное исключение из правила ``0035`` «ревизия доменных строк не вставляет».** Правило
запрещает ВТОРОЙ путь записи доменной строки, когда первый — шина команд — доступен. Здесь он
недоступен по построению: колонке ``stage_id not null`` нужна строка этапа ДО ``alter``, а
миграция не может позвать шину — она не импортирует приложение и исполняется владельцем до
старта API. Цена названа: строки этапов, засеянные этой ревизией, не имеют строки
``action_log``, а задачи — образа переезда на этап. Новые контуры получают этапы командой
(онбординг и сид, план ``12.2-05``), то есть правило ``0035`` для них в силе.

**(б) Почему аудит ``zz_audit`` погашен на переносе задач.** Перенос — достройка схемы, а
не доменное событие. Образ ``audit.change_log`` с пустым ``action_id`` — «событие, которого
никто не совершал» (урок ``D-10-37``). Он же сделал бы откат КАЖДОЙ старой постановки задачи
конфликтным с неизвестным автором: для ``op = 'I'`` любой поздний образ строки — конфликт
(``revert_conflict._CONFLICTS_SQL``). Таблица этапов аудитом не гасится — триггер ей ставится
после засева. Прецедента в ревизиях нет; аналог по механике — ``loader.set_triggers`` сида.

**(в) Почему ТРИГГЕР, вопреки докстроке ``app/deals/stages.py`` (``can_archive``), которая
прямо отвергает триггер для продуктового правила.** Там правило — свойство МНОЖЕСТВА строк
(«у воронки хотя бы одна живая стадия»), и его объясняет диалог: спрятать его в триггер значило
бы спрятать продуктовое правило туда, где его не видно ни команде, ни диалогу. Здесь — инвариант
ОДНОЙ строки через ссылку («закрыта ⇔ её этап финальный; этап живой»), и пишет мимо команд
generic-откат (``action_revert.py``: он применяет ``changed_cols`` откатываемого действия, не
зная правил задачи). Без рубежа в базе два достижимых пути молча дают «закрыта на рабочем» или
«открыта на финальном»: принудительный откат переноса поверх позднего закрытия и откат
``task.close``, сделанного до этой ревизии (его образ не знает ``stage_id``). Рубеж:

* НЕ ``deferrable``: откатчик ставит ``set constraints all deferred``, и отложенное нарушение
  всплыло бы на ``COMMIT`` вне классификатора — 500. Обычный AFTER-триггер срабатывает в конце
  оператора, внутри ``_apply_change``, и ловится (нейтральный отказ — план ``12.2-02``).
* Исполняется правами ВЫЗЫВАЮЩЕГО, а не владельца: читает ``app.task_stage`` под RLS
  писателя; ``execute`` отозван у ``public`` и выдан роли приложения — форма ``0054``.
* Имя — НЕ ``zz_*`` и НЕ ``aa_*_append_only``: ``loader.audit_triggers_of`` гасит триггеры
  этой конвенции на время меток сида, и рубеж погас бы вместе с аудитом.
* Отказ — ``check_violation`` с именем констрейнта (``task_stage_live``,
  ``task_closed_iff_final``): шина читает ``diag.constraint_name``.

## Откат схемы

Полный, форма ``0035``/``0047``: права ПЕРВЫМИ (право без схемы декоративно) → триггер и
функция → индексы → внешний ключ → колонки → колоночный ``update`` на ``app.task`` снимается и
табличный возвращается (форма ``0022``) → таблица этапов целиком. ``closed_at`` откат
переживает. Строки ``action_log`` и ``history_event`` команд фазы остаются (append-only, D-15);
откат их действий после даунгрейда отвечает ``JOURNAL_OUT_OF_SYNC`` (колонок, о которых знает
образ, больше нет) — штатное поведение generic-механизма.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0055_task_board"
down_revision: str | None = "0054_contour_liveness"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0054. Одна форма на весь проект: расхождение форм
#: между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Предел длины названия — ТОТ ЖЕ, что ``STAGE_NAME_MAX`` в ``app/deals/stages.py``: строки
#: Экранов 36 и 43 одной геометрии. Приложение отказывает раньше и понятнее, база — всегда.
NAME_MAX = 60

#: Этапы по умолчанию ЛИТЕРАЛОМ — миграции не импортируют приложение. Второй дом —
#: ``app/tasks/stages.DEFAULT_TASK_STAGE_NAMES``; их равенство держит узел плана ``12.2-02``.
#: Последний — финальный.
DEFAULT_STAGE_NAMES: tuple[str, ...] = ("Новая", "В работе", "На проверке", "Готово")

#: Имена констрейнтов и индексов — списком: их читают команды (конфликт по ИМЕНИ, приём
#: ``stage_create.py``) и откатчик (``_neutral_conflict``).
TASK_STAGE_TENANT_POSITION_UQ = "task_stage_tenant_position_uq"
TASK_STAGE_TENANT_ID_UQ = "task_stage_tenant_id_uq"
TASK_STAGE_LIVE_NAME_UQ = "task_stage_live_name_uq"
TASK_STAGE_ONE_FINAL_UQ = "task_stage_one_final_uq"
TASK_STAGE_FINAL_STAYS_CK = "task_stage_final_not_archived"
TASK_STAGE_SAME_TENANT_FK = "task_stage_same_tenant_fk"
TASK_BOARD_IX = "task_board_ix"
TASK_TENANT_CLOSED_IX = "task_tenant_closed_ix"

#: Рубеж «закрыта ⇔ финальный этап; этап живой» и имена его двух отказов.
FITS_FUNCTION = "app.task_stage_fits()"
FITS_TRIGGER = "task_stage_fits"
STAGE_LIVE = "task_stage_live"
CLOSED_IFF_FINAL = "task_closed_iff_final"

#: Табличные гранты этапов. ``delete`` не выдан — довод ``0035``: убирание этапа есть
#: архивация, и команды физического удаления просто некому исполнить.
TABLE_GRANTS = "select, insert"

#: Колонки этапа, доступные правке. ``is_final`` в списке НЕТ: финальность неизменяема (у
#: контура ровно один финальный, и он последний — решение B2), ``tenant_id`` — тем более.
UPDATABLE_COLUMNS = "name, position, archived_at, updated_at"

#: Колоночный ``update`` на задаче вместо табличного ``0022``. Писатели названы поимённо:
#: ``client_id`` — ``client.merge`` (``0039``), ``closed_at``/``stage_id``/``rank`` —
#: ``task.close`` и команды доски; generic-откат пишет только эти же колонки.
TASK_UPDATABLE_COLUMNS = "client_id, closed_at, stage_id, rank"

#: Права, вторая половина. Перенос задачи — трём ролям людей и агенту (агенту — только между
#: рабочими этапами, рубеж держит команда плана ``12.2-07``). Права ОТДЕЛЬНЫЕ от
#: ``task:close``: перенос на финальный этап и с него требует ещё и его (решение C1).
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")
AGENT_ROLE_CODE = "agent"
MOVE_CAPABILITY = "task:move"

#: Настройка этапов — только администратору (решение B1); агенту — никогда, довод ``0035``:
#: агент, умеющий завести этап, умеет обойти любую проверку состава доски.
STAGE_ROLE_CODE = "admin"
STAGE_CAPABILITIES: tuple[str, ...] = (
    "task_stage:create",
    "task_stage:rename",
    "task_stage:reorder",
    "task_stage:archive",
)


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Дословная копия ``0022``/``0035``: предиката по тенанту нет (миграция исполняется
    владельцем, предмет — весь кластер), ``on conflict do nothing`` делает операцию
    повторяемой и законными оба порядка первого развёртывания.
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
    # --------------------------------------------------------- 1. таблица этапов
    #
    # Ни одной колонки `jsonb` — довод `0035`: гейт читает имена колонок, а не содержимое мешка.
    op.execute(
        f"""
        create table app.task_stage (
          id          uuid        not null primary key,
          tenant_id   uuid        not null references app.tenant(id),
          name        text        not null
            check (length(btrim(name)) > 0 and length(btrim(name)) <= {NAME_MAX}),
          position    int         not null,
          is_final    boolean     not null default false,
          archived_at timestamptz,
          created_at  timestamptz not null default now(),
          updated_at  timestamptz not null default now(),
          constraint {TASK_STAGE_TENANT_POSITION_UQ}
            unique (tenant_id, position) deferrable initially immediate,
          constraint {TASK_STAGE_FINAL_STAYS_CK}
            check (not (is_final and archived_at is not null))
        )
        """
    )
    op.execute(
        "comment on table app.task_stage is"
        " 'Этап задач контура (фаза 12.2, TASK-05): контур настраивает их сам, как воронку"
        " сделок. Ровно один финальный этап, всегда последний: задача на нём закрыта"
        " (closed_at), на рабочем — открыта; рубеж — триггер task_stage_fits на app.task."
        " Убирание этапа — архивация: delete прикладной роли не выдан. Живым контурам этапы"
        " засеяла ревизия 0055 (явное исключение из правила 0035, довод — в её докстроке),"
        " новым кладёт команда.'"
    )
    op.execute(
        "comment on column app.task_stage.position is"
        " 'Порядок этапов ЗАДАН, а не выведен: имя переименовываемо. Тотальность держит"
        " уникальность (tenant_id, position), DEFERRABLE INITIALLY IMMEDIATE — обмен двух"
        " соседних позиций одним UPDATE проходит через совпадение. Убранный этап свой слот"
        " не отпускает.'"
    )
    op.execute(
        "comment on column app.task_stage.is_final is"
        " 'Финальный этап: задача на нём закрыта. У контура ровно один (частичный уникальный"
        " индекс), в архив невыразим (check), правке не выдан — только переименованию.'"
    )
    # Цель композитного внешнего ключа задачи «тот же тенант».
    op.execute(f"create unique index {TASK_STAGE_TENANT_ID_UQ} on app.task_stage (tenant_id, id)")
    # Частичный: убранный этап имя ОТПУСКАЕТ. `lower(name)` — «Готово» и «готово» неразличимы
    # на слух диктора и в меню «Перенести на этап».
    op.execute(
        f"create unique index {TASK_STAGE_LIVE_NAME_UQ}"
        f" on app.task_stage (tenant_id, lower(name)) where archived_at is null"
    )
    # «Ровно один финальный» — по построению: второй финальный — unique_violation.
    op.execute(
        f"create unique index {TASK_STAGE_ONE_FINAL_UQ}"
        " on app.task_stage (tenant_id) where is_final"
    )

    # ------------------------------------------------- 2. засев живых контуров
    #
    # Довод (а) докстроки: исключение из правила `0035`. Надгробия пропускаются (Pitfall 7).
    stage_values = ", ".join(
        f"('{name}', {position}, {'true' if position == len(DEFAULT_STAGE_NAMES) else 'false'})"
        for position, name in enumerate(DEFAULT_STAGE_NAMES, start=1)
    )
    op.execute(
        "insert into app.task_stage (id, tenant_id, name, position, is_final)"
        " select gen_random_uuid(), t.id, s.name, s.position, s.is_final"
        "   from app.tenant as t"
        f"  cross join (values {stage_values}) as s (name, position, is_final)"
        "  where t.deleted_at is null"
    )

    # ------------------------------------------------ 3. колонки задачи, пустыми
    op.execute("alter table app.task add column stage_id uuid, add column rank numeric")
    op.execute(
        "comment on column app.task.stage_id is"
        " 'Этап задачи на доске контура. Закрыта (closed_at не пуст) ⇔ этап финальный;"
        " рубеж — триггер task_stage_fits (ревизия 0055).'"
    )
    op.execute(
        "comment on column app.task.rank is"
        " 'Ручной порядок карточки внутри этапа, общий для контура. numeric: «в начало» —"
        " min − 1, «после якоря» — точная середина умножением на 0.5 (app/tasks/rank.py);"
        " перенумерации нет. Уникальности нет намеренно: откат возвращает прежний ранг,"
        " и порядок чтения — (rank, id). Наружу не выходит.'"
    )

    # ------------------------------- 4. перенос задач на этапы — без образов аудита
    #
    # Довод (б) докстроки. `enable` стоит в той же транзакции миграции: отказ любого оператора
    # между ними откатывает и `disable`.
    op.execute("alter table app.task disable trigger zz_audit")
    op.execute(
        """
        with ordered as (
          select t.id, t.tenant_id,
                 row_number() over (
                   partition by t.tenant_id order by t.due_at, t.created_at, t.id
                 ) as place
            from app.task as t
           where t.closed_at is null
        )
        update app.task as t
           set stage_id = s.id, rank = o.place
          from ordered as o
          join app.task_stage as s
            on s.tenant_id = o.tenant_id and s.position = 1 and not s.is_final
         where t.id = o.id
        """
    )
    op.execute(
        """
        with ordered as (
          select t.id, t.tenant_id,
                 row_number() over (
                   partition by t.tenant_id order by t.closed_at desc, t.id
                 ) as place
            from app.task as t
           where t.closed_at is not null
        )
        update app.task as t
           set stage_id = s.id, rank = o.place
          from ordered as o
          join app.task_stage as s on s.tenant_id = o.tenant_id and s.is_final
         where t.id = o.id
        """
    )
    op.execute("alter table app.task enable trigger zz_audit")

    # ----------------------------------------- 5. not null и ключ «тот же тенант»
    #
    # Задача без этапа здесь — задача контура без засева (надгробие с задачами): `set not null`
    # откажет громко, и это правильный исход — уборка контура такую задачу оставить не могла.
    op.execute("alter table app.task alter column stage_id set not null")
    op.execute("alter table app.task alter column rank set not null")
    op.execute(
        f"alter table app.task add constraint {TASK_STAGE_SAME_TENANT_FK}"
        " foreign key (tenant_id, stage_id) references app.task_stage (tenant_id, id)"
    )

    # ------------------------------------------------------------- 6. индексы
    #
    # Окно колонки доски — упорядоченный Index Scan под Limit; `id` — тай-брейк ранга.
    op.execute(f"create index {TASK_BOARD_IX} on app.task (tenant_id, stage_id, rank, id)")
    # Счёт и окно финальной колонки «закрытые за 14 дней» (Pitfall 12).
    op.execute(
        f"create index {TASK_TENANT_CLOSED_IX} on app.task (tenant_id, closed_at)"
        " where closed_at is not null"
    )

    # ------------------------------------------- 7. RLS, гранты и аудит этапов
    #
    # Порядок внутри таблицы фиксирован (форма `0035`): enable → force → политика → гранты →
    # триггер. Триггер аудита — ПОСЛЕ засева (довод (б)).
    op.execute("alter table app.task_stage enable row level security")
    op.execute("alter table app.task_stage force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.task_stage
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {TABLE_GRANTS} on app.task_stage to {APP_ROLE}")
    # `update` хотя бы одной колонки даёт и право `for no key update` — им писатели ранга
    # одного этапа выстраиваются в очередь (RESEARCH Pattern 3, довод `0047`).
    op.execute(f"grant update ({UPDATABLE_COLUMNS}) on app.task_stage to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.task_stage
          for each row execute function audit.log_change('id')
        """
    )

    # ------------------------- 8. update на задаче — колонками вместо табличного
    #
    # Табличный revoke ПЕРВЫМ: он снимает и колоночные права того же рода (форма `0047`).
    op.execute(f"revoke update on app.task from {APP_ROLE}")
    op.execute(f"grant update ({TASK_UPDATABLE_COLUMNS}) on app.task to {APP_ROLE}")

    # ------------------------------------ 9. рубеж «закрыта ⇔ финальный этап»
    #
    # Довод (в) докстроки. Отсутствующий этап (FK его не допустит) читается как не-финальный.
    op.execute(
        f"""
        create function {FITS_FUNCTION}
        returns trigger
        language plpgsql
        set search_path = pg_catalog, app, pg_temp
        as $$
        declare
          v_final    boolean;
          v_archived timestamptz;
        begin
          select s.is_final, s.archived_at into v_final, v_archived
            from app.task_stage as s
           where s.tenant_id = new.tenant_id and s.id = new.stage_id;
          if v_archived is not null then
            raise exception using
              errcode = 'check_violation',
              constraint = '{STAGE_LIVE}',
              message = format('этап %s задачи %s убран', new.stage_id, new.id);
          end if;
          if (new.closed_at is not null) is distinct from coalesce(v_final, false) then
            raise exception using
              errcode = 'check_violation',
              constraint = '{CLOSED_IFF_FINAL}',
              message = format('задача %s: закрыта ⇔ финальный этап нарушено', new.id);
          end if;
          return null;
        end
        $$
        """
    )
    op.execute(
        f"""
        comment on function {FITS_FUNCTION} is
          'Рубеж доски задач (ревизия 0055, фаза 12.2): задача закрыта ⇔ её этап финальный; '
          'этап задачи живой. Отказ check_violation с констрейнтом task_stage_live или '
          'task_closed_iff_final. Неотложенный AFTER-триггер: generic-откат пишет мимо команд, '
          'и отказ обязан всплыть внутри оператора, а не на COMMIT. Правами вызывающего.'
        """
    )
    op.execute(f"revoke all on function {FITS_FUNCTION} from public")
    op.execute(f"grant execute on function {FITS_FUNCTION} to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {FITS_TRIGGER}
          after insert or update of stage_id, closed_at on app.task
          for each row execute function {FITS_FUNCTION}
        """
    )

    # ------------------------------------------------------- 10. права, ДАННЫЕ
    #
    # ВТОРАЯ половина выдачи прав; первая — `app/defaults.py` (`DEFAULT_ROLES`). Правка одной
    # половины без другой оставляет дыру ровно с одной стороны.
    for code in HUMAN_ROLE_CODES:
        _grant(code, MOVE_CAPABILITY)
    _grant(AGENT_ROLE_CODE, MOVE_CAPABILITY)
    for capability in STAGE_CAPABILITIES:
        _grant(STAGE_ROLE_CODE, capability)


def downgrade() -> None:
    """Снять всё, что создал ``upgrade()``, в обратном порядке — права первыми.

    Контур, откатанный до ``0054``, — контур, в котором этапов задач не существует вовсе, и
    право двигать задачи по этапам в нём декоративно. Табличный ``update`` на ``app.task``
    возвращается ровно в форме ``0022``: колоночные ``revoke`` ПЕРВЫМИ, затем табличный
    ``grant`` (форма ``0047``). Строки журнала и ленты команд фазы остаются (D-15); откат их
    действий после даунгрейда отвечает ``JOURNAL_OUT_OF_SYNC``.
    """
    for capability in STAGE_CAPABILITIES:
        _revoke(STAGE_ROLE_CODE, capability)
    _revoke(AGENT_ROLE_CODE, MOVE_CAPABILITY)
    for code in HUMAN_ROLE_CODES:
        _revoke(code, MOVE_CAPABILITY)

    op.execute(f"drop trigger {FITS_TRIGGER} on app.task")
    op.execute(f"drop function {FITS_FUNCTION}")

    op.execute(f"drop index app.{TASK_TENANT_CLOSED_IX}")
    op.execute(f"drop index app.{TASK_BOARD_IX}")
    op.execute(f"alter table app.task drop constraint {TASK_STAGE_SAME_TENANT_FK}")
    op.execute("alter table app.task drop column rank, drop column stage_id")

    # Колонки `stage_id`/`rank` унесли свои гранты сами; снимаются оставшиеся две.
    op.execute(f"revoke update (client_id, closed_at) on app.task from {APP_ROLE}")
    op.execute(f"grant update on app.task to {APP_ROLE}")

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.task_stage")
    op.execute(f"revoke update ({UPDATABLE_COLUMNS}) on app.task_stage from {APP_ROLE}")
    op.execute(f"revoke {TABLE_GRANTS} on app.task_stage from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.task_stage")
    op.execute("alter table app.task_stage no force row level security")
    op.execute("alter table app.task_stage disable row level security")
    op.execute(f"drop index app.{TASK_STAGE_ONE_FINAL_UQ}")
    op.execute(f"drop index app.{TASK_STAGE_LIVE_NAME_UQ}")
    op.execute(f"drop index app.{TASK_STAGE_TENANT_ID_UQ}")
    op.execute("drop table app.task_stage")
