"""deal: дом сделки — единица суммы объявлена, стадия чужой воронки невыразима

Revision ID: 0036_deal
Revises: 0035_pipeline_and_stages
Create Date: 2026-09-22

``DEAL-01`` (сделка с именем, клиентом, стадией и суммой), ``DEAL-03`` (сделка
без клиента не существует) и ``DEAL-04`` (сумма и дни на стадии) кладутся одной
таблицей ``app.deal`` по форме ``0022_task.py``: RLS + ``FORCE`` + политика
обеими половинами + колоночные гранты + ``zz_audit`` + per-tenant уникальность.

## Единица суммы — В РУБЛЯХ, и это объявлено там, где её прочитают

Урок фазы 9 дословно (``10-UI-SPEC § Задача Б``): ``numeric`` без объявленной
единицы читается как «то, что первым придёт в голову», и ошибка в 100 раз даёт
«4 500 ₽» вместо «450 000 ₽» — **на экране это исправная подпись, а не
поломка**, и ни одно звено цепочки критерия 3 от неё не покраснеет. Хранение в
копейках при печати как рублей — самая частая денежная ошибка в CRM, и она
молчит. Поэтому единица объявлена ТРИЖДЫ, и каждое место держит своё: докстрока
``app/deals/deal.py`` (для того, кто пишет команду), комментарий колонки
``app.deal.amount`` (для того, кто читает каталог) и узел на известном значении
``450000.50`` с пробой срывом домножением на 100
(``tests/integration/test_deal_references.py``). Контракт UI требует ``amount``
в рублях на границе API; единица хранения — те же рубли, и пересчёта серверу
делать не из чего.

## У сделки ЕСТЬ собственный ``pipeline_id`` — решение, принятое сознательно

``10-RESEARCH § 4.4`` оставил его планировщику. Выводить воронку через стадию
корректно ровно до дня, когда воронок станет две: тогда никакой инвариант не
помешает сделке оказаться на стадии ЧУЖОЙ воронки — и RLS такую строку
ПОКАЖЕТ, потому что предикат смотрит на ``tenant_id``. HubSpot держит обе
ссылки именно поэтому. Цена — одна колонка; выгода — композитная ссылка
``(tenant_id, stage_id, pipeline_id) → app.stage (tenant_id, id, pipeline_id)``,
ради которой ``0035`` завела ``stage_tenant_id_pipeline_uq``. Стадия чужой
воронки становится НЕВЫРАЗИМОЙ, а не запрещённой вежливо в обработчике.

## ``stage_entered_at not null`` — и следствие названо здесь, а не обнаружено

Сделка на стадии есть всегда, значит дата входа на неё есть всегда. Следствие
для контракта: ``days_on_stage`` в ответе НИКОГДА не бывает ``null``, и ветка
``10-UI-SPEC § Данные`` «``null`` ⇒ сегмента нет» сервером сегодня НЕ
ПРОИЗВОДИТСЯ. Узел фронтенда на эту ветку обязан подаваться синтетическим
значением, а не живым ответом, — иначе он зелен по построению.

## ``delete`` выдан — и это ОТЛИЧИЕ от стадии, записанное, а не оставленное

``deal.create`` (план ``10-06``) объявляется ``REVERSIBLE``: обратное к
``op = 'I'`` есть DELETE строки целиком, и без права откат создания был бы
обещанием (форма ``0022``: ``task.create``). У стадии ``delete`` НЕ выдан
(``0035``), потому что её убирание — архивация, и права некому исполнить.
У сделки состояния «архивирована» нет: она либо на стадии, либо её не заводили.

## Права на сделку — ОБЕИМИ половинами, и в ЭТУ ревизию

``deal:create`` и ``deal:update`` выдаются ролям людей (``admin``, ``head``,
``manager``) здесь и в ``DEFAULT_ROLES`` (``app/defaults.py``) — форма
``0022_task.py``. Каждое право приезжает тем же коммитом, что и его команда
(план ``10-06``). Дописано в ``0036``, а не отдельной ревизией: на момент правки
ревизия не была применена ни на одном контуре. ``agent`` не получает ни одного.

## ``client_id`` не правится никем — до ревизии ``0038``

``update`` сужен колонками (приём ``0030``/``0031``). ``client_id`` в списке
нет: перевесить сделку на другого клиента — не правка поля, а операция
объединения (``10-PATTERNS § 2.7г``). Право на эту колонку выдаст ревизия
``0038`` планом ``10-17`` вместе с командой ``client.merge`` и с названным
единственным писателем — форма ревизии одной привилегии уже есть в дереве
(``0032_call_recording_rights.py``, ``0034``). Узел равенства множеств в
``test_deal_schema.py`` обязан быть расширен ТЕМ ЖЕ коммитом.

## Колонок ``jsonb`` НОЛЬ — решение 10 владельца действует на всю фазу

Довод ``0035`` дословно: гейт ``test_design_no_score.py`` читает ИМЕНА колонок,
но не содержимое мешка, и ``{"probability": 0.7}`` внутри ``metadata jsonb``
прошёл бы зелёным. Поля объявляются колонками поимённо.

## ``origin_event_id`` — колонка, у которой в этой фазе НЕТ писателя

Ссылка на запись ленты, из которой сделка выросла (письмо, звонок). Заведена
ЗДЕСЬ, потому что колонка стоит миграции, а писатель — нет; писателя в фазе 10
не будет: сделку заводит человек и только он (P10-12), а ``deal.create``
(``10-06``) обязан записать этот долг своим владельцем — а не оставить колонку
молча. Внешнего ключа нет намеренно, по доводу ``app.task.span_id``: лента
версионируется, и ключ сделал бы бессрочную сделку препятствием переиндексации.

## Строк в ``app.deal`` ревизия НЕ вставляет

Ревизия, вставляющая доменную строку, делает это мимо шины команд и мимо
``action_log`` — то есть заводит ВТОРОЙ путь записи (дословный довод
``api/documents.py:1-21``). Сделки заводит ``deal.create`` и сид (``10-26``).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0036_deal"
down_revision: str | None = "0035_pipeline_and_stages"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0035. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Предел длины имени — ТОТ ЖЕ, что ``DEAL_TITLE_MAX`` в ``app/deals/deal.py``.
#: Приложение обязано отказать раньше и понятнее, база — отказать вообще всегда.
TITLE_MAX = 120

#: Форма кода валюты — ТА ЖЕ, что ``CURRENCY_PATTERN`` в ``app/deals/deal.py``.
#: Без PCRE-шорткатов: образец уедет в tool-схему агента.
CURRENCY_PATTERN = "^[A-Z]{3}$"

#: Имена констрейнтов и индексов — списком, потому что их будут читать КОМАНДЫ.
#: Конфликт по ИМЕНИ констрейнта — приём ``custom_field_create.py:186-189``, и
#: второй список имён в обработчике был бы вторым домом того же решения.
DEAL_TENANT_ID_UQ = "deal_tenant_id_uq"
DEAL_BOARD_IDX = "deal_board_idx"
DEAL_CLIENT_SAME_TENANT_FK = "deal_client_same_tenant_fk"
DEAL_PIPELINE_SAME_TENANT_FK = "deal_pipeline_same_tenant_fk"
DEAL_STAGE_SAME_PIPELINE_FK = "deal_stage_same_pipeline_fk"
DEAL_AMOUNT_HAS_CURRENCY_CK = "deal_amount_has_currency_ck"
DEAL_CURRENCY_FORM_CK = "deal_currency_form_ck"
DEAL_TITLE_NOT_BLANK_CK = "deal_title_not_blank_ck"
DEAL_TITLE_LENGTH_CK = "deal_title_length_ck"
DEAL_AMOUNT_NOT_NEGATIVE_CK = "deal_amount_not_negative_ck"

#: Табличные гранты. ``delete`` ВЫДАН — ради отката ``deal.create``: обратный
#: дифф к ``op = 'I'`` есть DELETE строки целиком (форма ``0022``,
#: ``TASK_GRANTS``). Это отличие от ``0035``, где ``delete`` не выдан ни одной
#: из двух таблиц, — довод в докстроке.
TABLE_GRANTS = "select, insert, delete"

#: Колонки, доступные правке: имя, сумма с валютой, стадия с датой входа и
#: отметка правки. ``client_id`` НЕ входит — право выдаёт ``0039`` (план
#: ``10-17``, ``client.merge``); ``0038`` — это дверь перечисления тенантов для
#: ``importparse``, и номер здесь был неверен (``IN-03``). Комментарий в схеме
#: читают ВМЕСТО планов — так написано в соседних комментариях этого же файла,
#: и неверный номер отправляет читателя не в ту ревизию.
#: ``pipeline_id`` не входит — перенос сделки в другую воронку не правка поля,
#: и команды такой у фазы нет.
UPDATABLE_COLUMNS = "title, amount, currency, stage_id, stage_entered_at, updated_at"

#: Роли ЛЮДЕЙ, которым выдаются права на сделку. Дефолт контракта — те же
#: роли, что видят карточку (``10-UI-SPEC``, открытый вопрос 7). ``agent`` в
#: этом списке НЕТ: у создания и правки сделки нет агентской поверхности
#: (P10-12), и право у роли агента выглядело бы разрешением на то, чего команда
#: ему не предлагает. Единственное право агента на сделку — ниже, отдельно.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")

#: Права на сделку — ДАННЫМИ, второй половиной к ``DEFAULT_ROLES``
#: (``app/defaults.py``). Каждое приезжает ТЕМ ЖЕ коммитом, что и его команда:
#: ``deal:create`` — с ``deal.create``, ``deal:update`` — с ``deal.update``
#: (план ``10-06``), ``deal:move_stage`` — с ``deal.move_stage`` (план ``10-10``).
#: Права дописаны В ЭТУ ревизию, а не отдельной: на момент КАЖДОЙ из двух
#: правок она не была применена ни на одном контуре (dev-контур стоял на
#: ``0035`` и 2026-09-22, и 2026-09-23 — проверено запросом к ``alembic_version``
#: ДО правки), и ревизия «только права» описывала бы состояние, которого не
#: было. Следующий номер (``0037``) занят планом ``10-15``.
DEAL_CAPABILITIES: tuple[str, ...] = ("deal:create", "deal:update", "deal:move_stage")

#: Право АГЕНТА на сделку — одно: перенос по стадиям (план ``10-10``, DEAL-05).
#: Выдаётся роли ``agent`` — четвёртому коду ревизии ``0014`` — по доводу
#: ``document:update`` в ``app/defaults.py``: право даёт ЧЕМ действовать,
#: политика (``deal.move_stage: deny`` в дефолтном наборе) решает, действовать
#: ли, и без права строка политики была бы недоказуема срывом. Кортеж, а не
#: строка: следующее право агента на сделку, если появится, встанет сюда, а не
#: в ``DEAL_CAPABILITIES`` за компанию.
AGENT_ROLE_CODE = "agent"
AGENT_DEAL_CAPABILITIES: tuple[str, ...] = ("deal:move_stage",)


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
    # --------------------------------------------------------------- 1. сделка
    #
    # Ни одной колонки `jsonb`: решение 10 владельца, довод — в докстроке.
    # `origin_event_id` без внешнего ключа и без писателя в этой фазе — довод
    # там же.
    op.execute(
        f"""
        create table app.deal (
          id               uuid          not null primary key,
          tenant_id        uuid          not null references app.tenant(id),
          client_id        uuid          not null,
          pipeline_id      uuid          not null,
          stage_id         uuid          not null,
          title            text          not null,
          amount           numeric(14,2),
          currency         text,
          stage_entered_at timestamptz   not null,
          origin_event_id  uuid,
          created_at       timestamptz   not null default now(),
          updated_at       timestamptz   not null default now(),
          constraint {DEAL_CLIENT_SAME_TENANT_FK}
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint {DEAL_PIPELINE_SAME_TENANT_FK}
            foreign key (tenant_id, pipeline_id) references app.pipeline (tenant_id, id),
          constraint {DEAL_STAGE_SAME_PIPELINE_FK}
            foreign key (tenant_id, stage_id, pipeline_id)
            references app.stage (tenant_id, id, pipeline_id),
          constraint {DEAL_TITLE_NOT_BLANK_CK}
            check (btrim(title) <> ''),
          constraint {DEAL_TITLE_LENGTH_CK}
            check (length(btrim(title)) <= {TITLE_MAX}),
          constraint {DEAL_AMOUNT_HAS_CURRENCY_CK}
            check (amount is null or currency is not null),
          constraint {DEAL_CURRENCY_FORM_CK}
            check (currency is null or currency ~ '{CURRENCY_PATTERN}'),
          constraint {DEAL_AMOUNT_NOT_NEGATIVE_CK}
            check (amount is null or amount >= 0)
        )
        """
    )
    op.execute(
        "comment on table app.deal is"
        " 'Сделка (DEAL-01, DEAL-03, DEAL-04): имя пишет человек, клиент обязателен,"
        " стадия — ТОЙ ЖЕ воронки, что pipeline_id (композитная ссылка, а не"
        " проверка в обработчике). Сумма В РУБЛЯХ, единица объявлена комментарием"
        " колонки amount. Колонок jsonb НЕТ (решение 10 владельца). Кто завёл"
        " сделку и кто её двигал — app.action_log через audit.change_log, а не"
        " колонка.'"
    )
    # Комментарий единицы — ПОЛНЫМ предложением, с ценой ошибки. Сокращать
    # нельзя: «сумма в рублях» без цены читается как стилевая пометка и
    # снимается первым же рефакторингом (10-PATTERNS § 2.7е).
    op.execute(
        "comment on column app.deal.amount is"
        " 'Сумма сделки В РУБЛЯХ (numeric(14,2)), не в копейках. Единица объявлена"
        " здесь потому, что numeric без объявленной единицы читается как «то, что"
        " первым придёт в голову», и ошибка в 100 раз даёт «4 500 ₽» вместо"
        " «450 000 ₽» — на экране это исправная подпись, а не поломка. Контракт UI"
        " требует amount в рублях на границе API; единица хранения — те же рубли,"
        " и пересчёта серверу делать не из чего. NULL — сумму не заводили; 0 — сумма"
        " известна и равна нулю. Сумма без валюты невыразима (deal_amount_has_currency_ck).'"
    )
    op.execute(
        "comment on column app.deal.stage_entered_at is"
        " 'Дата входа на текущую стадию; NOT NULL, потому что сделка на стадии есть"
        " всегда. Следствие для контракта: days_on_stage в ответе НИКОГДА не бывает"
        " null, и ветка «null ⇒ сегмента нет» (10-UI-SPEC § Данные) сервером"
        " сегодня НЕ производится — узел фронтенда на неё обязан подаваться"
        " синтетическим значением, иначе он зелен по построению. Считает дни"
        " сервер, фронтенд печатает.'"
    )
    op.execute(
        "comment on column app.deal.origin_event_id is"
        " 'Запись ленты, из которой сделка выросла (письмо, звонок). Писателя в"
        " фазе 10 НЕТ: сделку заводит человек (P10-12), и deal.create (10-06)"
        " обязан записать этот долг своим владельцем. Внешнего ключа нет по доводу"
        " app.task.span_id: лента версионируется.'"
    )
    op.execute(
        "comment on column app.deal.pipeline_id is"
        " 'Собственная ссылка на воронку, а не вывод через стадию: без неё при двух"
        " воронках сделка могла бы стоять на стадии чужой, и RLS такую строку"
        " показала бы. Держится композитной ссылкой deal_stage_same_pipeline_fk.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Уникальность per-tenant — та же форма, что у `app.task` и `app.stage`:
    # без неё композитная ссылка на сделку невыразима, а глобальная была бы
    # каналом утечки факта существования чужой записи (STACK.md §6).
    op.execute(f"create unique index {DEAL_TENANT_ID_UQ} on app.deal (tenant_id, id)")
    # Индекс доски: состав повторяет объявленный порядок колонки (10-UI-SPEC,
    # открытый вопрос 9: по дате последнего перехода, свежие сверху), и
    # совпадение не избыточно — индекс делает порядок дешёвым, ORDER BY в
    # запросе делает его гарантированным. `id desc` — тай-брейк для окна
    # «лишней строкой» (план 10-09).
    op.execute(
        f"create index {DEAL_BOARD_IDX} on app.deal"
        f" (tenant_id, pipeline_id, stage_id, stage_entered_at desc, id desc)"
    )

    # Порядок внутри таблицы ФИКСИРОВАН и проверяется guard-тестами:
    # таблица → индексы → enable → force → политика → гранты → триггер.
    op.execute("alter table app.deal enable row level security")
    op.execute("alter table app.deal force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.deal
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    # delete — ради обратного диффа отката deal.create (обратное к op = 'I'
    # есть DELETE). update КОЛОНОЧНЫЙ: довод при объявлении UPDATABLE_COLUMNS.
    op.execute(f"grant {TABLE_GRANTS} on app.deal to {APP_ROLE}")
    op.execute(f"grant update ({UPDATABLE_COLUMNS}) on app.deal to {APP_ROLE}")
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.deal
          for each row execute function audit.log_change('id')
        """
    )

    # Вторая половина выдачи прав — существующим тенантам. Первая —
    # `DEFAULT_ROLES`. `on conflict do nothing` делает оба порядка законными.
    for code in HUMAN_ROLE_CODES:
        for capability in DEAL_CAPABILITIES:
            _grant(code, capability)
    for capability in AGENT_DEAL_CAPABILITIES:
        _grant(AGENT_ROLE_CODE, capability)


