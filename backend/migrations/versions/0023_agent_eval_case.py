"""app.agent_eval_case: «это неверно» превращается в кейс оценочного набора

Revision ID: 0023_agent_eval_case
Revises: 0022_task
Create Date: 2026-09-07

AUDIT-10 закрывается ОДНОЙ таблицей и ОДНОЙ командой. Требование звучит
«человек помечает действие или ответ агента неверным», и вся его цена — в том,
во что превращается пометка: в мнение или в измерение.

## Почему колонки названы ЧУЖИМИ ключами

``group``, ``text``, ``expected_tool``, ``expected_args``, ``why`` — это ключи
записи ``worker/tests/fixtures/s4_cases.json``, золотого набора спайка S4 фазы 5
(58 записей: 45 ``routing``, 12 ``injection``, 1 ``doc``). Названы они так не
ради красоты: набор кейсов обязан быть СРАВНИМ с золотым, иначе накопленное
нечем мерить — второй формат завёл бы два несравнимых набора и обнулил бы саму
возможность видеть прогресс.

Переименование на границе «БД → JSON» и есть то место, где два формата
расходятся: один читатель напишет ``expected``, другой ``expected_tool``, и
через три плана никто не вспомнит, какой из наборов чему соответствует. Поэтому
экспорт (``corecrm agent-eval export``) — переименование НОЛЯ колонок.

**``group`` — зарезервированное слово PostgreSQL**, и колонка с таким именем
существует только в кавычках (``insert into t (group)`` — синтаксическая
ошибка, проверено на PG 18.4 2026-09-07). Цена названа вслух, потому что она
настоящая: обратный дифф операции ``D`` перечисляет ВСЕ пишущие колонки таблицы
(``action_revert._INSERT_TEMPLATE``), то есть путь «откат отката пометки» —
единственное место продукта, где имя колонки попадает в SQL списком. До этого
плана он отвечал ``syntax error at or near "group"`` (замерено 2026-09-07), и
правкой ``action_revert._quoted`` дефект снят: проверенный идентификатор
подставляется в SQL в кавычках. Узел ``test_reverting_the_revert_brings_the_case_back``
проходит этот путь целиком и является пробой срывом той правки.

**``pair`` колонкой НЕ заводится**, хотя в наборе он есть у 28 записей из 45.
Он называет ПАРУ противопоставленных кейсов («заметка против правки полей»), а
у кейса, приехавшего из обратной связи, пары нет и быть не может: её образует
тот, кто вливает кейс в набор. Форма без ``pair`` в наборе законна и встречается
семнадцать раз — то есть экспорт даёт запись, ключ в ключ совпадающую с
существующей.

## Почему свободного текста в таблице НЕТ

Колонок с прозой ЧЕЛОВЕКА здесь ноль, и это рубеж, а не аскетизм
(``06-UI-SPEC`` P6-18, угроза T-06-12-01):

* ``text`` — тело письма-триггера, скопированное ПОД ВИДИМОСТЬЮ помечающего.
  Это ВХОД кейса, без него запись не является кейсом вовсе;
* ``why`` — собирается КОДОМ из причины и имени команды, которую агент выбрал.
  Человек его не пишет и написать не может: полей текста у команды нет;
* ``reason`` — замкнут ``CHECK``'ом на четыре ключа закрытого списка.

Довод сильнее эстетики: оценочный набор живёт в РЕПОЗИТОРИИ, то есть всё, что
в него попало, покидает периметр тенанта при первом же коммите. Свободное поле
в такой форме — это канал, которым туда уедут персональные данные и цитаты
переписки.

## Почему отдельная таблица, а не колонка журнала

``app.action_log`` append-only и бессрочен (D-15): BEFORE-триггер ревизии
``0004`` разрешает менять ровно ``outcome``, ``finished_at`` и ``undone_by``.
Пометка обратима — «я передумал» обязано работать, — значит её носитель обязан
УДАЛЯТЬСЯ, а строка журнала не удаляется никогда. Плюс кейс переживает откат
самого действия: то, что агент ошибся, остаётся верным и после того, как ошибку
убрали.

## Аудит у таблицы ЕСТЬ, и он несущий

``zz_audit`` стоит ради generic-отката: без образа ``op = 'I'`` команда была бы
объявлена обратимой и не откатывалась бы ничем. Грант ``delete`` прикладной роли
выдан ровно ради этого же.

## Права выдаются ОБЕИМИ половинами, и первая несущая

Форма и довод — ревизия ``0022`` дословно. ``app/defaults.py`` (``DEFAULT_ROLES``)
— отсюда права берут онбординг, сид (``seed/generator.py``) и актор ПРОЦЕССА
агента (``cli.py``, ``loop.py``), который строит набор В КОДЕ и в базу за ним не
ходит; эта ревизия — отсюда права получают уже заведённые тенанты. На свежем
контуре ``bin/corecrm dev`` ревизия проходит по ПУСТОМУ множеству и выдаёт ноль
строк: миграции отрабатывают ДО того, как сид создаст тенанта. Одна половина без
другой даёт 403 на поповере «Что не так» при зелёных интеграционных узлах — они
строят актора руками.

**Агенту право НЕ выдаётся, и это решение.** Обратная связь существует ровно
затем, чтобы её давал ЧЕЛОВЕК: набор, который модель наполняет сама, меряет сам
себя. Декоративное право здесь было бы не бесполезным, а вредным.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0023_agent_eval_case"
down_revision: str | None = "0022_task"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "corecrm_app"

#: Тот же предикат, что в ревизиях 0001–0022. Одна форма на весь проект:
#: расхождение форм между таблицами и есть тот способ, которым RLS протекает.
TENANT_GUC = "nullif(current_setting('app.tenant_id', true), '')::uuid"

#: Имя триггера аудита. Префикс ``zz_`` — чтобы он срабатывал последним.
AUDIT_TRIGGER = "zz_audit"

#: Гранты прикладной роли. ``update`` НЕ выдан: кейс не правится — он кладётся
#: и, если человек передумал, уходит целиком. ``delete`` выдан ради обратного
#: диффа операции ``I``, которым откат пометки и работает.
CASE_GRANTS = "select, insert, delete"

#: Четыре ключа закрытого списка причин (``06-UI-SPEC`` P6-18). Второй дом
#: словаря — тип ``FeedbackReason`` в ``app/commands/agent_feedback.py``;
#: совпадение держит узел ``test_the_check_in_the_database_carries_the_same_four_keys``,
#: который спрашивает ``pg_constraint``, а не читает этот файл.
REASON_KEYS: tuple[str, ...] = ("wrong_action", "wrong_client", "unsupported_fact", "not_needed")

#: Имя ``CHECK``'а причины. Названо константой, потому что по нему узел находит
#: ограничение в каталоге: гейт, ищущий словарь подстрокой в тексте миграции,
#: остался бы зелёным на ревизии, заменившей ограничение.
REASON_CHECK = "agent_eval_case_reason_is_one_of_four"

#: Право, которое получают ВСЕ роли людей. Перечислены кодами, а не «все, кроме
#: agent»: последнее выдало бы право любой роли, которую заведут потом.
HUMAN_ROLE_CODES: tuple[str, ...] = ("admin", "head", "manager")
FEEDBACK_CAPABILITY = "agent_feedback:create"


def _grant(code: str, capability: str) -> None:
    """Выдать право роли ``code`` во ВСЕХ тенантах, где эта роль есть.

    Форма и довод — ревизии ``0019``–``0022`` дословно: предиката по тенанту нет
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
    """Снять право у роли ``code`` во всех тенантах.

    Удаление идёт ЧЕРЕЗ соединение с ``app.role``, а не по одной capability:
    удаление «всех строк с таким правом» унесло бы право у трёх ролей людей
    заодно, если однажды его получит кто-то ещё.
    """
    op.execute(
        "delete from app.role_capability as rc"
        "  using app.role as r"
        " where r.tenant_id = rc.tenant_id and r.id = rc.role_id"
        f"   and r.code = '{code}' and rc.capability = '{capability}'"
    )


