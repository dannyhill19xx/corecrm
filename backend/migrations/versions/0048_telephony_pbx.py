"""telephony_pbx: АТС контура — в его строке телефонии; дверь процесса ari; право настройки

Revision ID: 0048_telephony_pbx
Revises: 0047_tenant_tombstone
Create Date: 2026-11-28

## Предмет — откуда процесс ``ari`` берёт АТС тенанта (критерий 6 § Phase 12.1, ``D-09-28``)

До этой ревизии адрес, порт, приложение, пользователь АТС и ТЕНАНТ приезжали окружением процесса
(``CORECRM_ARI_*``, план ``09-19``), и ограничение было объявлено ценой: один контур АТС на
процесс, у заказчика с двумя АТС процессов будет два. Довод против двери тогда звучал так: дверь
формы ``app.mailbox_list()`` потребовала бы новой ревизии под процесс, которого ещё нет
(``D-09-14``, колонка без писателя). Процесс давно есть, писатель приезжает этим же планом
(команда ``tenant.set_telephony``, часть «Телефония» файла ``tenant configure``), и решение
владельца фазы 12.1 «Настройки АТС» переносит конфигурацию в данные тенанта: телефония у
заказчика выражается конфигурацией тенанта, а не топологией процессов.

## Колонки — в ``app.telephony_config``, а не своя таблица

Строка телефонии — одна на тенант (``0031``), и её два содержательных поля (текст уведомления о
записи, срок хранения) — та же телефония, что адрес АТС. Своя таблица удвоила бы всё, что
делается на таблицу (политика, гранты, две записи уборки, перепись гвардов), и разнесла бы по
двум строкам одно объявление заказчика. Цена названа: ``notice_text`` и ``retention_days`` в
``0031`` — ``not null``, поэтому писатель, кладущий АТС на свежем контуре, кладёт и их. Часть
«Телефония» файла несёт оба поля обязательными — объявление заказчика целиком, а не половина.

Колонки АТС — ``null`` у тенанта без АТС: телефония может быть объявлена (уведомление и срок
хранения для записей, приехавших иначе), а АТС — нет.

* ``pbx_host``, ``pbx_port``, ``pbx_app``, ``pbx_username`` — адрес сокета событий ARI и учётка;
* ``pbx_password_file`` — ПУТЬ к файлу пароля, а не пароль: «колонки со значением секрета нет и
  не будет» (довод ``0013`` дословно — значение в строке видно каждому, кто читает таблицу, и
  уезжает в каждый бэкап);
* ``keep_copy_on_pbx`` — политика копии записи на АТС (решение владельца «после исследования»):
  ``false`` по умолчанию — копия удаляется после ПРОВЕРЕННОГО присоединения к звонку (sha256
  приложенного равен скачанному, план ``12.1-14``); ``true`` — заказчик хранит записи на АТС сам.
  ``not null default false``: у политики нет состояния «не объявлено» — умолчание и есть решение
  владельца, и заказчик, не сказавший ничего, получает его.

## Три CHECK-а — второй рубеж за командой, каждый назван

* **вся или никак** — пять колонок АТС заданы вместе или пусты вместе. Строка с адресом без
  пользователя — не «полу-настроенная АТС», а сокет, который поднимется с пустым полем и упадёт
  401 по кругу; форма ``0045`` (``num_nonnulls(...) in (0, N)``);
* **порт** — в пределах TCP, ``1..65535``;
* **путь пароля** — одно имя формы слага в каталоге ``/run/secrets/ari``. Каталог — bind-монтаж
  ``.secrets/ari`` в контейнер ``ari`` только на чтение (решение планировщика, RESEARCH Open Q5).
  Форма имени — та же, что у слага (``tenant_create._SLUG_PATTERN``: строчная латиница и цифры,
  слова через дефис): так ``..``, вложенный каталог и путь к соседнему секрету процесса
  (``/run/secrets/db_app_password``) невыразимы. Что имя — слаг ИМЕННО ЭТОГО контура, сверяет
  команда (на HTTP-поверхности путь к файлу соседа рядом со своим адресом выдал бы администратору
  контура пароль АТС соседа); база держит форму.

## Гранты — колоночный ``update`` на шесть колонок

``0031`` выдал прикладной роли ``select, insert`` строкой и ``update (notice_text, retention_days,
updated_at)`` колонками; ``0041`` — ``update (last_success_at)``. Табличный ``insert`` новые
колонки покрывает сам. ``update`` — шестью колонками новой строкой и колоночным же ``revoke`` в
откате: строчный ``revoke update`` снял бы заодно грант ``0031`` и отметку успеха ``0041``, то
есть сломал бы приём, не оставив следа (довод ``0041``).

**Это переписывает довод ``0045`` про путь к секрету — и только для телефонии.** Там
``token_file`` канала прикладной роли не выдан ни на вставку, ни на правку: «роль, умеющая
вставить строку со своим путём к секрету, умеет подменить путь». Здесь писатель пути —
команда шины от администратора контура (решение владельца: телефония применяется тем же
``tenant configure``), и подмена закрыта иначе: путь сверяется со слагом контура командой, форма —
CHECK-ом. Чужой путь роль записать может только мимо команды, то есть мимо журнала, — тот же
рубеж, что у любой колонки любой таблицы.

## Дверь ``app.telephony_list()`` — форма ``app.messenger_channel_list()`` (``0027``)

Процесс ``ari`` — КРОСС-тенантный, как ingest почты: один процесс обслуживает АТС всех контуров
и не может жить под per-tenant GUC. Дверь НАЗЫВАЕТ контуры с настроенной АТС (``pbx_host is not
null``) и отдаёт адрес, приложение, пользователя, путь к файлу пароля и политику копии; работа
идёт под RLS контура транзакцией ``_ingest_uow``. Надгробие (``0047``) отфильтровано — сокет к АТС
удалённого контура процесс не поднимет. ``order by tenant_id`` — детерминированный обход.
Параметров нет: предикат про конфигурацию, а не про часы. Только чтение. Объявлена в
``SECURITY_DEFINER_FUNCTIONS`` (``test_db_guards.py``) с доводом.

## Право ``tenant:telephony`` — администратору, обеими половинами

Отдельное от ``tenant:layer``/``tenant:theme``/``tenant:legal_class`` по доводу ``0045``: у
действия своя цена ошибки — адрес, на который процесс понесёт пароль АТС, и срок хранения записей
разговоров (152-ФЗ). Первая половина — ``_ADMIN`` в ``app/defaults.py`` (новые контуры), вторая —
здесь (заведённые). Агент не получает: у команды нет агентской поверхности. Имя — литералом:
миграции не импортируют приложение.

## Строк-данных ревизия НЕ заводит

Ни строк телефонии существующим контурам, ни АТС контуру из окружения прежнего процесса:
ревизия, вставившая доменную строку, сделала бы это мимо шины команд и мимо ``app.action_log``
(довод ``0040``). Контур, у которого АТС была задана окружением, после обновления описывает её
разделом ``[telephony]`` файла и применяет ``tenant configure`` (RUNBOOK «Конфигурация контура
файлом»).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0048_telephony_pbx"
down_revision: str | None = "0047_tenant_tombstone"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Имя двери читают ``cli.py`` (процесс ``ari``) и ``test_db_guards.py`` (контракт
#: definer-функций). Одно слово на все места.
TELEPHONY_LIST_DOOR = "app.telephony_list"

#: Каталог файлов паролей АТС в контейнере ``ari``. Тот же путь — у команды
#: (``tenant_set_telephony.PBX_SECRETS_DIR``) и у монтажа в ``compose.yaml``.
PBX_SECRETS_DIR = "/run/secrets/ari"

#: Пять колонок АТС — заданы вместе или пусты вместе.
PBX_COLUMNS: tuple[str, ...] = (
    "pbx_host",
    "pbx_port",
    "pbx_app",
    "pbx_username",
    "pbx_password_file",
)

#: Колоночный ``update`` прикладной роли — пять колонок АТС и политика копии.
UPDATE_COLUMNS: tuple[str, ...] = (*PBX_COLUMNS, "keep_copy_on_pbx")

#: Имена констрейнтов — их ловят узлы по имени отказа.
PBX_WHOLE_CK = "telephony_config_pbx_whole_ck"
PBX_PORT_CK = "telephony_config_pbx_port_ck"
PBX_PASSWORD_FILE_CK = "telephony_config_pbx_password_file_ck"

#: Форма пути пароля: одно имя формы слага в каталоге. Классы перечислены явно, без
#: PCRE-шорткатов — та же дисциплина, что у ``tenant_create._SLUG_PATTERN``.
PASSWORD_FILE_FORM = f"^{PBX_SECRETS_DIR}/[a-z0-9]+(-[a-z0-9]+)*$"

#: Право настройки телефонии контура — ДАННЫМИ, второй половиной к ``DEFAULT_ROLES``.
ADMIN_ROLE_CODE = "admin"
TELEPHONY_CAPABILITY = "tenant:telephony"


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть. Форма ``0019``–``0045``."""
    op.execute(
        "insert into app.role_capability (tenant_id, role_id, capability)"
        f" select r.tenant_id, r.id, '{capability}'"
        f"   from app.role as r where r.code = '{code}'"
        " on conflict do nothing"
    )