def downgrade() -> None:
    """Снять сделку — вместе с правами, политикой и триггером.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет таблицу, политику или
    право, объявляет откат существующим и им не является. Контур, откатанный до
    ``0035``, обязан стать контуром, в котором сделки не существует вовсе, — а
    ``stage_tenant_id_pipeline_uq`` ревизии ``0035``, на который опирается
    ссылка стадии, остаётся: он не наш.

    Строки ``app.action_log`` о сделках откат НЕ трогает и трогать не может:
    журнал бессрочен и append-only (D-15). Схема уходит, след остаётся.
    """
    for capability in AGENT_DEAL_CAPABILITIES:
        _revoke(AGENT_ROLE_CODE, capability)
    for code in HUMAN_ROLE_CODES:
        for capability in DEAL_CAPABILITIES:
            _revoke(code, capability)
    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.deal")
    op.execute(f"revoke update ({UPDATABLE_COLUMNS}) on app.deal from {APP_ROLE}")
    op.execute(f"revoke {TABLE_GRANTS} on app.deal from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.deal")
    op.execute("alter table app.deal no force row level security")
    op.execute("alter table app.deal disable row level security")
    op.execute(f"drop index app.{DEAL_BOARD_IDX}")
    op.execute(f"drop index app.{DEAL_TENANT_ID_UQ}")
    op.execute("drop table app.deal")
