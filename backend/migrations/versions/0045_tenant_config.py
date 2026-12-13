"""tenant_config: конфигурация контура — тема, класс по 41-ФЗ, слой; байты логотипа; запрет канала

Revision ID: 0045_tenant_config
Revises: 0044_contour_journal
Create Date: 2026-11-09

## Предмет — где контур хранит то, что о нём объявил заказчик

Фаза 12 (решения владельца B1, B2, B5, A4 в ``12-CONTEXT.md``) даёт контуру три
объявления, у которых сегодня нет дома в базе:

* **тема** — акцент для светлой и тёмной темы (четыре значения) и логотип (B2);
* **класс по 41-ФЗ** — ``regulated_41fz`` (B5, критерий 19): ответ заказчика, а не
  вывод кода, и без умолчания;
* **слой** — какие инструменты слоя заказчика включены ЭТОМУ контуру (A4: слой на
  установку, включение по тенанту, по умолчанию выключено) и чем канонизируется
  значение идентичности (B3).

Читатели у объявлений разные (``/api/me``, блок инструментов агента, права агента в
``deps_for``), а писатель у каждого один — команда шины своего плана: тема —
``tenant.set_theme`` (``12-09``), класс — ``tenant.set_legal_class`` (``12-10``),
слой — ``tenant.set_layer`` (``12-14``).

## Одна строка на контур, а не таблица на объявление

``app.tenant_config`` ключуется ``tenant_id`` — строка ОДНА. Три таблицы под три
объявления удвоили бы всё, что делается на каждую таблицу (политика, гранты,
триггер, две записи уборки сида, перепись гвардов), не дав ничего: объявления
читаются вместе (``/api/me`` берёт тему, процесс агента — слой), и у каждого из них
и так своя колонка. Колонки, а не ``jsonb``: решение 10 владельца фазы 10 («форма
известна — значит колонки»), и форма темы закрывается CHECK-ами, которые на ``jsonb``
пришлось бы писать путями.

**Нет строки — «ничего не объявлено».** Ревизия строк не заводит, и это и есть
состояние контура до первой команды: скелет без темы, класс не объявлен, слой
выключен. ``null`` в колонке — то же «не объявлено» для одного объявления:
``regulated_41fz = null`` и ``false`` — РАЗНЫЕ ответы (печать «было: не объявлено»
против «было: нет»), поэтому у колонки нет ни ``not null``, ни умолчания.

## Форма темы закрыта БАЗОЙ — второй рубеж за правилом темы (P12-08)

Правило темы (план ``12-08``) проверяет то же раньше, на записи, и отвечает
человеческой строкой. CHECK здесь — на случай ручной правки базы: значение акцента
уходит в CSS-переменную на КАЖДОМ экране, а невалидное значение пользовательского
свойства гасит ``background-color: var(--accent)`` целиком — первичная кнопка
теряет заливку. Четыре CHECK-а, и каждый назван, потому что узлы ловят отказ по
имени (одно значение может нарушить сразу два правила):

* **форма** — ``^#[0-9a-f]{6}$`` у всех четырёх (P12-04): строчные, ровно шесть
  знаков. ``#FFFFFF``, ``#fff`` и ``rgb(…)`` — отказ; иначе один и тот же цвет имел
  бы несколько записей, и сравнение «было/стало» говорило бы о правке, которой нет;
* **полнота** — все четыре или ни одного (P12-05): половина темы (светлая без
  тёмной) — это контур, у которого в одной из тем акцент скелета рядом с текстом
  заказчика, то есть пара, контраст которой никто не проверял;
* **серый** — у двух ``accent_foreground`` три пары равны (P12-26, решение
  владельца): палитра продукта — нейтраль плюс ровно два хроматических значения, и
  цветной текст на цветной кнопке сделал бы хроматическим третье. Без допуска:
  «почти серый» стал бы порогом, который пришлось бы объяснять.

Контраст 4,5:1 базой НЕ проверяется: это вычисление над гаммой sRGB, а не форма
строки, и второй его дом (PL/pgSQL рядом с питоном правила) разошёлся бы с первым
на первом же уточнении формулы. Форма — свойство значения, контраст — свойство
пары; база держит первое.

## Логотип — байты отдельно, адрес по содержимому

``app.tenant_logo (tenant_id, sha256, mime, width, height, bytes, created_at)``,
ключ ``(tenant_id, sha256)``. В строке конфигурации — только метаданные
(``logo_sha256``, ``logo_mime``, ``logo_width``, ``logo_height``, все четыре или ни
одного): ``/api/me`` отвечает шириной ящика, не трогая байтов (P12-10), а
``?v=<sha256>`` у ручки логотипа даёт браузеру неизменяемый адрес.

* **Адрес ЕСТЬ хэш байтов** — ``CHECK (sha256 = encode(sha256(bytes), 'hex'))``.
  Адрес по содержимому, который писатель вычисляет сам, — соглашение; адрес,
  который база сверяет с содержимым, — свойство. Строка с чужим хэшем сделала бы
  ``?v=`` ложью: браузер навсегда закешировал бы под одним адресом другие байты.
* **Строка неизменна** — прикладной роли ``select, insert``, без ``update`` и
  ``delete``. Под адресом своего хэша байты меняться не могут по построению, а
  СТАРЫЕ байты нужны: смена темы оставляет прежний логотип на месте, и прежний образ
  строки конфигурации (``zz_audit``) находит его по ``logo_sha256``. Цена названа:
  байты сменённых логотипов копятся и уезжают в бэкап; при пределе в 256 КБ на
  логотип это вопрос десятков сменённых тем, а не объёма.
* **Предел 262 144 байт** (P12-14) — CHECK ``octet_length(bytes) <= 262144``:
  логотип-бомба в базе — это бомба в каждом бэкапе и в каждом ответе ручки.
  Число в схеме по решению B2 владельца, а не только в правиле: строку кладёт
  команда, но базу правят и руками.
* **Тип — только PNG или WebP** (B2: SVG нет, риск XSS) — CHECK в обеих таблицах.
* **Стороны положительны.** Диапазоны P12-14 (высота 24–512, ширина до 2048,
  пропорция 1–10) — вопрос владельцу 7 с умолчанием, то есть числа, которые могут
  сдвинуться; в схеме они не пишутся (довод ``0026`` про ``MAX_BODY_CHARS``: число в
  применённой ревизии не переписывается). Схема держит только «сторона есть».
* **Конфигурация ссылается на байты** — внешний ключ ``(tenant_id, logo_sha256) →
  app.tenant_logo``. Строка, называющая логотип, байтов которого нет, НЕВЫРАЗИМА:
  иначе ``/api/me`` отдавал бы ширину ящика под картинку, на которую ручка ответит
  404. ``MATCH SIMPLE``: без логотипа ключ не проверяется, а полноту метаданных
  держит свой CHECK.

## Изоляция — механизмом: ``enable`` + ``force`` + политика ``for all``

Обе таблицы — форма всего проекта: ``using`` И ``with check`` по ``app.tenant_id``.
Замер ``06-04`` знать заранее: при ОТСУТСТВУЮЩЕМ ``with check`` Postgres
переиспользует ``using`` как проверку вставки, поэтому проба «удалить ``with
check``» холоста; узел соседа краснит подмена на ``with check (true)``. Предиката
по тенанту в запросах читателей нет — его делает RLS.

## Гранты — по колонкам, которые пишут команды

* ``app.tenant_config``: ``select, insert`` строкой; ``update`` — по колонкам
  конфигурации, БЕЗ ``tenant_id`` (правка ключа увела бы строку в чужой контур мимо
  всех проверок команды; ``with check`` поймал бы, но второй рубеж — не повод
  открывать первый). ``delete`` не выдан: «снять тему» — это ``null`` в четырёх
  колонках правкой, а не исчезновение строки, и образ правки остаётся в журнале.
* ``app.tenant_logo``: ``select, insert`` — довод выше.

## 41-ФЗ — прикладной роли выдаётся ровно запрет по праву на канал

``0026`` выдал прикладной роли на ``app.messenger_channel`` ``select`` и ОДНУ
колоночную правку (``last_seen_at``; ``0041`` — вторую, ``last_success_at``) с
доводом: «включение канала, путь к секрету и запрет по праву кладёт владелец
(план ``07-18``) — строчный ``update`` дал бы процессу право включить себе канал и
подменить путь к секрету».

**Эта ревизия переписывает ровно третью часть довода, и только её.** Отныне
запрет по праву кладёт команда шины ``tenant.set_legal_class`` (план ``12-10``,
решение B5): класс организации — объявление заказчика через ``tenant configure``,
и оно обязано лечь в аудит и в ``app.action_log``, а не мимо них. Команда пишет
``insert … (tenant_id, channel, forbidden_by_law) on conflict (tenant_id, channel)
do update set forbidden_by_law = excluded.forbidden_by_law`` — и Telegram, и
WhatsApp, создавая строку там, где её нет (P12-17). Для этого нужны ОБЕ половины:
``insert`` на три колонки (строки может не быть) и ``update`` на одну (ветка ``do
update``). Свежая строка получает ``enabled = false`` умолчанием колонки: запрет по
праву канал не включает, и ``channel_declarations`` читает её как заглушку
«запрещено правом», а не как «не подключён».

**Две первые части довода ``0026`` остаются в силе дословно.** ``enabled`` и
``token_file`` прикладной роли не выдаются ни на вставку, ни на правку: роль,
умеющая вставить строку с ``enabled = true`` или со своим ``token_file``, умеет
включить себе канал и подменить путь к секрету. Оба колоночные гранта сужены
именно затем, чтобы ``insert`` строки не стал этой дорогой.

Триггера на таблицу канала ревизия НЕ вешает: ``last_seen_at`` бьётся каждым
оборотом цикла канала, и образ каждой отметки удвоил бы журнал (довод
``NOT_AUDITED["app.messenger_channel"]``). След объявления класса — строка
``app.action_log`` и образ строки ``app.tenant_config``, где класс записан.

## Аудит — ``zz_audit`` на конфигурации, НЕТ на байтах

Конфигурация — объявление заказчика, сделанное командой: before/after-образы и
есть история темы, класса и слоя, а откат темы — штатный обратный дифф. Ключ
одноколоночный (``tenant_id``) ⇒ ``row_id`` заполнится. Своя колонка
``tenant_id`` у строки есть, поэтому образ ложится в её контур без особого случая
(особый случай ``0043`` нужен был реестру, у которого её нет).

Байты логотипа — в ``NOT_AUDITED`` (довод ``0044``: триггер удвоил бы журнал байтами,
256 КБ на образ). Их история — ``logo_sha256`` в образе строки конфигурации, а сами
байты неизменны и не удаляются.

## Три права — администратору, обеими половинами, в ЭТУ ревизию

``tenant:theme``, ``tenant:legal_class``, ``tenant:layer``. Три, а не одно «право
настройки контура», по доводу ``app/defaults.py`` (``stage:*``, ``tenant:create``):
у трёх действий разная обратимость и разная цена ошибки, и одно право сделало бы их
неотличимыми в журнале и в решении «кому выдать». Только администратору: это
настройка КОНТУРА, а не работа с записями. Агент не получает ни одного — у команд
нет агентской поверхности, а «агент не заводит себе инструменты»
(``custom_field_create.py``) верно для слоя буквально. Первая половина — ``_ADMIN``
в ``app/defaults.py`` (новые контуры), вторая — здесь (заведённые). До прихода
команд права стоят в ``AWAITING_A_COMMAND`` гейта полноты с владельцами-планами.
Имена прав — ЛИТЕРАЛАМИ: миграции не импортируют приложение.

## Строк-данных ревизия НЕ заводит

Ни строк конфигурации существующим контурам (нет строки — «ничего не объявлено»),
ни строк канала: ревизия, вставившая доменную строку, сделала бы это мимо шины
команд и мимо ``app.action_log``, то есть завела бы второй путь записи (довод
``0040``). Права ролей — данные доступа, а не доменные строки; их довыдача
существующим контурам — вторая половина выдачи, форма ``0019``–``0044``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0045_tenant_config"
down_revision: str | None = "0044_contour_journal"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0044. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Форма значения цвета (P12-04): ``#rrggbb`` строчными. Та же строка — у правила
#: темы плана ``12-08`` и у проверки фронтенда (P12-08).
COLOR_FORM = "^#[0-9a-f]{6}$"

#: Четыре значения акцента: две темы × (акцент, текст на акценте).
ACCENT_COLUMNS: tuple[str, ...] = (
    "accent_light",
    "accent_foreground_light",
    "accent_dark",
    "accent_foreground_dark",
)

#: Текст на акценте — только серый (P12-26).
FOREGROUND_COLUMNS: tuple[str, ...] = ("accent_foreground_light", "accent_foreground_dark")

#: Метаданные логотипа в строке конфигурации — все четыре или ни одного.
LOGO_META_COLUMNS: tuple[str, ...] = ("logo_sha256", "logo_mime", "logo_width", "logo_height")

#: Типы логотипа (B2: только PNG или WebP; SVG нет — риск XSS).
LOGO_MIMES: tuple[str, ...] = ("image/png", "image/webp")

#: Предел байтов логотипа (P12-14).
LOGO_MAX_BYTES = 262_144

#: Имена констрейнтов — списком: их читают узлы ``test_tenant_config_schema.py``.
CONFIG_PK = "tenant_config_pkey"
CONFIG_TENANT_FK = "tenant_config_tenant_fk"
CONFIG_ACCENT_FORM_CK = "tenant_config_accent_form_ck"
CONFIG_ACCENT_WHOLE_CK = "tenant_config_accent_whole_ck"
CONFIG_ACCENT_GREY_CK = "tenant_config_accent_grey_ck"
CONFIG_LOGO_WHOLE_CK = "tenant_config_logo_whole_ck"
CONFIG_LOGO_MIME_CK = "tenant_config_logo_mime_ck"
CONFIG_LOGO_FK = "tenant_config_logo_fk"
LOGO_PK = "tenant_logo_pkey"
LOGO_TENANT_FK = "tenant_logo_tenant_fk"
LOGO_ADDRESS_CK = "tenant_logo_address_ck"
LOGO_SIZE_CK = "tenant_logo_size_ck"
LOGO_MIME_CK = "tenant_logo_mime_ck"
LOGO_DIMENSIONS_CK = "tenant_logo_dimensions_ck"

#: Табличные гранты прикладной роли на конфигурацию. ``update`` — колоночный, ниже.
CONFIG_GRANTS = "select, insert"

#: Колонки конфигурации, которые правят команды, — все, КРОМЕ ключа ``tenant_id``.
#: ``updated_at`` в списке: команда ставит его сама (форма ``0031``).
CONFIG_UPDATE_COLUMNS: tuple[str, ...] = (
    "regulated_41fz",
    *ACCENT_COLUMNS,
    *LOGO_META_COLUMNS,
    "layer_tools",
    "identity_canonicalize",
    "updated_at",
)

#: Гранты прикладной роли на байты логотипа: строки неизменны.
LOGO_GRANTS = "select, insert"

#: Запрет по праву на канал: вставка строки тремя колонками и правка одной.
#: Писатель — команда ``tenant.set_legal_class`` (план ``12-10``), литералом.
CHANNEL_INSERT_COLUMNS: tuple[str, ...] = ("tenant_id", "channel", "forbidden_by_law")
CHANNEL_UPDATE_COLUMN = "forbidden_by_law"
LEGAL_CLASS_COMMAND = "tenant.set_legal_class"

#: Три права настройки контура — ДАННЫМИ, второй половиной к ``DEFAULT_ROLES``.
ADMIN_ROLE_CODE = "admin"
CONFIG_CAPABILITIES: tuple[str, ...] = ("tenant:theme", "tenant:legal_class", "tenant:layer")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма ``0019``–``0044`` дословно: предиката по тенанту нет (миграция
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


def _all_or_none(columns: Sequence[str]) -> str:
    """CHECK «все колонки набора заданы или ни одна»."""
    return f"num_nonnulls({', '.join(columns)}) in (0, {len(columns)})"


def _grey(column: str) -> str:
    """Три пары ``#rrggbb`` равны. ``null`` проходит: полноту держит свой CHECK."""
    return (
        f"({column} is null or (substr({column}, 2, 2) = substr({column}, 4, 2)"
        f" and substr({column}, 4, 2) = substr({column}, 6, 2)))"
    )


