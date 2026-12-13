"""spans_scope: скоуп фрагмента — клиент, и чужой фрагмент по ссылке не резолвится

Revision ID: 0008_spans_scope
Revises: 0007_archived_tax_id
Create Date: 2026-08-10

Две правки, приехавшие вместе не по удобству: обе трогают ``public.content_span``,
и второй раз брать эту таблицу миграцией дороже, чем один.

**Первая — D-06: ключ скоупа означает КЛИЕНТА.** ``content_span.person_id``
становится ``subject_id``, ``app.index_state.scope_kind`` принимает ``'client'``
вместо ``'person'``. Core Value сформулирован как «вопрос о клиенте», клиент по
D-06 фазы 1 — компания, а не контактное лицо. Сегодня в эти колонки пишет только
сид, цена правки ноль; в фазе 3 рядом появятся настоящие ``contact``/``identity``,
и путаница станет дорогой.

Смысл колонки при этом СУЖАЕТСЯ, и это доделано до конца, а не оставлено на
полпути: сид клал в ``person_id`` идентификатор КОНТАКТА, поэтому одного
переименования мало — ревизия бэкфиллит уже загруженные строки клиентом их
источника (``interaction.client_id`` / ``note.client_id`` по ``source_id``).
Оставить контакт было нельзя: политика ниже спрашивает
``app.can_see('client', subject_id, …)``, и на контактном идентификаторе она
молча отказала бы всем — то есть спаны сида стали бы невидимы по причине,
которую никто не объявлял.

**Вторая — ACCESS-05: RESTRICTIVE-политика видимости на фрагментах.** До этой
ревизии ``content_span`` закрыт ТОЛЬКО тенант-политикой: RESTRICTIVE ``visibility``
ревизии ``0005`` объявлена на пяти таблицах, спанов среди них нет — они были
пусты в фазе 1 и в список не попали. Ссылка ``?span=<uuid>`` на фрагмент чужого
клиента — оракул существования (``02-RESEARCH`` § Pitfall 6). Таблиц видимости
становится ШЕСТЬ, и гейт ``test_db_guards.py`` это утверждает точным множеством.

Половин у этой защиты две, и они независимы намеренно. Запрос ленты
(план ``02-07``) разрешает фрагмент только через соединение с ``history_event``,
уже прошедшей политику, — то есть работает и без этой ревизии. Политика здесь —
второй рубеж: она закрывает ЛЮБОГО будущего потребителя ``content_span``, включая
того, кто про соединение с лентой не знает (индексатор фазы 2, приёмник почты
фазы 3). Ни одна из половин не делает вторую лишней.

**Что НЕ трогается, и это требование, а не пропуск:**

* уникальности по ``(source_id, ord)`` по-прежнему нет — новая версия чанкера
  кладёт строки РЯДОМ со старыми (D-05), и уникальный индекс расстрелял бы все
  ранее выданные ссылки на цитаты;
* ``update`` на ``public.content_span`` по-прежнему не выдан — спан append-only,
  и правка текста фрагмента означала бы, что выданная цитата задним числом стала
  другой.

**Известное ограничение обратной операции, записанное заранее.** ``downgrade``
возвращает имя колонки, имя индекса и прежние значения ``scope_kind``, но НЕ
возвращает в ``subject_id`` контактные идентификаторы: связь «фрагмент → контакт»
после бэкфилла в базе не хранится нигде, восстанавливать её не из чего. Колонка
вернётся под именем ``person_id`` со значением клиента. Это свойство самой
операции (сужение смысла колонки необратимо), а не дефект ревизии; в прогоне
``test_downgrade_upgrade_roundtrip`` условие ненаблюдаемо — тест сверяет форму
схемы, а доменные строки убирает за собой.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008_spans_scope"
down_revision: str | None = "0007_archived_tax_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Имя RESTRICTIVE-политики видимости. То же, что у пяти таблиц ревизии ``0005``:
#: гейт считает ``polpermissive = false`` по этому имени и требует точного
#: множества таблиц, поэтому второе имя означало бы политику, которую гейт не
#: видит вовсе.
VISIBILITY_POLICY = "visibility"

#: Пустой UUID скоупа тенанта — та же константа, что в ревизии ``0003``.
NIL_UUID = "'00000000-0000-0000-0000-000000000000'::uuid"

#: Имя индекса до и после. Имя объекта, врущее про содержимое, — тот же дефект,
#: что второе объявление константы: индекс по ``subject_id``, называющийся
#: ``…_person_idx``, переживёт эту ревизию и будет вводить в заблуждение ровно до
#: того дня, когда по нему начнут искать контактное лицо.
OLD_INDEX = "content_span_tenant_person_idx"
NEW_INDEX = "content_span_tenant_subject_idx"


def _responsible_of(table: str, client_column: str) -> str:
    """Ответственный за клиента строки — скалярным подзапросом.

    **Форма дословно повторяет ``0005_visibility._responsible_of``, и повтор
    здесь вынужденный, а не небрежность.** Модули ревизий alembic не образуют
    пакета и называются с цифры, поэтому импортировать одну ревизию из другой
    можно только через ``importlib`` по строковому имени — то есть привязать
    работоспособность этой ревизии к имени файла соседней. Ревизии в этом
    проекте самодостаточны по той же причине, по которой ``0006`` объявляет свои
    ``APP_ROLE`` и ``TENANT_GUC`` заново.

    Расхождение форм между таблицами и есть тот способ, которым RLS протекает,
    поэтому оно закрыто не соглашением, а узлом: гейт требует, чтобы у КАЖДОЙ из
    шести политик предикат звал ``app.can_see``.

    Подзапрос читает ``public.client`` под её собственными политиками: невидимый
    клиент даёт NULL, и ``can_see`` отвечает «нет» по обеим веткам.
    """
    return (
        f"(select c.responsible_user_id from public.client c"
        f"  where c.tenant_id = {table}.tenant_id and c.id = {table}.{client_column})"
    )


#: Предикат видимости фрагмента. Скоуп — клиент, и берётся он из той самой
#: колонки, которую эта ревизия переименовала: спан виден ровно тем, кому видна
#: карточка, на которой он лежит.
SPAN_VISIBILITY = (
    "app.can_see('client', content_span.subject_id,"
    f" {_responsible_of('content_span', 'subject_id')})"
)


#: Колонки, чьи CHECK'и принадлежат этой ревизии. Отбор идёт по НИМ.
SCOPE_COLUMNS = "'scope_kind','scope_id'"


def _drop_scope_checks() -> None:
    """Снять оба CHECK'а ``app.index_state``, стоящих на колонках скоупа.

    Имена ищутся в каталоге, а не выписываются: ``scope_kind in (…)`` объявлен в
    ревизии ``0003`` встроенным, то есть его имя сгенерировал PostgreSQL, и
    приколачивать миграцию к автогенерированному имени значило бы сделать её
    хрупкой к переименованию, которое к делу не относится (тот же приём, что в
    ``0005`` для композитного внешнего ключа).

    Снять их обязательно: на живых констрейнтах ``update … set scope_kind = …``
    не пройдёт (``02-RESEARCH`` § Pitfall 7).

    **Ищется РОЛЬ констрейнта, а не текст его определения, и это правка WR-08.**
    Прежняя редакция отбирала CHECK'и по ``pg_get_constraintdef(oid) like
    '%<скоуп>%'`` — то есть подстрокой в тексте определения. Подстрока в тексте
    определения ловит и чужое, и в этой таблице уже есть имя, которое под неё
    подходит: колонка ``skipped_without_client`` ревизии ``0011``. Первый же
    естественный ``check (skipped_without_client >= 0)`` был бы снесён откатом
    этой ревизии молча — а ревизия несёт RESTRICTIVE-политику видимости
    ``content_span``, то есть границу ``ACCESS-05``.

    Сегодня выстрела нет только потому, что ревизия ``0011`` не поставила CHECK
    на свою колонку, а её ``downgrade`` отрабатывает раньше ``0008`` в обычной
    цепочке. Обе половины этой защиты случайны, и держаться на них нельзя.

    Отбор соединением ``pg_constraint`` с ``pg_attribute`` по ``conkey`` не
    зависит ни от текста определения, ни от текущего значения скоупа — поэтому
    параметра у функции больше нет: искать надо колонки, а не слово. CHECK на
    ``audience`` (тоже встроенный и тоже с автогенерированным именем) под отбор
    не попадает, и это видно из запроса, а не из осторожности.
    """
    op.execute(
        f"""
        do $$
        declare
          v_name text;
        begin
          for v_name in
            select con.conname
              from pg_constraint con
             where con.conrelid = 'app.index_state'::regclass
               and con.contype = 'c'
               and exists (
                 select 1
                   from pg_attribute att
                  where att.attrelid = con.conrelid
                    and att.attnum = any(con.conkey)
                    and att.attname in ({SCOPE_COLUMNS})
               )
          loop
            execute format('alter table app.index_state drop constraint %I', v_name);
          end loop;
        end $$
        """
    )


def _add_scope_checks(scope: str) -> None:
    """Поставить оба CHECK'а обратно, назвав скоуп записи ``scope``.

    Имена задаются явно в обе стороны: ревизия, оставляющая после себя
    автогенерированное имя, делает следующее снятие таким же поиском по каталогу.
    """
    op.execute(
        "alter table app.index_state add constraint index_state_scope_kind_check"
        f" check (scope_kind in ('tenant','{scope}'))"
    )
    op.execute(
        "alter table app.index_state add constraint index_state_scope_id_matches_kind"
        " check ("
        f"  (scope_kind = 'tenant' and scope_id = {NIL_UUID})"
        f"  or (scope_kind = '{scope}' and scope_id <> {NIL_UUID}))"
    )


def upgrade() -> None:
    # ------------------------------------------------- D-06: ключ скоупа
    op.execute("alter table public.content_span rename column person_id to subject_id")
    op.execute(f"drop index public.{OLD_INDEX}")
    op.execute(
        f"create index {NEW_INDEX} on public.content_span (tenant_id, subject_id, record_class)"
    )

    # Бэкфилл: субъект скоупа — клиент источника, а не контактное лицо. Два
    # отдельных UPDATE, а не один с coalesce: у фрагмента ровно один источник, и
    # запрос, допускающий обоих, скрыл бы строку, у которой источника нет вовсе.
    op.execute(
        """
        update public.content_span s
           set subject_id = i.client_id
          from public.interaction i
         where i.tenant_id = s.tenant_id and i.id = s.source_id
        """
    )
    op.execute(
        """
        update public.content_span s
           set subject_id = n.client_id
          from public.note n
         where n.tenant_id = s.tenant_id and n.id = s.source_id
        """
    )

    # В фазе 1 `app.index_state` не заполняется ни одной строкой, поэтому UPDATE
    # затрагивает ноль строк — а вот констрейнты снять и поставить придётся.
    _drop_scope_checks()
    op.execute("update app.index_state set scope_kind = 'client' where scope_kind = 'person'")
    _add_scope_checks("client")

    # -------------------------------------- ACCESS-05: шестая таблица видимости
    op.execute(
        f"""
        create policy {VISIBILITY_POLICY} on public.content_span
          as restrictive for all to {APP_ROLE}
          using      ({SPAN_VISIBILITY})
          with check ({SPAN_VISIBILITY})
        """
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни триггеров и предложила бы их удалить. Ограничение
    обратной операции названо в докстроке ревизии: контактные идентификаторы в
    колонку не возвращаются, восстанавливать их не из чего.
    """
    op.execute(f"drop policy {VISIBILITY_POLICY} on public.content_span")

    _drop_scope_checks()
    op.execute("update app.index_state set scope_kind = 'person' where scope_kind = 'client'")
    _add_scope_checks("person")

    op.execute(f"drop index public.{NEW_INDEX}")
    op.execute("alter table public.content_span rename column subject_id to person_id")
    op.execute(
        f"create index {OLD_INDEX} on public.content_span (tenant_id, person_id, record_class)"
    )
