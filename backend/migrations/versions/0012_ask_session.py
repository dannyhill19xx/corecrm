"""ask_session: диалог живёт в БД, виден только автору и не аудируется

Revision ID: 0012_ask_session
Revises: 0011_index_skipped
Create Date: 2026-08-11

Две таблицы вне домена — сессия диалога и её ходы. Ревизия закрывает четыре
решения владельца разом, и каждое из них отличает эти таблицы от всех остальных
таблиц фазы; ниже они названы поимённо, чтобы отличия не читались как недосмотр.

**Номер ревизии — ``0012``, а не ``0011``, и это не опечатка плана.** План
``02-15`` объявлял ``0011_ask_session`` на ``0010_embed_cache``; пока он ждал
своей волны, план ``02-13`` занял слот ревизией ``0011_index_skipped`` (``D-10``
потребовал колонки, которой не было). Оставить прежний номер значило бы получить
ДВЕ головы Alembic — то есть схему, которая применяется двумя способами и
расходится молча. 02-13 назвал эту коллизию поимённо в своём SUMMARY заранее.

* **История диалога принадлежит СЕРВЕРУ (D-39).** Окно прошлых ходов читается
  отсюда, а не принимается запросом. Отправка истории с фронта была бы готовым
  каналом подмены промпта: клиент подсунул бы выдуманный «прошлый ответ», модель
  приняла бы его за свой, и в аудите этого не было бы видно вовсе — команд
  диалог не порождает.

* **Одна активная сессия на пару «пользователь, клиент» (D-42).** Уникальность
  ``(tenant_id, user_id, client_id)``. Кнопка «+ Новый диалог» СТИРАЕТ прежнюю
  сессию вместе с историей, поэтому у обеих таблиц выдан ``delete`` — отличие от
  всех остальных таблиц фазы, где его нет намеренно. Накопления диалогов нет:
  черновик не превращается в архив оттого, что его не удалили.

* **Аудита нет, и это решение (D-43).** Ни ``zz_audit``, ни before-образов, ни
  отката — ровно как у ``app.session`` (ревизия ``0002``). Вопрос сотрудника не
  является ни доменной записью, ни действием над ней: откатывать в нём нечего, а
  бессрочный журнал рос бы на каждый заданный вопрос. Обе таблицы записаны в
  ``NOT_AUDITED`` в ``tests/boundary/test_db_guards.py`` С ПРИЧИНОЙ — запись без
  причины неотличима от забытой таблицы.

* **Видимость — по АВТОРУ, а не по дереву подчинения (D-44).** Политика несёт
  тенант-предикат И ``user_id = current_setting('app.actor_id')``. Политики
  ``visibility`` (ревизия ``0005``, RESTRICTIVE, шесть доменных таблиц) здесь НЕТ
  и быть не должно: вопросы — это поведение сотрудника, а не данные клиента, и
  распространить на них D-17 значило бы сделать наблюдение за человеком побочным
  эффектом модели доступа к данным. Руководитель видит карточки подчинённого; его
  черновики — нет. Поэтому же таблицы не входят в ``VISIBILITY_TABLES``: у них
  своя политика, а не забытая чужая.

**``user_id`` продублирован в ``ask_turn`` намеренно, и расходиться ему нечем.**
Предикат политики обязан вычисляться по САМОЙ строке: политика, читающая
``app.ask_session`` подзапросом, читала бы её под ЕЁ политикой, и семантика
отказа стала бы зависеть от порядка применения двух политик — ровно тот класс
неочевидности, из-за которого ``app.can_see`` объявлена НЕ ``SECURITY DEFINER``.
Согласие держит не дисциплина писателя, а внешний ключ: он составной,
``(tenant_id, user_id, session_id) -> app.ask_session (tenant_id, user_id, id)``,
поэтому ход с чужим автором физически не вставляется.

**``on delete cascade`` на этом ключе — исполнение D-42 одним оператором.**
Стирание сессии обязано быть атомарным: удалив сессию и не удалив ходы, мы
получили бы историю без владельца, невидимую ни одной политике и не удаляемую
ничем. Каскад выполняется системой, поэтому явный ``delete`` на ``ask_turn``
всё равно выдан — путь под RLS обязан существовать, а не подменяться механизмом,
который политику не спрашивает.

**Ссылка на ``app.tenant`` прямая — по той же причине, что у ``app.embed_cache``
(ревизия ``0010``): без неё удаление тенанта оставило бы жить его диалоги.**
Следствие, о котором нельзя забыть: ``corecrm.seed.loader`` сверяет свой порядок
уборки с ``pg_constraint``, и обе таблицы дописаны туда же этим планом.

**Ссылки на ``public.client`` НЕТ, и это тоже решение.** Диалог живёт ВНЕ домена;
внешний ключ на доменную таблицу связал бы жизнь личного черновика с жизненным
циклом карточки. Практического сиротства он не создаёт: ``client.delete``
архивирует карточку (``archived_at``), а не удаляет строку.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0012_ask_session"
down_revision: str | None = "0011_index_skipped"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001-0011. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
#: ``nullif(..., '')`` обязателен — после COMMIT кастомный GUC читается ПУСТОЙ
#: СТРОКОЙ, а ``''::uuid`` это ошибка, а не NULL.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Тот же приём для актора. GUC ставится единственным местом проекта —
#: ``adapters/db/uow.py`` — вместе с тенантом, той же транзакционной формой
#: ``set_config(..., true)``.
ACTOR_GUC = "nullif(current_setting('app.actor_id', true), '')::uuid"


def _author_policy(table: str) -> None:
    """Тенант И автор, ``USING`` и ``WITH CHECK``, плюс ``FORCE``.

    ``USING`` в одиночку не покрывает INSERT: без ``WITH CHECK`` приложение
    записало бы строку от чужого имени и тут же перестало её видеть — то есть
    завело бы диалог, которого для него не существует, а для соседа существует.
    """
    op.execute(f"alter table {table} enable row level security")
    op.execute(f"alter table {table} force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on {table}
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC} and user_id = {ACTOR_GUC})
          with check (tenant_id = {TENANT_GUC} and user_id = {ACTOR_GUC})
        """
    )