def _mimes() -> str:
    return ", ".join(f"'{mime}'" for mime in LOGO_MIMES)


def upgrade() -> None:
    # ---------------------------------------------------- 1. байты логотипа
    #
    # ПЕРВОЙ: конфигурация ссылается на неё внешним ключом. Без триггера аудита
    # (запись в NOT_AUDITED). Индексов сверх первичного ключа нет: единственный
    # вопрос к таблице — «байты по адресу (tenant_id, sha256)», и это ключ.
    op.execute(
        f"""
        create table app.tenant_logo (
          tenant_id   uuid        not null,
          sha256      text        not null,
          mime        text        not null,
          width       integer     not null,
          height      integer     not null,
          bytes       bytea       not null,
          created_at  timestamptz not null default now(),
          constraint {LOGO_PK} primary key (tenant_id, sha256),
          constraint {LOGO_TENANT_FK}
            foreign key (tenant_id) references app.tenant (id),
          constraint {LOGO_ADDRESS_CK}
            check (sha256 = encode(sha256(bytes), 'hex')),
          constraint {LOGO_SIZE_CK}
            check (octet_length(bytes) <= {LOGO_MAX_BYTES}),
          constraint {LOGO_MIME_CK}
            check (mime in ({_mimes()})),
          constraint {LOGO_DIMENSIONS_CK}
            check (width > 0 and height > 0)
        )
        """
    )
    op.execute(
        "comment on table app.tenant_logo is"
        " 'Байты логотипа контура (решение B2 фазы 12) с адресом ПО СОДЕРЖИМОМУ:"
        " ключ (tenant_id, sha256), и CHECK сверяет адрес с хэшем байтов. Строки"
        " НЕИЗМЕННЫ — прикладной роли select и insert, без update и delete: под адресом"
        " своего хэша байты меняться не могут, а старые нужны откату темы (прежний образ"
        " app.tenant_config находит их по logo_sha256). Только PNG или WebP (SVG нет —"
        " риск XSS), не больше 262144 байт. Без аудита: образ удвоил бы журнал байтами."
        " Пишет только команда tenant.set_theme (план 12-09).'"
    )
    op.execute(
        f"comment on constraint {LOGO_ADDRESS_CK} on app.tenant_logo is"
        " 'Адрес по содержимому — свойство, а не соглашение писателя: строка с чужим"
        " хэшем сделала бы адрес ?v= ложью, и браузер навсегда закешировал бы под ним"
        " другие байты.'"
    )

    # Порядок внутри таблицы ФИКСИРОВАН: таблица → индексы → enable → force →
    # политика → гранты. Триггера аудита нет (запись в NOT_AUDITED).
    op.execute("alter table app.tenant_logo enable row level security")
    op.execute("alter table app.tenant_logo force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.tenant_logo
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {LOGO_GRANTS} on app.tenant_logo to {APP_ROLE}")

    # -------------------------------------------- 2. конфигурация контура
    #
    # Одна строка на контур; нет строки — «ничего не объявлено». `null` в колонке
    # объявления — «не объявлено» для него одного; у `regulated_41fz` умолчания
    # нет намеренно (B5: класс заказчика кодом не угадывается).
    accent_form = " and ".join(
        f"({column} is null or {column} ~ '{COLOR_FORM}')" for column in ACCENT_COLUMNS
    )
    accent_grey = " and ".join(_grey(column) for column in FOREGROUND_COLUMNS)
    op.execute(
        f"""
        create table app.tenant_config (
          tenant_id                uuid        not null,
          regulated_41fz           boolean,
          accent_light             text,
          accent_foreground_light  text,
          accent_dark              text,
          accent_foreground_dark   text,
          logo_sha256              text,
          logo_mime                text,
          logo_width               integer,
          logo_height              integer,
          layer_tools              text[]      not null default '{{}}',
          identity_canonicalize    text,
          updated_at               timestamptz not null default now(),
          constraint {CONFIG_PK} primary key (tenant_id),
          constraint {CONFIG_TENANT_FK}
            foreign key (tenant_id) references app.tenant (id),
          constraint {CONFIG_ACCENT_FORM_CK} check ({accent_form}),
          constraint {CONFIG_ACCENT_WHOLE_CK} check ({_all_or_none(ACCENT_COLUMNS)}),
          constraint {CONFIG_ACCENT_GREY_CK} check ({accent_grey}),
          constraint {CONFIG_LOGO_WHOLE_CK} check ({_all_or_none(LOGO_META_COLUMNS)}),
          constraint {CONFIG_LOGO_MIME_CK}
            check (logo_mime is null or logo_mime in ({_mimes()})),
          constraint {CONFIG_LOGO_FK}
            foreign key (tenant_id, logo_sha256)
            references app.tenant_logo (tenant_id, sha256)
        )
        """
    )
    op.execute(
        "comment on table app.tenant_config is"
        " 'Конфигурация контура, объявленная заказчиком (фаза 12, решения B1, B2, B5, A4):"
        " тема, класс по 41-ФЗ, включённые инструменты слоя, канонизация идентичности."
        " Одна строка на контур; нет строки — ничего не объявлено. Писатели — команды"
        " шины: tenant.set_theme (12-09), tenant.set_legal_class (12-10), tenant.set_layer"
        " (12-14); под zz_audit, поэтому образ строки и есть история объявлений."
        " Прикладной роли — select, insert и колоночный update без ключа; delete не"
        " выдан: снять объявление — значит записать null правкой, а не стереть строку.'"
    )
    op.execute(
        "comment on column app.tenant_config.regulated_41fz is"
        " 'Класс организации по 41-ФЗ (критерий 19, решение B5): ответ заказчика, а не"
        " вывод кода. null — не объявлено, и это другой ответ, чем false; умолчания нет"
        " намеренно. Запрет по праву на каналах ставит та же команда в той же транзакции.'"
    )
    op.execute(
        "comment on column app.tenant_config.layer_tools is"
        " 'Имена команд слоя заказчика, включённых ЭТОМУ контуру (решение A4: слой на"
        " установку, включение по тенанту, по умолчанию выключено). Пустой набор — слой"
        " контуру не включён. Читают блок инструментов и права агента в deps_for.'"
    )
    op.execute(
        "comment on column app.tenant_config.logo_sha256 is"
        " 'Адрес байтов логотипа в app.tenant_logo (внешний ключ): строка, называющая"
        " логотип без байтов, невыразима. Метаданные логотипа — все четыре колонки или ни"
        " одной.'"
    )
    op.execute(
        f"comment on constraint {CONFIG_ACCENT_GREY_CK} on app.tenant_config is"
        " 'Текст на акценте — только серый: три пары #rrggbb равны (P12-26, решение"
        " владельца). Цветной текст на цветной кнопке сделал бы хроматическим третье"
        " значение палитры. Без допуска.'"
    )

    op.execute("alter table app.tenant_config enable row level security")
    op.execute("alter table app.tenant_config force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.tenant_config
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {CONFIG_GRANTS} on app.tenant_config to {APP_ROLE}")
    op.execute(
        f"grant update ({', '.join(CONFIG_UPDATE_COLUMNS)}) on app.tenant_config to {APP_ROLE}"
    )
    # Ключ одноколоночный ⇒ `row_id` заполнится, и строки аудита останутся
    # выбираемыми по индексу `change_log_tenant_row_idx`.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.tenant_config
          for each row execute function audit.log_change('tenant_id')
        """
    )

    # ------------------------------------- 3. запрет по праву на канале
    #
    # Довод 0026 «запрет по праву кладёт владелец» переписан (докстрока): отныне
    # его кладёт команда шины tenant.set_legal_class. `enabled` и `token_file`
    # прикладной роли по-прежнему НЕ выдаются — ни на вставку, ни на правку.
    op.execute(
        f"grant insert ({', '.join(CHANNEL_INSERT_COLUMNS)}) on app.messenger_channel to {APP_ROLE}"
    )
    op.execute(f"grant update ({CHANNEL_UPDATE_COLUMN}) on app.messenger_channel to {APP_ROLE}")

    # ------------------------------------------------------------ 4. права
    #
    # Вторая половина выдачи — существующим контурам. Первая — `_ADMIN` в
    # `app/defaults.py`, и она уезжает ТЕМ ЖЕ коммитом.
    for capability in CONFIG_CAPABILITIES:
        _grant(ADMIN_ROLE_CODE, capability)


def downgrade() -> None:
    """Снять права, гранты канала, конфигурацию и байты — в обратном порядке. Руками.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет таблицу, грант, триггер
    или право, объявляет откат существующим и им не является. Контур, откатанный до
    ``0044``, обязан стать контуром, в котором конфигурации заказчика не существует
    вовсе, у администратора нет трёх прав, а прикладная роль снова не может
    объявить запрет по праву на канале.

    ``revoke`` на канале КОЛОНОЧНЫЙ: строчный ``revoke update on
    app.messenger_channel`` снял бы заодно ``last_seen_at`` (``0026``) и
    ``last_success_at`` (``0041``), то есть сломал бы приём, не оставив следа в
    откате (довод ``0041``).

    Строки ``app.action_log`` и образы ``audit.change_log`` о состоявшихся
    объявлениях откат не трогает: журнал бессрочен и append-only (D-15). Строки
    канала, вставленные командой класса, переживают откат — они законны и на
    ``0044`` (там их кладёт владелец), а снять их значило бы выдумать за заказчика,
    что запрета не было.
    """
    for capability in reversed(CONFIG_CAPABILITIES):
        _revoke(ADMIN_ROLE_CODE, capability)

    op.execute(f"revoke update ({CHANNEL_UPDATE_COLUMN}) on app.messenger_channel from {APP_ROLE}")
    op.execute(
        f"revoke insert ({', '.join(CHANNEL_INSERT_COLUMNS)})"
        f" on app.messenger_channel from {APP_ROLE}"
    )

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.tenant_config")
    op.execute(
        f"revoke update ({', '.join(CONFIG_UPDATE_COLUMNS)}) on app.tenant_config from {APP_ROLE}"
    )
    op.execute(f"revoke {CONFIG_GRANTS} on app.tenant_config from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.tenant_config")
    op.execute("alter table app.tenant_config no force row level security")
    op.execute("alter table app.tenant_config disable row level security")
    op.execute("drop table app.tenant_config")

    op.execute(f"revoke {LOGO_GRANTS} on app.tenant_logo from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.tenant_logo")
    op.execute("alter table app.tenant_logo no force row level security")
    op.execute("alter table app.tenant_logo disable row level security")
    op.execute("drop table app.tenant_logo")
