"""email_draft: черновик письма как доменная запись + два права на него

Revision ID: 0020_email_draft
Revises: 0019_agent_write_rights
Create Date: 2026-09-06

AGENT-21: черновик готовит агент, отправку делает ЧЕЛОВЕК. Форма — НОВАЯ
``REVERSIBLE``-команда ``email.draft`` со своей таблицей, а не флаг «черновик»
внутри ``email.send``.

**Почему не флаг.** Флаг сделал бы обратимость команды зависящей от ЗНАЧЕНИЯ
поля, а ``Reversibility`` — свойство ДЕКЛАРАЦИИ, проверяемое ``register()`` до
всякого вызова. Команда, чья обратимость зависит от аргумента, ломает предикат
AGENT-03 в шине, ``canRevert`` в интерфейсе и ``_declared_for`` в откатчике
одновременно — тремя разными способами и все три молча.

## Права: ДВА агенту, и второе — не описка

Ревизия выдаёт роли ``agent`` **``email:draft`` и ``email:send``**, а ролям
людей — ``email:draft``.

**``email:send`` агенту выдаётся НАМЕРЕННО.** Тем же планом снимается
СЛУЧАЙНЫЙ рубеж «процесс агента собран без порта почты» (без порта не уходит
дайджест AUDIT-11), и на его место встаёт ОБЪЯВЛЕННЫЙ: ``email.send`` запрещена
агенту правилом дефолтной политики тенанта. Объявленный рубеж обязан быть
доказуем срывом — снять ``deny``, и узел краснеет. Без права ``email:send``
снятие ``deny`` не изменило бы ничего: отказ пришёл бы от
``require_capability`` третьим текстом, то есть проба мерила бы не тот рубеж.
Ровно на этом фаза уже споткнулась четырежды, и разбор каждой холостой пробы
записан в ``06-VALIDATION``.

**Читателю, который придёт снимать это право «на всякий случай»:** вместе с
ним снимается прибор. Агента от отправки письма клиенту удерживает СТРОКА
политики (``app/policy.py``, применяется онбордингом в ревизию 1), и её
достаточность — измеренный факт, а не надежда: узел
``test_email_draft.py::test_the_agent_may_not_send_mail_and_the_rule_is_what_holds``
краснеет ровно при снятии этой строки.

**Деградация обеих половин прав — в ЗАКРЫТУЮ сторону, и это проверено, а не
предположено.** Права в этом продукте живут двумя половинами (``Pitfall 8``):
декларацией ``app/defaults.py`` (новые тенанты, актор процесса агента) и этой
ревизией (уже заведённые контуры). Отказ ЛЮБОЙ из них не открывает отправку
писем:

* нет миграции данных политики ⇒ у тенанта нет строки политики ⇒ ``deny``
  первым рубежом fail-closed (``app/policy.py``): рубеж держит ОТСУТСТВИЕ
  строки — тот самый случайный механизм, который названный рубеж дополняет, а
  не отменяет;
* нет правки ``_AGENT`` в ``app/defaults.py`` ⇒ актор процесса агента строит
  набор прав из кода и ``email:send`` в нём не находит ⇒ ``Forbidden`` до
  открытия транзакции.

Ни один из двух отказов не открывает отправку писем, и обе ветки стоят под
узлами порознь (``test_email_draft.py``).

**Почему ``email:draft`` едет и людям.** Черновик готовит не только агент: тот,
у кого есть ``email:send``, тем более может подготовить письмо и не отправить
его. Право отдельное от ``email:send``, потому что «подготовить» и «отправить»
— разные действия с разной обратимостью: первое отменяется обратным диффом,
второе не отменяется ничем.

## Таблица

``subject`` и ``body`` объявлены ``not null``: черновик без темы или без текста
черновиком не является, а ``null`` в бессрочной записи неотличим от потерянного
текста. Потолки длины держит модель команды — ``CHECK`` на длину здесь был бы
вторым домом числа, которое уже объявлено в ``email_send.py`` и переиспользовано
``email_draft.py``.

``created_by`` — с КОМПОЗИТНЫМ внешним ключом на ``app.app_user``, в отличие от
``app.agent_policy.created_by``, где ключа нет намеренно. Разница по существу:
ревизия политики — след администратора и обязана пережить его учётку (D-15), а
черновик — доменная запись того же рода, что заметка (``public.note``
ссылается на автора композитным ключом с ревизии ``0003``). Учётки в продукте
не удаляются, а деактивируются, поэтому ключ не мешает ни одному сценарию.

**Композитные ключи ВЕЗДЕ, а не однокол`оночные.** ``(tenant_id, client_id)`` и
``(tenant_id, created_by)`` — тот же урок ревизий ``0002``/``0003``:
однокол`оночная ссылка пропустила бы черновик тенанта B по карточке тенанта A.
RLS от этого не защищает — она фильтрует выборку, а целостность проверяется
системой от имени владельца, для которого политики не действуют.

**``delete`` прикладной роли выдан, и это условие обратимости.** Откат
``REVERSIBLE``-команды применяет обратный дифф: обратное к ``INSERT`` есть
``DELETE`` (``action_revert._PRIVILEGE_OF``), и без гранта кнопка «Откатить»
отвечала бы «этого откатить нельзя» — то есть объявленная обратимость была бы
ложью. ``update`` НЕ выдан: черновик не редактируется (``06-UI-SPEC`` P6-25),
человек его отправляет как есть или отклоняет.

**Триггер аудита ``zz_audit`` обязателен, а не желателен.** Generic-откат
читает ``audit.change_log``; таблица без триггера дала бы команду, объявленную
обратимой и не откатываемую ничем — ``NOTHING_TO_REVERT`` на кнопке.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0020_email_draft"
down_revision: str | None = "0019_agent_write_rights"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0019. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Гранты прикладной роли. ``delete`` — ради обратного диффа, ``update`` не
#: выдан: черновик не редактируется.
GRANTS = "select, insert, delete"

#: Права роли ``agent``. ``email:send`` здесь НАМЕРЕННО — довод в докстроке.
AGENT_CAPABILITIES: tuple[str, ...] = ("email:draft", "email:send")

#: Право, которое получают ВСЕ роли людей. ``_MANAGER`` и выше: ролей людей три
#: (D-16), и перечислять их кодами здесь честнее, чем «все, кроме agent», —
#: последнее выдало бы право любой роли, которую заведут потом.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")
HUMAN_CAPABILITY = "email:draft"


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019`` дословно: предиката по тенанту нет
    (миграция исполняется владельцем, предмет — весь кластер),
    ``on conflict do nothing`` делает операцию повторяемой и делает законными
    оба порядка первого развёртывания — миграции до сида и сид до миграций.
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
    удаление «всех строк с таким правом» унесло бы ``email:send`` у менеджера,
    руководителя и админа — оно есть у них с ревизии ``0013``.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # --------------------------------------------------------- 1. сама таблица
    op.execute(
        """
        create table app.email_draft (
          id         uuid        not null primary key,
          tenant_id  uuid        not null references app.tenant(id),
          client_id  uuid        not null,
          subject    text        not null,
          body       text        not null,
          created_at timestamptz not null default now(),
          created_by uuid        not null,
          constraint email_draft_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint email_draft_author_same_tenant_fk
            foreign key (tenant_id, created_by) references app.app_user (tenant_id, id)
        )
        """
    )
    op.execute(
        "comment on table app.email_draft is"
        " 'Черновик письма клиенту: агент готовит, ЧЕЛОВЕК отправляет (AGENT-21)."
        " Отдельная таблица и отдельная команда, а не флаг внутри email.send:"
        " обратимость — свойство ДЕКЛАРАЦИИ команды, а не значения её поля.'"
    )
    op.execute(
        "comment on column app.email_draft.created_by is"
        " 'Кто подготовил черновик — человек или служебная учётка агента."
        " Внешний ключ ЕСТЬ, в отличие от agent_policy.created_by: черновик —"
        " доменная запись рода заметки, а не след администратора.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Уникальность per-tenant — та же форма, что у `public.contact`: без неё
    # композитная ссылка на черновик была бы невыразима, а глобальная
    # уникальность была бы каналом утечки факта существования чужой записи
    # (STACK.md §6: ошибки целостности RLS не подавляет).
    op.execute("create unique index email_draft_tenant_id_uq on app.email_draft (tenant_id, id)")
    # Черновики карточки, свежие первыми: ровно тот запрос, которым их покажет
    # экран клиента. Без индекса это проход по всем черновикам тенанта.
    op.execute(
        "create index email_draft_tenant_client_idx on app.email_draft"
        " (tenant_id, client_id, created_at desc, id desc)"
    )

    # ------------------------------------------------------- 3. RLS и гранты
    #
    # Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    # индексы → enable → force → политика → гранты.
    op.execute("alter table app.email_draft enable row level security")
    op.execute("alter table app.email_draft force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.email_draft
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {GRANTS} on app.email_draft to {APP_ROLE}")

    # --------------------------------------------------- 4. триггер аудита
    #
    # Ключ одноколоночный ⇒ `row_id` заполнится, и строки аудита останутся
    # выбираемыми по индексу. Без триггера generic-откат не нашёл бы ни одного
    # образа: команда была бы объявлена обратимой и не откатывалась бы ничем.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.email_draft
          for each row execute function audit.log_change('id')
        """
    )

    # ------------------------------------------------------------- 5. ДАННЫЕ
    for capability in AGENT_CAPABILITIES:
        _grant("agent", capability)
    for code in HUMAN_ROLE_CODES:
        _grant(code, HUMAN_CAPABILITY)


def downgrade() -> None:
    """Снять права и таблицу в обратном порядке.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет агенту право
    отправлять письма, объявляет откат существующим и им не является. Контур,
    откатанный до ``0019``, обязан стать контуром, в котором агент письма
    отправлять не может НИ ПРИ КАКОЙ политике.

    Строки журнала о подготовленных черновиках откат НЕ трогает и трогать не
    может: ``app.action_log`` бессрочен и append-only (D-15). Право снимается,
    след остаётся — это и есть правильный порядок.
    """
    for code in HUMAN_ROLE_CODES:
        _revoke(code, HUMAN_CAPABILITY)
    for capability in AGENT_CAPABILITIES:
        _revoke("agent", capability)

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.email_draft")
    op.execute(f"revoke {GRANTS} on app.email_draft from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.email_draft")
    op.execute("alter table app.email_draft no force row level security")
    op.execute("alter table app.email_draft disable row level security")
    op.execute("drop index app.email_draft_tenant_client_idx")
    op.execute("drop index app.email_draft_tenant_id_uq")
    op.execute("drop table app.email_draft")
