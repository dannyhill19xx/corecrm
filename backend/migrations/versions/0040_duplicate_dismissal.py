"""duplicate_dismissal: пара, отмеченная разной, — запись, а не флаг

Revision ID: 0040_duplicate_dismissal
Revises: 0039_client_merge
Create Date: 2026-09-27

## Номер ревизии — 0040, а не 0039

План ``10-18`` называл ``0039``; этот номер взял план ``10-17``
(``0039_client_merge``), а ``0038`` — план ``10-16``. Цепочка на диске:
``0038_import_parsing_door → 0039_client_merge → 0040_duplicate_dismissal``.
Расхождение было предсказано ``10-17`` дословно и адресовано этому плану.

## «Это разные» — ТАБЛИЦА, а не колонка и не флаг во фронтенде

``AUDIT-09`` дословно: очередь, которая никогда не пустеет, очередью не
является. Два клиента законно делят номер общего коммутатора, и без отклонения
кандидат возвращался бы навсегда. Отклонение — КОМАНДА, значит у него есть дом
в домене, аудит и откат тем же слоем, что у всего остального; фильтр во
фронтенде («скрыть строку») не аудируется, не откатывается и исчезает при
первой же смене браузера.

Колонкой на карточке это не выражается по построению: утверждение относится к
ПАРЕ, а не к одной из сторон.

## Пара НОРМАЛИЗУЕТСЯ, и нормализация живёт в ДВУХ местах разной природы

* **``least``/``greatest`` в SQL команды** — чтобы второй писатель (сид,
  будущая команда, ручная правка) получил ту же пару, не зная о правиле.
  Нормализация в Python была бы знанием ОДНОГО писателя о себе.
* **``CHECK (left_id < right_id)``** — чтобы ненормализованная строка была
  НЕВЫРАЗИМА вовсе. Без него «A и B» и «B и A» — две разные строки, и
  отклонённая пара вернулась бы в очередь при следующем проходе с другим
  порядком сторон; заметить это можно было бы только сверкой с базой руками.

``CHECK`` на строгое ``<`` заодно отвергает пару карточки с самой собой —
второго ограничения на это не заводится.

## Уникальность ЧАСТИЧНАЯ, и это следствие решения о компенсации

``duplicate_dismissal_pair_uq (tenant_id, left_id, right_id)
where revoked_at is null``: уникальна ДЕЙСТВУЮЩАЯ пара, а не пара вообще.
Полный уникальный индекс занял бы слот навсегда первой же строкой — после
отката отклонить ту же пару второй раз было бы нечем, и «Это разные»
перестало бы быть командой, которую можно повторить.

## Компенсация выбрана ЯВНО: колонка ``revoked_at``, и цена названа

План ``10-18`` оставил выбор исполнителю между двумя формами, и обе взвешены:

**Отвергнуто — хук, снимающий строку ролью-владельцем.** Компенсация исполняется
В ТОЙ ЖЕ транзакции команды ``action.revert``, то есть прикладной ролью; снять
строку владельцем означало бы ВТОРОЕ соединение под другой ролью внутри
доменной транзакции — прямое ослабление модели «приложение намеренно не
владелец» (``STACK.md §6``), и ослабление, спрятанное внутри отката.

**Принято — колонка ``revoked_at`` плюс ``update (revoked_at)`` колоночным
грантом.** Цена честная и она ДВОЙНАЯ: (1) одна лишняя колонка и одно лишнее
право; (2) строка отклонения остаётся в таблице навсегда — снятое отклонение
занимает место, и «сколько пар отклонено» отвечается предикатом, а не счётом
строк. Взамен: снятие остаётся ВНУТРИ модели прав, оно аудируется
``zz_audit``-триггером как обычная правка, и «откатить откат» работает
generic-механизмом без единого исключения — ровно та форма, которую уже носит
``client.delete`` / ``restore_client`` (план ``01-14``) и ``stage.create`` /
``stage.archive`` (план ``10-04``).

## ``delete`` НЕ выдан — и это отрицание с доводом

Дословная копия решения ``0006``/``0035``: «отсутствие права делает утверждение
свойством конструкции, а не дисциплины: команду физического удаления просто
некому исполнить». Снятие отклонения есть ОТКАТ команды, а не удаление строки:
«эти две карточки разные» — решение человека, и его история так же бессрочна,
как история любого другого действия (D-15).

``update`` сужен КОЛОНКОЙ (приём ``0030``/``0031``/``0035``/``0036``): писатель
у ``revoked_at`` ровно один — компенсация ``client.not_duplicate``. Табличный
``update`` читался бы как разрешение переписать ПАРУ, то есть подменить
утверждение человека другим утверждением.

## ``action_id`` — bigint без внешнего ключа

Форма ``app.triage_item.resolved_action_id`` (``0013``) и
``app.outbound_message.action_id`` (``0027``) дословно: журнал действий
переживает запись, которую описывает (D-15), и внешний ключ связал бы их
жизненные циклы в обратную сторону.

Колонка НЕСУЩАЯ, а не справочная: компенсация получает ``RevertTarget``, в
котором назван ``action_id``, а не строка таблицы. У одной карточки отклонений
бывает много, и без этой колонки компенсация не смогла бы найти СВОЮ строку —
пришлось бы читать ``audit.change_log`` из обработчика команды, то есть
поставить команду в зависимость от внутренней формы журнала.

## Право ``client:dismiss_duplicate`` — ВСЕМ трём ролям людей, обеими половинами

**И это ШИРЕ, чем ``client:merge``.** Состояние 5 Экрана 38 говорит прямо:
«„Объединить“ отсутствует, „Это разные“ остаётся: отметить пару неверной вправе
тот, кто её видит». Довод за различием: объединение меняет ГРАФ контура — рёбра
девяти таблиц переезжают одной командой, — и цена ошибки измеряется не одной
записью; отклонение не меняет в домене клиента НИЧЕГО, оно снимает пару с
очереди, и цена ошибки — одна строка, видимая в журнале и снимаемая откатом.
Менеджер, видящий обе карточки, обязан уметь сказать «это разные компании»:
иначе очередь копит пары, которые некому разобрать.

Первая половина — ``DEFAULT_ROLES`` в ``app/defaults.py`` (новые тенанты),
вторая — здесь (заведённые). Правка одной без другой оставляет дыру ровно с
одной стороны и НЕ краснеет на интеграционных узлах: они строят актора руками
(Pitfall 8 фазы 6).

Агент права не получает: поверхности ``agent`` у команды нет вовсе
(``surfaces = {"api"}``), и довод сильнее декоративности — агент, умеющий
объявить две карточки разными, тихо гасит очередь, которую человек больше не
увидит, а «отклонено» на экране выглядит как «дублей нет».

## Строк-данных ревизия НЕ заводит

Ревизия, вставляющая доменную строку, делает это мимо шины команд и мимо
``app.action_log`` — то есть заводит ВТОРОЙ путь записи (дословный довод
``api/documents.py:1-21`` и ``0035``). Отклонения кладёт только команда.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0040_duplicate_dismissal"
down_revision: str | None = "0039_client_merge"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0039. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Имена констрейнтов и индекса — их читают узлы и (при конфликте) команда.
PAIR_CK = "duplicate_dismissal_pair_ck"
PAIR_UQ = "duplicate_dismissal_pair_uq"
LEFT_FK = "duplicate_dismissal_left_same_tenant_fk"
RIGHT_FK = "duplicate_dismissal_right_same_tenant_fk"
AUTHOR_FK = "duplicate_dismissal_by_same_tenant_fk"

#: Гранты прикладной роли. ``delete`` не выдан — довод в докстроке.
DISMISSAL_GRANTS = "select, insert"

#: Единственная записываемая колонка и её единственный писатель. Имя команды
#: повторено ЛИТЕРАЛОМ (миграции не импортируют приложение), а владелец
#: объявления — ``app/commands/client_not_duplicate.DISMISS_COMMAND``.
REVOKE_COLUMN = "revoked_at"
DISMISS_COMMAND = "client.not_duplicate"

#: Право отклонить пару. Имя повторено литералом по тому же правилу.
DISMISS_CAPABILITY = "client:dismiss_duplicate"

#: Роли, получающие право. ВСЕ три роли людей — довод в докстроке.
ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019``–``0039`` дословно: предиката по тенанту нет
    (миграция исполняется владельцем, предмет — весь кластер),
    ``on conflict do nothing`` делает операцию повторяемой и делает законными оба
    порядка первого развёртывания — миграции до сида и сид до миграций.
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


def upgrade() -> None:
    # --------------------------------------------------------- 1. сама запись
    #
    # `action_id` — bigint БЕЗ внешнего ключа, форма `app.triage_item
    # .resolved_action_id`: журнал переживает запись, которую описывает (D-15).
    op.execute(
        f"""
        create table app.duplicate_dismissal (
          id           uuid        not null primary key,
          tenant_id    uuid        not null references app.tenant(id),
          left_id      uuid        not null,
          right_id     uuid        not null,
          dismissed_by uuid        not null,
          action_id    bigint      not null,
          revoked_at   timestamptz,
          created_at   timestamptz not null default now(),
          constraint {PAIR_CK} check (left_id < right_id),
          constraint {LEFT_FK}
            foreign key (tenant_id, left_id) references public.client (tenant_id, id),
          constraint {RIGHT_FK}
            foreign key (tenant_id, right_id) references public.client (tenant_id, id),
          constraint {AUTHOR_FK}
            foreign key (tenant_id, dismissed_by) references app.app_user (tenant_id, id)
        )
        """
    )
    op.execute(
        "comment on table app.duplicate_dismissal is"
        " 'Пара карточек, про которую человек сказал «это разные» (CLIENT-07,"
        " AUDIT-09). Таблица, а не флаг во фронтенде: утверждение относится к ПАРЕ,"
        " аудируется и откатывается тем же слоем, что всё остальное. Отдельной"
        f" механики «скрыть» не заводится. Единственный писатель — {DISMISS_COMMAND}.'"
    )
    op.execute(
        f"comment on constraint {PAIR_CK} on app.duplicate_dismissal is"
        " 'Пара нормализована: left_id строго меньше right_id. Без нормализации"
        " «A и B» и «B и A» — ДВЕ разные строки, и отклонённая пара вернулась бы в"
        " очередь при следующем проходе с другим порядком сторон. Нормализацию"
        " ДЕЛАЕТ SQL команды (least/greatest) — чтобы второй писатель получил ту же"
        " пару, не зная о правиле; этот CHECK делает ненормализованную строку"
        " невыразимой ВООБЩЕ. Строгое < заодно отвергает пару карточки с самой"
        " собой — второго ограничения на это не заводится.'"
    )
    op.execute(
        "comment on column app.duplicate_dismissal.revoked_at is"
        " 'Момент СНЯТИЯ отклонения — продуктовая компенсация команды"
        f" {DISMISS_COMMAND} (выбор записан в докстроке ревизии 0040 вместе с ценой)."
        " Строка не удаляется: delete прикладной роли не выдан, а «эти две карточки"
        " разные» — решение человека, история которого так же бессрочна, как история"
        " любого другого действия (D-15). Пусто — отклонение действует, и ровно такие"
        " строки исключают пару из очереди кандидатов.'"
    )
    op.execute(
        "comment on column app.duplicate_dismissal.action_id is"
        " 'Действие, которым пара отклонена. bigint БЕЗ внешнего ключа — форма"
        " app.triage_item.resolved_action_id (0013): журнал переживает запись, которую"
        " описывает (D-15). Колонка НЕСУЩАЯ: компенсация получает RevertTarget, в"
        " котором назван action_id, а не строка таблицы, и без неё она не нашла бы"
        " СВОЮ строку среди отклонений той же карточки.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # Уникальность ЧАСТИЧНАЯ: уникальна ДЕЙСТВУЮЩАЯ пара. Полный индекс занял бы
    # слот навсегда первой же строкой — после отката отклонить ту же пару второй
    # раз было бы нечем.
    op.execute(
        f"create unique index {PAIR_UQ} on app.duplicate_dismissal"
        f" (tenant_id, left_id, right_id) where {REVOKE_COLUMN} is null"
    )
    # Очередь кандидатов спрашивает «отклонена ли пара» по обеим сторонам
    # одновременно, но ВСЕГДА в нормализованном виде — то есть тем же ключом,
    # что у уникального индекса. Второго индекса под чтение не заводится:
    # частичный уникальный индекс покрывает предикат очереди целиком.

    # -------------------------------------------------------- 3. RLS и гранты
    #
    # Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    # индексы → enable → force → политика → гранты → триггер.
    op.execute("alter table app.duplicate_dismissal enable row level security")
    op.execute("alter table app.duplicate_dismissal force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.duplicate_dismissal
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {DISMISSAL_GRANTS} on app.duplicate_dismissal to {APP_ROLE}")
    op.execute(f"grant update ({REVOKE_COLUMN}) on app.duplicate_dismissal to {APP_ROLE}")

    # ----------------------------------------------------- 4. триггер аудита
    #
    # Ключ одноколоночный ⇒ `row_id` заполнится, и строки аудита останутся
    # выбираемыми по индексу `change_log_tenant_row_idx`. Без триггера снятие
    # отклонения не имело бы before-образа, и «откатить откат» не существовало
    # бы как операция.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.duplicate_dismissal
          for each row execute function audit.log_change('id')
        """
    )

    # ------------------------------------------------------------- 5. ДАННЫЕ
    for code in ROLE_CODES:
        _grant(code, DISMISS_CAPABILITY)


def downgrade() -> None:
    """Снять право, триггер, гранты, политику и таблицу — в обратном порядке.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет право или таблицу,
    объявляет откат существующим и им не является. Контур, откатанный до
    ``0039``, обязан стать контуром, в котором отклонения пары не существует
    вовсе.

    Строки ``app.action_log`` о состоявшихся отклонениях откат НЕ трогает и
    трогать не может: журнал бессрочен и append-only (D-15). Схема уходит, след
    остаётся — и это верно, а не досадно: человек действительно сказал «это
    разные».
    """
    for code in ROLE_CODES:
        _revoke(code, DISMISS_CAPABILITY)

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.duplicate_dismissal")
    op.execute(f"revoke update ({REVOKE_COLUMN}) on app.duplicate_dismissal from {APP_ROLE}")
    op.execute(f"revoke {DISMISSAL_GRANTS} on app.duplicate_dismissal from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.duplicate_dismissal")
    op.execute("alter table app.duplicate_dismissal no force row level security")
    op.execute("alter table app.duplicate_dismissal disable row level security")
    op.execute(f"drop index app.{PAIR_UQ}")
    op.execute("drop table app.duplicate_dismissal")