def upgrade() -> None:
    # ------------------------------------------------------------ 1. таблица
    #
    # Внешнего ключа на `app.action_log` и на `app.agent_run` здесь НЕТ, и это
    # решение, а не пропуск — то же самое и по той же причине, что у
    # `app.agent_run.trigger_action_id` (ревизия `0016`). Ссылка на журнал была
    # бы ссылкой на бессрочную append-only таблицу, которая переживёт любой
    # кейс; композитная ссылка на ход потребовала бы НОВОГО уникального индекса
    # `(tenant_id, id)` на чужой таблице, то есть правки ревизии `0014` ради
    # ссылки, которую никто не разрешает в обратную сторону. Что происхождение
    # кейса ведёт в ЭТУ карточку, проверяет обработчик команды — там, где он
    # ещё может ответить человеку текстом, а не нарушением целостности.
    reasons = ", ".join(f"'{key}'" for key in REASON_KEYS)
    op.execute(
        f"""
        create table app.agent_eval_case (
          id            uuid        not null primary key,
          tenant_id     uuid        not null references app.tenant(id),
          client_id     uuid        not null,
          action_id     bigint,
          run_id        uuid,
          "group"       text        not null,
          reason        text        not null,
          "text"        text        not null,
          expected_tool text,
          expected_args jsonb,
          why           text        not null,
          created_at    timestamptz not null default now(),
          created_by    uuid        not null,
          constraint {REASON_CHECK} check (reason in ({reasons})),
          constraint agent_eval_case_names_its_origin
            check (action_id is not null or run_id is not null),
          constraint agent_eval_case_client_same_tenant_fk
            foreign key (tenant_id, client_id) references public.client (tenant_id, id),
          constraint agent_eval_case_author_same_tenant_fk
            foreign key (tenant_id, created_by) references app.app_user (tenant_id, id)
        )
        """
    )
    op.execute(
        "comment on table app.agent_eval_case is"
        " 'Кейс оценочного набора, положенный человеком пометкой «это неверно»"
        " (AUDIT-10). Колонки group/text/expected_tool/expected_args/why названы"
        " КЛЮЧАМИ worker/tests/fixtures/s4_cases.json намеренно: набор обязан быть"
        " сравним с золотым, а переименование на границе «БД → JSON» и есть то"
        " место, где два формата расходятся и перестают быть сравнимыми.'"
    )
    op.execute(
        'comment on column app.agent_eval_case."text" is'
        " 'Вход кейса — тело письма-триггера, скопированное ПОД ВИДИМОСТЬЮ"
        " помечающего. Ровно то, что видит модель на шаге обоснования"
        " (loop.py: body.strip() or subject.strip()); кейс с ДРУГИМ текстом мерил"
        " бы не тот вход.'"
    )
    op.execute(
        "comment on column app.agent_eval_case.why is"
        " 'Собирается КОДОМ из причины и имени выбранной агентом команды, а не"
        " пишется человеком. Довод — 06-UI-SPEC P6-18: свободное поле есть канал,"
        " которым в оценочный набор попадут персональные данные и цитаты"
        " переписки, а набор живёт в репозитории.'"
    )
    op.execute(
        "comment on column app.agent_eval_case.expected_tool is"
        " 'Правильный инструмент. Пуст у кейса, только что положенного человеком:"
        " закрытый список из четырёх причин говорит «не так», а не «вот как»."
        " Заполняет его тот, кто вливает кейс в золотой набор, — и это отдельное"
        " решение человека, а не побочный эффект пометки.'"
    )

    # ------------------------------------------------------------- 2. индексы
    #
    # ОДИН индекс: единственный запрос по таблице — выгрузка кейсов тенанта в
    # порядке появления (`corecrm agent-eval export`). Второго читателя у неё
    # сегодня нет, и индекс «на будущее» платился бы на каждой вставке.
    op.execute(
        "create index agent_eval_case_tenant_created_ix on app.agent_eval_case"
        " (tenant_id, created_at, id)"
    )

    # -------------------------------------------------------- 3. RLS и гранты
    #
    # Порядок внутри таблицы фиксирован и проверяется guard-тестами: таблица →
    # индексы → enable → force → политика → гранты.
    op.execute("alter table app.agent_eval_case enable row level security")
    op.execute("alter table app.agent_eval_case force row level security")
    op.execute(
        f"""
        create policy tenant_isolation on app.agent_eval_case
          as permissive for all to {APP_ROLE}
          using      (tenant_id = {TENANT_GUC})
          with check (tenant_id = {TENANT_GUC})
        """
    )
    op.execute(f"grant {CASE_GRANTS} on app.agent_eval_case to {APP_ROLE}")

    # ------------------------------------------------------ 4. триггер аудита
    #
    # Ключ одноколоночный ⇒ `row_id` заполнится, и строки аудита останутся
    # выбираемыми по индексу `change_log_tenant_row_idx`. Без триггера
    # generic-откат не нашёл бы ни одного образа: команда была бы объявлена
    # обратимой и не откатывалась бы ничем.
    op.execute(
        f"""
        create trigger {AUDIT_TRIGGER}
          after insert or update or delete on app.agent_eval_case
          for each row execute function audit.log_change('id')
        """
    )

    # --------------------------------------------------------------- 5. ДАННЫЕ
    for code in HUMAN_ROLE_CODES:
        _grant(code, FEEDBACK_CAPABILITY)


def downgrade() -> None:
    """Снять право и таблицу в обратном порядке.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет право помечать
    действия агента, объявляет откат существующим и им не является. Контур,
    откатанный до ``0022``, обязан стать контуром, в котором оценочных кейсов не
    существует вовсе.

    Строки журнала о самих пометках откат НЕ трогает и трогать не может:
    ``app.action_log`` бессрочен и append-only (D-15). Кейс уходит, след того,
    что его положили, остаётся — это и есть правильный порядок.
    """
    for code in HUMAN_ROLE_CODES:
        _revoke(code, FEEDBACK_CAPABILITY)

    op.execute(f"drop trigger {AUDIT_TRIGGER} on app.agent_eval_case")
    op.execute(f"revoke {CASE_GRANTS} on app.agent_eval_case from {APP_ROLE}")
    op.execute("drop policy tenant_isolation on app.agent_eval_case")
    op.execute("alter table app.agent_eval_case no force row level security")
    op.execute("alter table app.agent_eval_case disable row level security")
    op.execute("drop index app.agent_eval_case_tenant_created_ix")
    op.execute("drop table app.agent_eval_case")