def _revoke(code: str, capability: str) -> None:
    """Снять право у роли ``code`` во всех тенантах — через соединение с ролью (форма ``0045``)."""
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ------------------------------------------------------------ 1. колонки
    #
    # Колонки АТС — без умолчания: `null` у тенанта без АТС. Политика копии — `not null
    # default false`: умолчание и есть решение владельца (копия удаляется).
    op.execute(
        f"""
        alter table app.telephony_config
          add column pbx_host          text,
          add column pbx_port          integer,
          add column pbx_app           text,
          add column pbx_username      text,
          add column pbx_password_file text,
          add column keep_copy_on_pbx  boolean not null default false,
          add constraint {PBX_WHOLE_CK}
            check (num_nonnulls({", ".join(PBX_COLUMNS)}) in (0, {len(PBX_COLUMNS)})),
          add constraint {PBX_PORT_CK}
            check (pbx_port between 1 and 65535),
          add constraint {PBX_PASSWORD_FILE_CK}
            check (pbx_password_file ~ '{PASSWORD_FILE_FORM}')
        """
    )
    op.execute(
        "comment on column app.telephony_config.pbx_host is"
        " 'Адрес АТС контура (Asterisk ARI) в сети установки. null — АТС у контура не"
        " настроена: процесс ari его не обслуживает. Пять колонок АТС заданы вместе или пусты"
        " вместе. Пишет команда tenant.set_telephony (план 12.1-12), читает процесс ari"
        " дверью app.telephony_list().'"
    )
    op.execute(
        "comment on column app.telephony_config.pbx_password_file is"
        " 'ПУТЬ к файлу пароля пользователя ARI в контейнере ari, а не пароль: колонки со"
        " значением секрета нет и не будет (довод 0013). Одно имя формы слага в каталоге"
        " /run/secrets/ari (bind-монтаж .secrets/ari только на чтение); что имя — слаг ЭТОГО"
        " контура, сверяет команда.'"
    )
    op.execute(
        "comment on column app.telephony_config.keep_copy_on_pbx is"
        " 'Политика копии записи на АТС (решение владельца). false — копия удаляется после"
        " ПРОВЕРЕННОГО присоединения к звонку (sha256 приложенного равен скачанному); true —"
        " заказчик хранит записи на АТС сам.'"
    )
    op.execute(
        f"comment on constraint {PBX_WHOLE_CK} on app.telephony_config is"
        " 'АТС задаётся вся или никак: строка с адресом без пользователя — сокет, который"
        " поднимется с пустым полем и упадёт 401 по кругу.'"
    )
    op.execute(
        f"comment on constraint {PBX_PASSWORD_FILE_CK} on app.telephony_config is"
        " 'Одно имя формы слага в каталоге /run/secrets/ari: .., вложенный каталог и соседний"
        " секрет процесса невыразимы.'"
    )
    op.execute(f"grant update ({', '.join(UPDATE_COLUMNS)}) on app.telephony_config to {APP_ROLE}")

    # -------------------------------------------------------------- 2. дверь
    op.execute(
        f"""
        create function {TELEPHONY_LIST_DOOR}()
        returns table (tenant_id uuid, pbx_host text, pbx_port integer, pbx_app text,
                       pbx_username text, pbx_password_file text, keep_copy_on_pbx boolean)
        language sql
        security definer
        set search_path = pg_catalog, app, public, pg_temp
        as $$
          select c.tenant_id, c.pbx_host, c.pbx_port, c.pbx_app, c.pbx_username,
                 c.pbx_password_file, c.keep_copy_on_pbx
            from app.telephony_config as c
            join app.tenant as t on t.id = c.tenant_id
           where c.pbx_host is not null
             and t.deleted_at is null
           order by c.tenant_id
        $$
        """
    )
    op.execute(f"revoke all on function {TELEPHONY_LIST_DOOR}() from public")
    op.execute(f"grant execute on function {TELEPHONY_LIST_DOOR}() to {APP_ROLE}")

    # -------------------------------------------------------------- 3. право
    #
    # Вторая половина выдачи — существующим контурам. Первая — `_ADMIN` в
    # `app/defaults.py`, и она уезжает ТЕМ ЖЕ коммитом.
    _grant(ADMIN_ROLE_CODE, TELEPHONY_CAPABILITY)


