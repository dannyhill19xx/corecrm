"""tenant_provisioning: операции над контуром — в аудит; дверь провижининга ролей

Revision ID: 0042_tenant_provisioning
Revises: 0041_channel_poll_success
Create Date: 2026-11-04

## Предмет — два, и оба про заведение контура

1. Операции над КОНТУРОМ — заведение, переименование, снятие тенанта — это
   действия администратора над продуктом, а не служебная бухгалтерия. С этой
   ревизии у них есть образы «было → стало» в ``audit.change_log`` и, когда
   строка меняется внутри действия, владелец действия (``action_id``).
2. Роли нового контура заводит объявленная ``SECURITY DEFINER``-дверь
   ``app.provision_default_roles`` — ровно один раз на контур и только на
   СВОЁМ тенанте сессии, — не расширив ни одного права прикладной роли.

## Освобождение снято тем планом, который оно назвало

До ревизии ``app.tenant`` стояла в ``NOT_AUDITED``
(``tests/boundary/test_db_guards.py``) с доводом «реестр тенантов, меняется
онбордингом контура, а не работой пользователя. Аудит операций над контуром —
отдельное требование OPS-06 фазы 11». Запись сама назвала эту фазу владельцем
срока; решение 7 владельца (``11-CONTEXT.md``) — освобождение снимается, триггер
ставится. Правка словаря и эта ревизия лежат в ОДНОМ коммите: гейт равенства
множеств красен в промежутке в любом порядке.

## Тем же способом, что у доменных таблиц

``zz_audit`` навешивается формой ревизии ``0004``: ``after insert or update or
delete``, по строке, функцией ``audit.log_change`` с колонкой ключа ``'id'``.

**Два свойства generic-триггера, которые на реестре видны и названы здесь, а не
обнаружатся потом** (оба закреплены узлами
``tests/integration/test_tenant_provisioning.py``):

* Номер действия триггер читает из GUC ``app.action_id``. Строка, вставленная
  МИМО действия, ложится образом с пустым ``action_id`` — «событие, которого
  никто не совершал» (класс ``D-10-37``). Закрытие для реестра приезжает планом
  ``11-06``: строка тенанта рождается командой ``tenant.create``.
* Тенанта образа триггер берёт из колонки ``tenant_id`` строки. У реестра её
  нет — его идентификатор и есть тенант, — поэтому образ ложится с
  ``tenant_id = NULL`` и политикой журнала прикладной роли не показывается
  никому. Решение адресовано ``11-06`` (``D-11-09``).

## Уборка контура гасит новый триггер без правки списка

Загрузчик сида гасит триггеры аудита на время загрузки и уборки, находя их в
``pg_trigger`` по ``seed.loader.AUDIT_TRIGGER_TABLES``. ``app.tenant`` в этом
множестве уже стоит (``_WRITE_ORDER``), поэтому без погашения каждая уборка
писала бы в журнал образ удаления строки тенанта с пустым ``action_id`` — а с
ним не пишет ничего. Это ЗАМЕР плана ``11-04`` (задача 3), а не вывод из
чтения списков.

## Дверь провижининга: шов, без которого заведение заказчика неисполнимо

Прикладной роли ``insert`` на ``app.role`` и ``app.role_capability`` НЕ выдан
вовсе (гранты ``0002`` — только ``select``), и это правильно: выдать себе право
не должно быть технически возможно. Но контур без ролей нерабочий, а
единственный, кто сегодня их кладёт, — загрузчик сида ролью-владельцем с
погашенными триггерами, то есть ровно тем путём, который решение 1 владельца
(«продуктовой цепочкой, в аудит») запрещает. Дверь закрывает шов, не открывая
рубежа, и оба её ограничения проверяемы:

* **Только свой тенант.** Отказ ``TP001``, если ``p_tenant_id`` не равен
  ``app.tenant_id`` сессии — или если тенант-контекст не выставлен вовсе:
  дверь без контекста отказывает, а не сравнивает с пустой строкой.
* **Ровно один раз на контур.** Отказ ``TP002``, если у тенанта есть хоть одна
  строка ``app.role``. Строка реестра блокируется ``for update`` до проверки,
  поэтому два одновременных вызова на одном контуре сериализуются, и второй
  видит роли первого — иначе оба увидели бы «ролей нет», и непересекающиеся
  составы легли бы оба.

**Следствие названо вслух.** Держатель прикладной роли может завести НОВЫЙ
контур (политика ``app.tenant`` — ``for all`` с ``with check`` по GUC, грант
``insert`` с ревизии ``0001``) и выдать права в нём. Но это контур, который он и
создал: в нём нет ни одной чужой строки и ни одного чужого актора. Чужой контур
дверью не достаётся ни при каком аргументе.

**Состав прав дверь НЕ решает.** Он приезжает аргументом ``p_spec`` —
jsonb-массивом ``{code, display_name, capabilities}``, собранным вызывающим из
``DEFAULT_ROLES`` (``app/defaults.py``), единственного источника правды о правах
по умолчанию. Ни одного литерала кода роли и ни одного литерала capability в
теле нет: второй дом состава в SQL разошёлся бы с питоновским молча. Форму
каждой строки держат ограничения таблиц (``role_code_allowed``,
``CHECK`` формы capability, уникальность ``(tenant_id, code)``), а не дверь.

**Отказы — ``raise`` с собственным SQLSTATE, а не ``return 0``.** Дверь
возвращает число заведённых ролей и никогда ``null``: вызывающий обязан
отличать «завели», «заводить было нечего» (``0``) и «дверь отказала» — у этих
исходов разная цена на прерванном онбординге. Класс ``TP`` лежит в диапазоне
SQLSTATE, отданном стандартом реализациям, и PostgreSQL его не занимает.

Аудит ролей дверь не обходит: ``zz_audit`` на ``app.role`` и
``app.role_capability`` стоит с ревизии ``0004``, и вызов внутри действия
кладёт образы с его ``action_id`` — функция ставит в клаузе ``SET`` только
``search_path``, поэтому ``app.action_id`` транзакции до неё доходит.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0042_tenant_provisioning"
down_revision: str | None = "0041_channel_poll_success"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Имя триггера аудита — то же, что у доменных таблиц (ревизия ``0004``).
#: Префикс ``zz`` — чтобы он срабатывал последним в алфавитном порядке имён.
AUDIT_TRIGGER = "zz_audit"

#: Реестр тенантов. Ключ — однокол`оночный ``id``, поэтому ``row_id`` образа
#: заполняется идентификатором тенанта.
REGISTRY = "app.tenant"

APP_ROLE = "corecrm_app"

#: Дверь провижининга полной сигнатурой: ``revoke``/``grant``/``drop`` адресуют
#: функцию по сигнатуре, и перегрузка, заведённая поздней ревизией, не должна
#: попасть под чужой отзыв.
DOOR = "app.provision_default_roles(uuid, jsonb)"

#: SQLSTATE отказов двери. Дублируются в узлах
#: ``tests/integration/test_tenant_provisioning.py`` намеренно: код — часть
#: контракта с вызывающим (команда ``tenant.create``, план ``11-06``).
FOREIGN_CONTOUR = "TP001"
ALREADY_PROVISIONED = "TP002"


def upgrade() -> None:
    # ------------------------------------------------------------ аудит реестра
    # Та же форма, что `_audit_trigger` ревизии 0004: аргумент — колонка ключа.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on {REGISTRY}
          for each row execute function audit.log_change('id')
        """
    )

    # ----------------------------------------------------- дверь провижининга
    #
    # `nullif(..., '')`: после сброса GUC отдаёт пустую строку, а не NULL
    # (замер `test_guc_after_commit_is_empty_string_so_nullif_is_mandatory`), и
    # без nullif дверь без контекста упала бы ошибкой приведения, а не отказом.
    #
    # Ни одного литерала кода роли и ни одного литерала capability ниже нет и
    # быть не должно — узел `test_the_door_decides_nothing_about_what_is_granted`
    # читает тело из `pg_get_functiondef` и краснеет на первом же.
    op.execute(
        f"""
        create function app.provision_default_roles(p_tenant_id uuid, p_spec jsonb)
        returns integer
        language plpgsql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $fn$
        declare
          v_session uuid := nullif(current_setting('app.tenant_id', true), '')::uuid;
          v_entry   jsonb;
          v_role_id uuid;
          v_laid    integer := 0;
        begin
          if v_session is null then
            raise exception
              'дверь провижининга открывается только на своём контуре: контекст не выставлен'
              using errcode = '{FOREIGN_CONTOUR}';
          end if;
          if p_tenant_id is distinct from v_session then
            raise exception
              'дверь провижининга открывается только на своём контуре: % не тенант сессии',
              p_tenant_id
              using errcode = '{FOREIGN_CONTOUR}';
          end if;
          if p_spec is null or jsonb_typeof(p_spec) <> 'array' then
            raise exception 'состав ролей двери провижининга — jsonb-массив, получено %',
              coalesce(jsonb_typeof(p_spec), 'null')
              using errcode = 'invalid_parameter_value';
          end if;

          -- Сериализация одновременных вызовов на ОДНОМ контуре: второй ждёт
          -- здесь и после фиксации первого видит его роли.
          perform 1 from app.tenant where id = p_tenant_id for update;
          if not found then
            raise exception 'контура % нет в реестре: роли заводятся после строки app.tenant',
              p_tenant_id
              using errcode = 'foreign_key_violation';
          end if;

          if exists (select 1 from app.role where tenant_id = p_tenant_id) then
            raise exception
              'контур уже провижинен: дверь работает ровно один раз на контур, % уже несёт роли',
              p_tenant_id
              using errcode = '{ALREADY_PROVISIONED}';
          end if;

          for v_entry in select e.value from jsonb_array_elements(p_spec) as e loop
            if jsonb_typeof(v_entry -> 'capabilities') is distinct from 'array' then
              raise exception 'у роли % состава двери нет массива capabilities',
                v_entry ->> 'code'
                using errcode = 'invalid_parameter_value';
            end if;
            v_role_id := gen_random_uuid();
            insert into app.role (id, tenant_id, code, display_name)
            values (v_role_id, p_tenant_id, v_entry ->> 'code', v_entry ->> 'display_name');
            insert into app.role_capability (tenant_id, role_id, capability)
            select p_tenant_id, v_role_id, c.value
              from jsonb_array_elements_text(v_entry -> 'capabilities') as c;
            v_laid := v_laid + 1;
          end loop;

          return v_laid;
        end $fn$
        """
    )
    # EXECUTE для PUBLIC — умолчание PostgreSQL для любой новой функции: без
    # revoke дверь открыта каждому, кто дотянулся до соединения.
    op.execute(f"revoke all on function {DOOR} from public")
    op.execute(f"grant execute on function {DOOR} to {APP_ROLE}")


def downgrade() -> None:
    """Снять то, что создал ``upgrade()``, в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    триггеров, ни функций, ни грантов.
    """
    op.execute(f"revoke all on function {DOOR} from {APP_ROLE}")
    op.execute(f"drop function {DOOR}")
    op.execute(f"drop trigger {AUDIT_TRIGGER} on {REGISTRY}")