def upgrade() -> None:
    # ---------------------------------------------------------- ask_session
    op.execute(
        """
        create table app.ask_session (
          id         uuid        not null primary key,
          tenant_id  uuid        not null references app.tenant(id),
          user_id    uuid        not null,
          client_id  uuid        not null,
          created_at timestamptz not null default now(),
          foreign key (tenant_id, user_id) references app.app_user (tenant_id, id)
        )
        """
    )
    # D-42: одна активная сессия на пару. Уникальность per-tenant, как у всех
    # ключей проекта: глобальная была бы каналом утечки факта существования.
    op.execute(
        "create unique index ask_session_owner_client_uq"
        " on app.ask_session (tenant_id, user_id, client_id)"
    )
    # Цель составного внешнего ключа из `ask_turn`. Формально избыточен
    # относительно первичного ключа, по существу — нет: без него автор хода
    # нечем связать с автором сессии, и продублированный `user_id` стал бы
    # вторым мнением вместо копии.
    op.execute(
        "create unique index ask_session_owner_id_uq on app.ask_session (tenant_id, user_id, id)"
    )
    _author_policy("app.ask_session")
    # DELETE выдан — в отличие от `app.session`, где он не выдан намеренно.
    # Разница содержательная: сессия ВХОДА это след «кто и когда входил», её не
    # стирают; сессия ДИАЛОГА это черновик, и «+ Новый диалог» обязан стирать
    # его вместе с историей (D-42).
    op.execute(f"grant select, insert, delete on app.ask_session to {APP_ROLE}")
    op.execute(
        "comment on table app.ask_session is"
        " 'D-39/D-42/D-44: диалог ASK вне домена. Одна активная сессия на"
        " (тенант, пользователь, клиент); видна только автору; не аудируется"
        " (D-43) и стирается насовсем.'"
    )

    # ------------------------------------------------------------- ask_turn
    op.execute(
        """
        create table app.ask_turn (
          id         uuid        not null primary key,
          tenant_id  uuid        not null,
          user_id    uuid        not null,
          session_id uuid        not null,
          ord        int         not null check (ord >= 0),
          question   text        not null check (length(btrim(question)) > 0),
          answer     text,
          created_at timestamptz not null default now(),
          foreign key (tenant_id, user_id, session_id)
            references app.ask_session (tenant_id, user_id, id) on delete cascade,
          constraint ask_turn_ord_uq unique (tenant_id, session_id, ord)
        )
        """
    )
    # Чтение окна ходов идёт «последние N по убыванию `ord`» на каждый вопрос,
    # то есть на горячем пути. Индекс покрывает ровно эту форму.
    op.execute("create index ask_turn_session_ord_idx on app.ask_turn (tenant_id, session_id, ord)")
    _author_policy("app.ask_turn")
    # UPDATE выдан: ответ дописывается в тот же ход, что и вопрос. Порядок
    # именно такой, а не «записать пару после генерации»: вопрос обязан лечь в
    # историю ДО того, как модель ответит, иначе оборванный поток стирает и
    # сам вопрос, и человек не понимает, что он спрашивал.
    op.execute(f"grant select, insert, update, delete on app.ask_turn to {APP_ROLE}")
    op.execute(
        "comment on table app.ask_turn is"
        " 'D-39/D-45: ход диалога — вопрос и ответ. В public.history_event не"
        " попадает: запись в общую ленту сделала бы личный черновик общим.'"
    )


def downgrade() -> None:
    """Снять всё, что создал upgrade(), в обратном порядке.

    Пишется руками: автогенерации в проекте нет и не будет — она не видит ни
    политик, ни грантов, ни комментариев и предложила бы их удалить. Комментарии
    уезжают вместе с таблицами, отдельного снятия им не нужно.
    """
    op.execute(f"revoke select, insert, update, delete on app.ask_turn from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.ask_turn")
    op.execute("alter table app.ask_turn no force row level security")
    op.execute("alter table app.ask_turn disable row level security")
    op.execute("drop index app.ask_turn_session_ord_idx")
    op.execute("drop table app.ask_turn")

    op.execute(f"revoke select, insert, delete on app.ask_session from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.ask_session")
    op.execute("alter table app.ask_session no force row level security")
    op.execute("alter table app.ask_session disable row level security")
    op.execute("drop index app.ask_session_owner_id_uq")
    op.execute("drop index app.ask_session_owner_client_uq")
    op.execute("drop table app.ask_session")
