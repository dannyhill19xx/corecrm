"""contour_commands: три права на заведение контура; образ реестра несёт свой контур

Revision ID: 0043_contour_commands
Revises: 0042_tenant_provisioning
Create Date: 2026-11-04

## Предмет — вторая половина трёх прав

План ``11-06`` распутывает «курицу и яйцо» онбординга (``11-CONTEXT § Следствие
3``): первого администратора нового контура заводить было нечем — команды
``user.create`` в дереве нет, шина fail-closed, а ``init_pipeline`` НАЧИНАЕТ с
требования администратора. Распутывают три плана, и порядок не произволен:
``11-04`` положил дверь провижининга ролей, ``11-06`` — права на три команды и
первую из них (``tenant.create``), ``11-07`` — ``user.create`` и
``pipeline.create``, ``11-08`` — проход, который зовёт все три.

**Права — ДАННЫЕ, значит нужна миграция данных, а не только правка кода**
(Pitfall 8 фазы 6). Первая половина — ``DEFAULT_ROLES`` в ``app/defaults.py``:
оттуда права берут онбординг, сид и актор прохода, то есть НОВЫЕ контуры.
Вторая — здесь: контуры, заведённые до этой ревизии, роли уже получили, и
декларация до них не доедет никогда. Правка одной половины без другой оставляет
дыру ровно с одной стороны и НЕ краснеет на интеграционных узлах, строящих
актора руками; цена измерена планами ``06-11``…``06-14``.

## Почему права ТРИ и все три — админские

Завести контур, завести человека и завести воронку — разные действия с разной
обратимостью (``tenant.create`` необратима, у двух других обратимость решает
план ``11-07``), и одно право на все три сделало бы их неотличимыми в журнале.
Ни руководитель, ни менеджер, ни агент их не получают; доводы — абзацем на
каждое право у самой декларации (``_ADMIN``).

## Только админу, во ВСЕХ контурах, где роль есть

Форма ``_grant``/``_revoke`` — ревизии ``0019``–``0039`` дословно: предиката по
тенанту нет (миграция исполняется владельцем, предмет — весь кластер),
``on conflict do nothing`` делает операцию повторяемой и делает законными оба
порядка первого развёртывания — миграции до сида и сид до миграций.

Имена прав повторены ЛИТЕРАЛОМ: миграции не импортируют приложение, ревизия
обязана применяться к базе, чей код давно уехал вперёд.

## Второй предмет — образ строки реестра несёт свой контур (``D-11-09``)

Ревизия ``0042`` навесила ``zz_audit`` на ``app.tenant`` и замерила свойство
generic-триггера: тенант образа ``audit.log_change`` берёт из колонки
``tenant_id`` строки, а у реестра такой колонки нет — его ``id`` и есть тенант.
Образ строки контура ложился с ``tenant_id = NULL``, и политика журнала
прикладной роли (``tenant_id = app.tenant_id``) не показывала его НИКОМУ. План
``11-04`` закрепил это узлом и адресовал выбор этому плану. Исходов было два:
научить триггер реестру или читать образ владельцем и сказать это вслух.

**Выбран первый, и вот довод.** Действие ``tenant.create`` кладёт образы в ТРИ
таблицы: реестр, роли, права. Образы ролей и прав несут ``tenant_id`` контура и
видны его прикладной роли; образ реестра — нет. Второй исход оставлял бы след
ОДНОГО действия видимым наполовину — худший вид следа: читатель журнала контура
заключил бы, что действие строки реестра не трогало. Каждый потребитель образов
«по контуру» — откат и обнаружение конфликта (``action_revert``), бэкап контура с
журналами (план ``11-19``), будущее переименование контура — спрашивает
``tenant_id`` и строку реестра не нашёл бы, а «читать владельцем» в продукте
означало бы ровно то, чего модель запрещает: приложению владелец не положен.

**Ни одно право прикладной роли не расширено.** Ни гранта, ни политики эта
ревизия не трогает; меняется только то, КАКИМ тенантом помечен образ, и
помечается он тенантом из ПРАВЛЕНОЙ строки (``id``), а не из GUC сессии — тот же
принцип, что у ``app.rebuild_user_subtree``: подставить чужой нечем. Содержимое
образа — колонки ``app.tenant`` (слаг, имя, пояс, время), которые контур и так
читает ``select``-ом под той же политикой: новых сведений контур не получает.

**Особый случай одной таблицы в generic-функции — цена, и она названа.**
Альтернатива — отдельная триггерная функция для реестра — была бы ещё одной
``SECURITY DEFINER``-функцией, вторым домом формы образа и записью в
``SECURITY_DEFINER_FUNCTIONS``; одна ветка ``coalesce`` дешевле и видна в одном
месте. Тело заменено ``create or replace`` целиком (форма ревизии ``0016``);
``downgrade`` возвращает тело ``0004`` БУКВАЛЬНО, и это проверяет узел отката по
``pg_get_functiondef``. ``create or replace`` сохраняет владельца и гранты
функции (``revoke`` у ``PUBLIC``, ``execute`` прикладной роли — ревизия ``0004``).

**Образы, записанные до этой ревизии, НЕ перемечаются.** Журнал бессрочен и
описывает то, что было (D-15); переписать ``tenant_id`` в старых строках значило
бы править след задним числом — ровно то, против чего журнал существует. В
продукте таких образов нет (сид гасит триггер реестра, замер ``11-04``); есть
следы тестовых фикстур на кластере разработки, и они остаются как были.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0043_contour_commands"
down_revision: str | None = "0042_tenant_provisioning"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Код роли, получающей права. Одна: остальные три — довод у декларации.
ADMIN_ROLE_CODE = "admin"

#: Три права заведения контура. Порядок — порядок прохода ``11-08``: контур,
#: человек, воронка.
CONTOUR_CAPABILITIES: tuple[str, ...] = (
    "tenant:create",
    "user:create",
    "pipeline:create",
)


#: Тело ``audit.log_change`` ревизии ``0004`` — БУКВАЛЬНО, для ``downgrade``.
#: Узел отката сравнивает ``pg_get_functiondef`` с эталоном, поднятым до ``0042``:
#: откат, вернувший права, но оставивший переписанное тело, был бы откатом
#: наполовину.
LOG_CHANGE_0004 = """
        create or replace function audit.log_change() returns trigger
        language plpgsql
        security definer
        set search_path = pg_catalog, audit, public, pg_temp
        as $fn$
        declare
          -- Колонки, которые меняются сами по себе и потому не являются
          -- изменением по существу. См. докстроку ревизии.
          v_bookkeeping constant text[] := array['updated_at', 'last_login_at'];
          -- Колонки, значения которых не попадают в бессрочный журнал.
          v_secret      constant text[] := array['password_hash', 'token_hash'];
          v_mask        constant jsonb  := to_jsonb('«скрыто»'::text);
          v_key_cols text[];
          v_old      jsonb;
          v_new      jsonb;
          v_row      jsonb;
          v_touched  text[];
          v_changed  text[];
          v_before   jsonb;
          v_after    jsonb;
          v_pk       jsonb;
        begin
          -- TG_ARGV нумеруется с НУЛЯ. Нормализация через unnest снимает вопрос
          -- о базе индексации: дальше массив гарантированно 1-based.
          v_key_cols := array(select k from unnest(tg_argv) as t(k));

          v_old := case when tg_op in ('UPDATE', 'DELETE') then to_jsonb(old) end;
          v_new := case when tg_op in ('INSERT', 'UPDATE') then to_jsonb(new) end;
          v_row := coalesce(v_new, v_old);

          select jsonb_object_agg(k, v_row -> k) into v_pk from unnest(v_key_cols) as k;

          if tg_op = 'UPDATE' then
            select coalesce(array_agg(e.key order by e.key), '{}')
              into v_touched
              from jsonb_each(v_new) as e(key, val)
             where e.val is distinct from (v_old -> e.key);

            select coalesce(array_agg(col order by col), '{}')
              into v_changed
              from unnest(v_touched) as col
             where not (col = any (v_bookkeeping));

            -- «Пустой» UPDATE (и UPDATE, тронувший только бухгалтерию) журнал
            -- не засоряет.
            if coalesce(array_length(v_changed, 1), 0) = 0 then
              return null;
            end if;

            -- Только изменённые ключи: 200–300 байт на правку против 2 КБ при
            -- целых строках, а конфликт D-13 превращается в пересечение
            -- массивов вместо диффа при чтении.
            select jsonb_object_agg(
                     col, case when col = any (v_secret) then v_mask else v_old -> col end)
              into v_before from unnest(v_touched) as col;
            select jsonb_object_agg(
                     col, case when col = any (v_secret) then v_mask else v_new -> col end)
              into v_after from unnest(v_touched) as col;
          else
            -- INSERT и DELETE — целиком, иначе строку не восстановить.
            select jsonb_object_agg(
                     e.key, case when e.key = any (v_secret) then v_mask else e.val end)
              into v_before
              from jsonb_each(coalesce(v_old, '{}'::jsonb)) as e(key, val);
            select jsonb_object_agg(
                     e.key, case when e.key = any (v_secret) then v_mask else e.val end)
              into v_after
              from jsonb_each(coalesce(v_new, '{}'::jsonb)) as e(key, val);
            v_changed := '{}';
          end if;

          insert into audit.change_log(
              tenant_id, action_id, table_name, row_id, pk, op, before, after, changed_cols)
          values (
              nullif(v_row ->> 'tenant_id', '')::uuid,
              nullif(current_setting('app.action_id', true), '')::bigint,
              tg_table_schema || '.' || tg_table_name,
              case when array_length(v_key_cols, 1) = 1
                   then nullif(v_row ->> v_key_cols[1], '')::uuid end,
              v_pk, left(tg_op, 1), v_before, v_after, coalesce(v_changed, '{}'));
          return null;
        end $fn$
        """

#: То же тело с одной правкой — тенант образа строки реестра (``D-11-09``).
LOG_CHANGE_0043 = """
        create or replace function audit.log_change() returns trigger
        language plpgsql
        security definer
        set search_path = pg_catalog, audit, public, pg_temp
        as $fn$
        declare
          -- Колонки, которые меняются сами по себе и потому не являются
          -- изменением по существу. См. докстроку ревизии.
          v_bookkeeping constant text[] := array['updated_at', 'last_login_at'];
          -- Колонки, значения которых не попадают в бессрочный журнал.
          v_secret      constant text[] := array['password_hash', 'token_hash'];
          v_mask        constant jsonb  := to_jsonb('«скрыто»'::text);
          v_key_cols text[];
          v_old      jsonb;
          v_new      jsonb;
          v_row      jsonb;
          v_touched  text[];
          v_changed  text[];
          v_before   jsonb;
          v_after    jsonb;
          v_pk       jsonb;
        begin
          -- TG_ARGV нумеруется с НУЛЯ. Нормализация через unnest снимает вопрос
          -- о базе индексации: дальше массив гарантированно 1-based.
          v_key_cols := array(select k from unnest(tg_argv) as t(k));

          v_old := case when tg_op in ('UPDATE', 'DELETE') then to_jsonb(old) end;
          v_new := case when tg_op in ('INSERT', 'UPDATE') then to_jsonb(new) end;
          v_row := coalesce(v_new, v_old);

          select jsonb_object_agg(k, v_row -> k) into v_pk from unnest(v_key_cols) as k;

          if tg_op = 'UPDATE' then
            select coalesce(array_agg(e.key order by e.key), '{}')
              into v_touched
              from jsonb_each(v_new) as e(key, val)
             where e.val is distinct from (v_old -> e.key);

            select coalesce(array_agg(col order by col), '{}')
              into v_changed
              from unnest(v_touched) as col
             where not (col = any (v_bookkeeping));

            -- «Пустой» UPDATE (и UPDATE, тронувший только бухгалтерию) журнал
            -- не засоряет.
            if coalesce(array_length(v_changed, 1), 0) = 0 then
              return null;
            end if;

            -- Только изменённые ключи: 200–300 байт на правку против 2 КБ при
            -- целых строках, а конфликт D-13 превращается в пересечение
            -- массивов вместо диффа при чтении.
            select jsonb_object_agg(
                     col, case when col = any (v_secret) then v_mask else v_old -> col end)
              into v_before from unnest(v_touched) as col;
            select jsonb_object_agg(
                     col, case when col = any (v_secret) then v_mask else v_new -> col end)
              into v_after from unnest(v_touched) as col;
          else
            -- INSERT и DELETE — целиком, иначе строку не восстановить.
            select jsonb_object_agg(
                     e.key, case when e.key = any (v_secret) then v_mask else e.val end)
              into v_before
              from jsonb_each(coalesce(v_old, '{}'::jsonb)) as e(key, val);
            select jsonb_object_agg(
                     e.key, case when e.key = any (v_secret) then v_mask else e.val end)
              into v_after
              from jsonb_each(coalesce(v_new, '{}'::jsonb)) as e(key, val);
            v_changed := '{}';
          end if;

          insert into audit.change_log(
              tenant_id, action_id, table_name, row_id, pk, op, before, after, changed_cols)
          values (
              -- Реестр контуров колонки tenant_id не несёт: его id и есть
              -- тенант. Ревизия 0043 (D-11-09): тенант образа берётся из
              -- ПРАВЛЕНОЙ строки, а не из GUC сессии.
              coalesce(
                nullif(v_row ->> 'tenant_id', ''),
                case when tg_table_schema = 'app' and tg_table_name = 'tenant'
                     then nullif(v_row ->> 'id', '') end
              )::uuid,
              nullif(current_setting('app.action_id', true), '')::bigint,
              tg_table_schema || '.' || tg_table_name,
              case when array_length(v_key_cols, 1) = 1
                   then nullif(v_row ->> v_key_cols[1], '')::uuid end,
              v_pk, left(tg_op, 1), v_before, v_after, coalesce(v_changed, '{}'));
          return null;
        end $fn$
        """


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть."""
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах — ЧЕРЕЗ соединение с ролью.

    Удаление «всех строк с таким правом» унесло бы право у чужой роли заодно,
    если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # Вторая половина выдачи — существующим контурам. Первая — `_ADMIN` в
    # `app/defaults.py`, и она уезжает ТЕМ ЖЕ коммитом.
    for capability in CONTOUR_CAPABILITIES:
        _grant(ADMIN_ROLE_CODE, capability)

    # Образ строки реестра — с тенантом контура (D-11-09, см. докстроку).
    op.execute(LOG_CHANGE_0043)


def downgrade() -> None:
    """Снять три права. Пишется руками: автогенерации нет.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет право, объявляет откат
    существующим и им не является. Строки ``app.action_log`` о состоявшихся
    заведениях откат НЕ трогает и не может: журнал бессрочен (D-15).
    """
    op.execute(LOG_CHANGE_0004)
    for capability in CONTOUR_CAPABILITIES:
        _revoke(ADMIN_ROLE_CODE, capability)