def downgrade() -> None:
    """Снять право, дверь, гранты и колонки — в обратном порядке. Руками.

    Полон намеренно: контур, откатанный до ``0047``, обязан стать контуром, в котором АТС в
    строке тенанта не существует вовсе, у администратора нет права ``tenant:telephony``, а
    процесс ``ari`` снова читает окружение (образом своего выпуска, раздел RUNBOOK «Обновление
    версии и откат»). Адреса АТС, записанные командой, откат теряет вместе с колонками — их
    источник остаётся в файле конфигурации контура и в параметрах строк ``app.action_log``.

    ``revoke`` КОЛОНОЧНЫЙ: строчный снял бы заодно гранты ``0031`` и ``0041``.
    """
    _revoke(ADMIN_ROLE_CODE, TELEPHONY_CAPABILITY)

    op.execute(f"drop function {TELEPHONY_LIST_DOOR}()")

    op.execute(
        f"revoke update ({', '.join(UPDATE_COLUMNS)}) on app.telephony_config from {APP_ROLE}"
    )
    op.execute(
        f"""
        alter table app.telephony_config
          drop constraint {PBX_PASSWORD_FILE_CK},
          drop constraint {PBX_PORT_CK},
          drop constraint {PBX_WHOLE_CK},
          drop column keep_copy_on_pbx,
          drop column pbx_password_file,
          drop column pbx_username,
          drop column pbx_app,
          drop column pbx_port,
          drop column pbx_host
        """
    )
