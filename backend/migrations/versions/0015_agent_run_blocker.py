"""agent_run.blocker: девятый ключ — ответ модели, не уложившийся в форму записи

Revision ID: 0015_agent_run_blocker
Revises: 0014_agent_run
Create Date: 2026-09-06

Одна колонка, один CHECK, один новый ключ — и всё же отдельная ревизия. Довод
записан здесь, потому что читать его будут отсюда.

**Что закрывает девятый ключ.** ``05-VERIFICATION.md`` § gaps, критерий SC3:
ход, у которого ответ модели не уложился в форму бессрочной записи, сегодня
ВЫХОДИТ из ``run_agent_turn`` наружу и оставляет строку ``app.agent_run`` с
``outcome is null``. Единственный сегодняшний путь восстановления —
``reconcile_stale_runs`` — срабатывает не раньше ``STALE_AFTER`` (5 минут) и
только из процесса ``corecrm agent``, которого в контуре не поднимали ни разу.
То есть «просто закончился» — ровно то, что критерий 3 объявляет невозможным.
Решение координатора (locked): такой ход ЗАКРЫВАЕТСЯ эскалацией с названной
причиной, и причина эта — новый ключ закрытого словаря ``answer_unusable``.
Ход без исхода, но с capability на запись (фаза 6), хуже хода, который честно
эскалировал.

**Почему ключ приезжает НОВОЙ ревизией, а не правкой исходника ``0014``.**
``0014`` применена в поднятом контуре: ``alembic_version`` держит её номер, и
повторно её ``upgrade`` не исполнит никто. Правка её текста оставила бы
РАБОТАЮЩУЮ базу с восемью ключами при девяти в коде — и первая же эскалация
новым ключом упала бы на CHECK внутри ``finish``, то есть внутри единственного
места, которое ход и спасает. Ирония была бы полной: починка убивала бы ход тем
же способом, что и дефект (T-05-25-06).

**Почему имя действующего ограничения снимается ЗАПРОСОМ.** ``0014`` объявила
CHECK ИНЛАЙНОМ в ``create table`` — значит имя ему дал Postgres. Сегодня это
``agent_run_blocker_check`` (правило ``<таблица>_<колонка>_check``); завтра, на
кластере, где таблица пересоздавалась или где ограничение восстанавливали
руками, — что угодно ещё. Предположение об имени сделало бы ``drop constraint``
молча неполным: ``if exists`` не нашёл бы ничего, ``add constraint`` поставил бы
ВТОРОЕ ограничение рядом со старым, и колонка осталась бы замкнута на восьми
ключах при внешне успешной миграции. Поиск идёт по колонке (``conkey`` содержит
``attnum`` колонки ``blocker``) — тем же приёмом, каким ``0014`` ищет ограничение
``app.role.code``.

**Имя нового ограничения совпадает с автосгенерированным намеренно.** После
``downgrade`` база обязана стать неотличимой от той, что оставила ``0014``: и
состав ключей, и ИМЯ ограничения. Совпадение имени делает эту неотличимость
буквальной, а не приблизительной.

**Комментарий колонки переписывается, а не остаётся.** Текст ``0014`` говорит
«те же восемь ключей»; оставленный как есть, он стал бы девятым местом
расхождения — тем более обидным, что живёт он В БАЗЕ и читается ``\\d+``, то
есть тем инструментом, которым в чужом контуре и смотрят.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0015_agent_run_blocker"
down_revision: str | None = "0014_agent_run"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Имя ограничения после этой ревизии. Совпадает с тем, которое Postgres дал бы
#: колоночному CHECK'у сам, — см. докстроку.
CONSTRAINT_NAME = "agent_run_blocker_check"


def _drop_acting_blocker_check() -> None:
    """Снять ДЕЙСТВУЮЩЕЕ ограничение колонки ``blocker``, каким бы оно ни было.

    Имя не угадывается: ``0014`` объявила CHECK инлайном. Поиск по колонке —
    единственная форма, которая переживает и автоимя, и ручное восстановление,
    и повторный прогон этой же ревизии.
    """
    op.execute(
        """
        do $$
        declare
          existing text;
        begin
          select c.conname into existing
            from pg_constraint as c
            join pg_attribute  as a
              on a.attrelid = c.conrelid and a.attname = 'blocker'
           where c.conrelid = 'app.agent_run'::regclass
             and c.contype  = 'c'
             and a.attnum   = any (c.conkey);

          if existing is not null then
            execute format('alter table app.agent_run drop constraint %I', existing);
          end if;
        end $$
        """
    )


def upgrade() -> None:
    # ------------------------------------------- девятый ключ закрытого словаря
    #
    # `answer_unusable` — «ответ модели не уложился в форму записи». Он не
    # бюджетный: ход останавливает не счётчик, а разбор ответа, — ровно как у
    # `unverified_fact` и `model_down`. Поэтому в `BUDGET_BLOCKERS` он не входит,
    # а в `AGENT_BLOCKERS` входит.
    _drop_acting_blocker_check()
    op.execute(
        f"alter table app.agent_run add constraint {CONSTRAINT_NAME}"
        " check (blocker in ('budget_model','budget_commands','budget_time',"
        "'cooldown','depth','unverified_fact','out_of_scope','model_down',"
        "'answer_unusable'))"
    )
    op.execute(
        f"comment on constraint {CONSTRAINT_NAME} on app.agent_run is"
        " 'Ревизия 0015: девятый ключ answer_unusable — ход, у которого ответ"
        " модели не уложился в форму бессрочной записи, закрывается эскалацией"
        " с названной причиной, а не остаётся с outcome is null до watchdog''а.'"
    )
    op.execute(
        "comment on column app.agent_run.blocker is"
        " 'Закрытый словарь причин остановки — те же ДЕВЯТЬ ключей, что переводит"
        " UI (05-UI-SPEC). cooldown здесь потому, что это ШЕСТОЙ бюджет хода"
        " (AGENT-09), потерянный при планировании молча. answer_unusable —"
        " девятый ключ ревизии 0015: ответ модели не уложился в форму записи;"
        " без него такой ход не закрывается вовсе (05-VERIFICATION § SC3).'"
    )


def downgrade() -> None:
    """Вернуть восемь ключей и текст комментария ревизии ``0014``.

    Полон намеренно: ревизия, чей ``downgrade`` оставляет девятый ключ,
    объявляет откат существующим и им не является. Порядок тот же, что в
    ``upgrade``: снять действующее ограничение по колонке, поставить прежнее под
    тем же именем, вернуть комментарий.

    **Строки с девятым ключом откат НЕ переживут, и это правильно.** Ограничение
    накладывается на существующие данные; если в контуре успела появиться
    эскалация ``answer_unusable``, ``add constraint`` упадёт — громко и с именем
    строки. Тихое ``not valid`` оставило бы базу, чей CHECK не описывает её
    содержимого, то есть ровно ту ложь, ради предотвращения которой словарь и
    закрыт.
    """
    _drop_acting_blocker_check()
    op.execute(
        f"alter table app.agent_run add constraint {CONSTRAINT_NAME}"
        " check (blocker in ('budget_model','budget_commands','budget_time',"
        "'cooldown','depth','unverified_fact','out_of_scope','model_down'))"
    )
    op.execute(f"comment on constraint {CONSTRAINT_NAME} on app.agent_run is null")
    op.execute(
        "comment on column app.agent_run.blocker is"
        " 'Закрытый словарь причин остановки — те же восемь ключей, что переводит"
        " UI (05-UI-SPEC). cooldown здесь потому, что это ШЕСТОЙ бюджет хода"
        " (AGENT-09), потерянный при планировании молча: без ключа исход"
        " cooldown-хода нечем записать.'"
    )
