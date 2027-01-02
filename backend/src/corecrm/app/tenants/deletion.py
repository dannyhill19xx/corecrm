"""Удаление контура — операция владельца базы (критерий 10 § Phase 12.1, ``D-11-27``, ``OPS-03``).

План ``12.1-10``. Схемная половина — ревизия ``0047`` (план ``12.1-09``): надгробие
``app.tenant.deleted_at``, охраны «только дописывать», которые пускают удаление ленты и политики
и стирание журнала ТОЛЬКО у контура с надгробием, и функция обезличивания
``app.depersonalise_contour``, исполнимая только владельцем. Здесь — сама операция: порядок,
след, обезличивание и строки оператора. Исполняет её ``corecrm tenant delete --slug X --confirm
X`` (``cli.py``), в поставке — контейнером ``migrate`` (``bin/corecrm``).

ПОЧЕМУ ОПЕРАЦИЯ ВЛАДЕЛЬЦА, А НЕ КОМАНДА ШИНЫ
-------------------------------------------

Решение «после исследования» (``12.1-CONTEXT``). Шина живёт под RLS одного тенанта, а удаление
снимает строки ВСЕХ таблиц контура, ставит надгробие (роли приложения недоступно — ``0047``) и
стирает журнал (функция обезличивания отдана только владельцу). Команда шины потребовала бы двери
``SECURITY DEFINER`` под каждое из этих прав — «меньше дверей — короче список» (RESEARCH Q3).
Поверхность продукта (``public_surface.json``) поэтому не меняется: команды ``tenant.delete`` в
реестре шины нет, есть строка журнала с этим именем.

ПОРЯДОК — ОДНА ТРАНЗАКЦИЯ ВЛАДЕЛЬЦА, БАЙТЫ ПОСЛЕ КОММИТА
------------------------------------------------------

1. Строка реестра по слагу блокируется ``for update``. Надгробие уже стоит — это ПОВТОР:
   база не трогается, вызывающий доделывает байты. ``for update``, а не ``for no key update``:
   он дожидается и транзакций, проверяющих внешний ключ на контур (``for key share``), — их
   строки тогда снимутся этой же уборкой.
2. ``app.tenant_id`` / ``app.actor_kind = 'system'`` / ``app.actor_id`` = :data:`DELETE_ACTOR` и
   ``app.begin_action('tenant.delete', …, 'irreversible')`` — строка следа ``outcome =
   'started'``; её номер ``app.begin_action`` кладёт в ``app.action_id``.
3. Надгробие — ПЕРВАЯ запись в данные контура: только с ним охраны пускают ``DELETE`` ленты и
   политики. Строка следа поставлена до него намеренно: образ ``U`` самого надгробия ложится в
   ``audit.change_log`` с номером действия удаления, а не сиротой без автора (``T-12.1-10-03``).
   Повтор от этого не страдает: его различает шаг 1, а не число строк шага 3.
4. ``DELETE`` по :data:`WIPE_ORDER` — триггеры аудита НЕ гасятся (в отличие от
   ``loader.wipe_tenant``): каждая снятая строка аудируемой таблицы ложится образом ``D`` с
   номером действия удаления.
5. ``app.depersonalise_contour`` — после ``DELETE``: тогда стираются и образы ``D`` удаления, и
   образ ``U`` надгробия, и параметры с ключами всех строк журнала контура.
6. Исход следа — ``ok``. Коммит делает вызывающий, выходя из транзакции.

Байты (:meth:`~corecrm.app.documents.storage.DocumentStore.remove_tenant`) снимаются ПОСЛЕ
коммита: отказ файловой системы не откатывает удаление строк, а повтор операции — шаг 1 — базу не
трогает и доделывает байты. Обратный порядок оставил бы контур с живыми строками и без байтов.

Модуль без ``psycopg`` (контракт слоёв): соединение приходит портом :class:`OwnerConnection`,
которому соединение ``psycopg`` отвечает структурно.
"""

from __future__ import annotations

import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, LiteralString, Protocol

from corecrm.app.operator_text import echoed

__all__ = [
    "ALREADY",
    "BYTES_REFUSED",
    "BYTES_REMOVED",
    "CONFIRM_MISMATCH",
    "DATABASE_DOWN",
    "DELETED",
    "DELETE_ACTOR",
    "DELETE_COMMAND",
    "DOCUMENTS_ABSENT",
    "FAILED",
    "NOT_OWNER",
    "NO_CONTOUR",
    "PREFIX",
    "REMNANTS",
    "WIPE_ORDER",
    "DeletionRefused",
    "DeletionReport",
    "OwnerConnection",
    "delete_contour",
    "report_lines",
    "wipe_statement",
]


# ---------------------------------------------------------------------------
# Порядок уборки контура
# ---------------------------------------------------------------------------

#: Порядок уборки контура — ОДИН дом для двух потребителей: уборки сида перед загрузкой
#: (``seed/loader.py``: ``load`` и ``wipe_tenant`` читают это имя) и удаления контура
#: (:func:`delete_contour`, план ``12.1-10``). Дом переехал сюда из ``seed/loader.py``:
#: слою ``app`` загрузчик сида недоступен (он тянет ``psycopg``, а контракт «Домен и
#: приложение не импортируют инфраструктуру» транзитивен), а второй копии порядка не
#: заводится — копия расходится молча. Список — это **все** таблицы, у которых есть
#: внешний ключ на ``app.tenant``, плюс те, что ссылаются на людей контура.
#:
#: **`app.outbox` и `app.index_state` здесь не «на всякий случай».** Обнаружено
#: прогоном: после 2000 команд через шину в `app.outbox` лежали строки со ссылкой
#: на тенант, и повторный `corecrm seed` падал с `ForeignKeyViolation` на удалении
#: тенанта. То есть команда, которая обязана быть повторяемой, переставала быть
#: повторяемой ровно после того, как контуром попользовались.
#:
#: **Асимметрия с журналом намеренная и содержательная.** `app.action_log` и
#: `audit.change_log` НЕ убираются — и не могут: у них нет внешнего ключа на
#: тенант именно потому, что журнал переживает запись, которую описывает (D-15,
#: ревизия 0004). Очередь публикации — не журнал: сообщения о записях, которых
#: больше нет, недоставляемы по построению, и хранить их значит хранить мусор.
#:
#: **`app.record_grant` приехал ревизией 0005 из другого плана той же волны.**
#: Ни один из двух планов не мог увидеть проблему у себя: таблица создаётся в
#: 01-09, а список живёт в 01-10. Красным стал ровно тот тест, который для этого
#: и написан, — он сверяет список с `pg_constraint`, а не с человеческой памятью.
#: Место в порядке задано ключами `(tenant_id, grantee_user_id)` и
#: `(tenant_id, granted_by)` на `app.app_user`: убирать надо строго до людей.
WIPE_ORDER: Final[tuple[str, ...]] = (
    "public.content_span",
    "public.history_event",
    "public.note",
    # Почтовые таблицы приехали ревизией 0013 (план 03-02), все пять — со
    # ссылкой на `app.tenant`, поэтому забытая запись здесь краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant`. Место в
    # порядке НЕ любое: `app.mail_message` ссылается на `public.interaction`
    # (композитный ключ `(tenant_id, interaction_id)`), значит письма обязаны
    # уйти раньше взаимодействий. Порядок внутри пятёрки задан ссылками:
    # triage_item → mail_message → (noise_rule, mailbox); mail_cursor → mailbox.
    "app.triage_item",
    "app.mail_message",
    "app.mail_cursor",
    "app.noise_rule",
    "app.mailbox",
    # Мессенджерные таблицы приехали ревизией 0026 (план 07-01), обе со ссылкой
    # на `app.tenant`. Место `app.messenger_message` в порядке НЕ любое: у неё
    # композитная ссылка на `public.interaction` — та же форма, что у
    # `app.mail_message`, — значит реплики обязаны уйти раньше взаимодействий.
    # У `app.messenger_channel` ссылок, кроме тенанта, нет, и место её любое.
    #
    # **Запись сделана планом 07-01, хотя ПИШЕТ в эти таблицы план 07-18.**
    # Уборка и запись — разные списки и разные поводы: узел
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` краснеет от
    # самого факта ссылки на тенант, и краснеет по существу — `corecrm seed`
    # перестал бы быть повторяемым ровно после того, как в контур попало первое
    # сообщение канала или администратор включил первый канал.
    "app.messenger_message",
    "app.messenger_channel",
    # Очередь исходящих приехала ревизией 0027 (план 07-06) со ссылкой на
    # `app.tenant` И композитной ссылкой на `public.interaction`: строка очереди
    # адресует СЕССИЮ, в которую отвечают. Значит место в порядке не любое —
    # очередь обязана уйти раньше взаимодействий, как и провенанс реплик.
    "app.outbound_message",
    # Документные таблицы приехали ревизией 0028 (план 08-03), обе со ссылкой
    # на `app.tenant`. Место `app.document` в порядке НЕ любое: у неё
    # композитная ссылка на `public.interaction` — та же форма, что у
    # `app.mail_message` и `app.messenger_message`, — значит документы обязаны
    # уйти раньше взаимодействий И раньше клиентов (вторая композитная ссылка).
    #
    # `app.document_page` стоит первой, хотя каскад от документа унёс бы её и
    # сам: явная строка нужна узлу
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant`, который
    # краснеет от самого факта ссылки на тенант и не знает про каскады.
    #
    # `app.document_field` приехала ревизией 0030 (план 08-08) и стоит здесь по
    # ТОЙ ЖЕ причине и на ТОМ ЖЕ месте: каскад от документа унёс бы её сам, но
    # узел выше про каскады не знает — он сверяет список с `pg_constraint`.
    # Порядок внутри тройки задан ключами: поле ссылается на документ
    # композитно И на `public.client` композитно, значит уходит раньше обоих.
    "app.document_field",
    "app.document_page",
    "app.document",
    # Телефонные таблицы приехали ревизией 0031 (план 09-06), все четыре со
    # ссылкой на `app.tenant`. Место `app.call` в порядке НЕ любое: у неё
    # композитные ссылки на `public.interaction` И на `public.client` — та же
    # форма, что у `app.document`, — значит звонки обязаны уйти раньше обоих.
    #
    # `app.call_reply` и `app.call_transcript` стоят явно, хотя каскад от звонка
    # унёс бы их сам: узел `test_the_wipe_covers_every_table_that_points_at_the_tenant`
    # краснеет от самого факта ссылки на тенант и про каскады не знает. Порядок
    # внутри тройки задан ключами: реплика ссылается на версию, версия — на
    # звонок.
    #
    # `app.telephony_config` ссылается только на `app.tenant`, и место её любое;
    # стоит рядом с остальными тремя, чтобы телефония читалась одним куском.
    #
    # **Запись сделана планом 09-06, хотя ПИСАТЕЛЕЙ у трёх из четырёх таблиц
    # ещё нет.** Уборка и запись — разные списки и разные поводы: узел выше
    # краснеет по существу, потому что `corecrm seed` перестал бы быть
    # повторяемым ровно после первого принятого звонка.
    #
    # `app.call_track` (ревизия 0049, план 12.1-13) — дорожки записи, ссылаются
    # композитно на звонок: уходят раньше него. Каскад унёс бы их сам — стоят явно по
    # доводу пары выше.
    "app.call_reply",
    "app.call_transcript",
    "app.call_track",
    "app.call",
    "app.telephony_config",
    # Воронка приехала ревизиями 0035 (план 10-02: `app.pipeline`, `app.stage`)
    # и 0036 (план 10-03: `app.deal`), все три со ссылкой на `app.tenant`.
    # Порядок внутри тройки задан ключами: сделка ссылается композитно на
    # стадию (`tenant_id, stage_id, pipeline_id`), на воронку И на
    # `public.client`, стадия — на воронку. Значит место в порядке НЕ любое:
    # сделки обязаны уйти раньше стадий, воронок и клиентов, стадии — раньше
    # воронок. Забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` — и покраснела
    # по существу на границе волны 5 фазы 10: `corecrm seed` перестал бы быть
    # повторяемым ровно после `corecrm pipeline init` (план 10-05).
    "app.deal",
    "app.stage",
    "app.pipeline",
    "public.interaction",
    "public.identity",
    "public.contact",
    # `app.agent_run` приехал ревизией 0014 (план 05-01) со ссылкой на
    # `app.tenant` И композитной ссылкой на `public.client`, поэтому место в
    # порядке не любое: ходы обязаны уйти строго до клиентов. Забытая запись
    # краснеет узлом `test_the_wipe_covers_every_table_that_points_at_the_tenant`
    # — и краснеет по существу: `corecrm seed` перестал бы быть повторяемым
    # ровно после того, как агент сделал первый ход.
    "app.agent_run",
    # `app.email_draft` приехал ревизией 0020 (план 06-07) со ссылкой на
    # `app.tenant`, композитной ссылкой на `public.client` И композитной ссылкой
    # на `app.app_user`. Значит место в порядке НЕ любое: черновики обязаны уйти
    # строго до клиентов и до людей. Забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` — и краснеет
    # по существу: `corecrm seed` перестал бы быть повторяемым ровно после того,
    # как агент подготовил первый черновик.
    "app.email_draft",
    # `app.import_batch` приехал ревизией 0037 (план 10-15) со ссылкой на
    # `app.tenant` И композитной ссылкой на `app.app_user` (`created_by` —
    # форма `app.email_draft`). Значит место в порядке НЕ любое: предпросмотры
    # обязаны уйти строго до людей. Забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` — и краснеет
    # по существу: `corecrm seed` перестал бы быть повторяемым ровно после
    # первой загрузки файла в контур. Триггер `zz_audit` у таблицы есть,
    # поэтому она стоит и в `_WIPE_ONLY_WITH_TRIGGERS`.
    #
    # **Запись сделана планом 10-15, хотя ПИСАТЕЛЬ у таблицы приедет планом
    # 10-16.** Уборка и запись — разные списки и разные поводы (довод — у
    # телефонии абзацем выше).
    "app.import_batch",
    # `app.duplicate_dismissal` приехала ревизией 0040 (план 10-18) со ссылкой
    # на `app.tenant`, ДВУМЯ композитными ссылками на `public.client` (обе
    # стороны пары) И композитной ссылкой на `app.app_user` (кто отклонил).
    # Значит место в порядке НЕ любое: отклонения обязаны уйти строго до
    # клиентов и до людей. Забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` — и краснеет
    # по существу: `corecrm seed` перестал бы быть повторяемым ровно после
    # того, как кто-нибудь отклонил первую пару кандидатов. Триггер `zz_audit`
    # у таблицы есть, поэтому она стоит и в `_WIPE_ONLY_WITH_TRIGGERS`.
    "app.duplicate_dismissal",
    # `app.task_reminder` и `app.task` приехали ревизией 0022 (план 06-11).
    # Порядок внутри пары задан ключом: отметка ссылается на задачу, значит
    # уходит раньше неё. Сама задача ссылается на `app.tenant`, композитно на
    # `public.client` И композитно на `app.app_user`, поэтому место в порядке НЕ
    # любое: задачи обязаны уйти строго до клиентов и до людей. Забытая запись
    # краснеет узлом `test_the_wipe_covers_every_table_that_points_at_the_tenant`
    # — и краснеет по существу: `corecrm seed` перестал бы быть повторяемым
    # ровно после того, как кто-нибудь поставил первую задачу.
    "app.task_reminder",
    "app.task",
    # `app.task_stage` приехал ревизией 0055 (план 12.2-01) — этапы доски задач. Стоит
    # СРАЗУ ПОСЛЕ `app.task`: задача ссылается на свой этап композитным ключом «тот же
    # тенант», значит этап уходит только после задач. Сам этап ссылается лишь на
    # `app.tenant`. Триггер `zz_audit` у таблицы есть, поэтому она стоит и в
    # `_WIPE_ONLY_WITH_TRIGGERS` загрузчика сида.
    "app.task_stage",
    # `app.agent_eval_case` приехал ревизией 0023 (план 06-12) со ссылкой на
    # `app.tenant`, композитной ссылкой на `public.client` И композитной ссылкой
    # на `app.app_user` (автор пометки). Значит место в порядке НЕ любое: кейсы
    # обязаны уйти строго до клиентов и до людей. Забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` — и краснеет
    # по существу: `corecrm seed` перестал бы быть повторяемым ровно после того,
    # как кто-нибудь пометил первое действие агента неверным.
    "app.agent_eval_case",
    # `app.agent_feed_triage` приехала ревизией 0024 (план 06-13) со ссылкой на
    # `app.tenant` И композитной ссылкой на `app.app_user` (кто разобрал). На
    # клиента ссылки нет — состояние адресует ХОД, — поэтому место в порядке
    # задано ТОЛЬКО людьми: пометки обязаны уйти строго до них. Забытая запись
    # краснеет узлом `test_the_wipe_covers_every_table_that_points_at_the_tenant`
    # — и краснеет по существу: `corecrm seed` перестал бы быть повторяемым
    # ровно после того, как кто-нибудь разобрал первый ход агента.
    "app.agent_feed_triage",
    # `app.agent_policy` приехала ревизией 0017 (план 06-04) со ссылкой на
    # `app.tenant`. Место в порядке любое: политика не ссылается ни на людей, ни
    # на клиентов. В списке она быть ОБЯЗАНА — иначе `corecrm seed` перестал бы
    # быть повторяемым ровно после того, как администратор сменил политику
    # агента. Уборка её возможна только с погашенным триггером: строка
    # append-only и на грантах, и на BEFORE-триггере, поэтому таблица добавлена
    # ещё и в `AUDIT_TRIGGER_TABLES` — второй список, и он про другое.
    "app.agent_policy",
    # `app.contour_error` приехал ревизией 0044 (план 11-09) со ссылкой на
    # `app.tenant` — и только на него: строка журнала отказов не ссылается ни
    # на людей, ни на клиентов, поэтому место в порядке любое. В списке она
    # быть ОБЯЗАНА: забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant`, и краснеет
    # по существу — `corecrm seed` перестал бы быть повторяемым ровно после
    # первого отказа, который потребитель записал в журнал контура. Строки
    # уходят вместе с контуром: это НАБЛЮДЕНИЯ, а не след действий
    # (`app.action_log` уборка по-прежнему не трогает, D-15). Триггера аудита
    # у таблицы нет, поэтому в `_WIPE_ONLY_WITH_TRIGGERS` её нет тоже.
    "app.contour_error",
    # `app.tenant_config` и `app.tenant_logo` приехали ревизией 0045 (план 12-07)
    # со ссылкой на `app.tenant` — конфигурация контура (тема, класс по 41-ФЗ,
    # слой) и байты логотипа. Место ПАРЫ в порядке любое: ни одна не ссылается ни
    # на людей, ни на клиентов. Порядок ВНУТРИ пары не любой: конфигурация
    # ссылается на байты внешним ключом `(tenant_id, logo_sha256)`, поэтому уходит
    # первой. В списке они быть ОБЯЗАНЫ: забытая запись краснеет узлом
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant`, и по существу —
    # `corecrm seed` перестал бы быть повторяемым ровно после того, как контуру
    # поставили тему или объявили класс. Конфигурация под `zz_audit`, поэтому она
    # ещё и в `_WIPE_ONLY_WITH_TRIGGERS`; у байтов аудита нет.
    "app.tenant_config",
    "app.tenant_logo",
    "public.client",
    "app.index_state",
    "app.outbox",
    "app.record_grant",
    # `app.custom_field_def` приехал ревизией 0006 (план 01-13) со ссылкой на
    # `app.tenant`. Место в порядке любое: определение поля не ссылается ни на
    # людей, ни на клиентов — но в списке оно быть ОБЯЗАНО, иначе
    # `test_the_wipe_covers_every_table_that_points_at_the_tenant` краснеет, и
    # краснеет он по существу: сид перестал бы быть повторяемым ровно после
    # того, как администратор завёл первое поле.
    "app.custom_field_def",
    # `app.embed_cache` приехал ревизией 0010 (план 02-12) со ссылкой на
    # `app.tenant`. Ссылка там не по симметрии: без неё удаление тенанта
    # оставляло бы жить вектора его переписки. Место в порядке любое: кэш
    # ключуется ХЭШЕМ ТЕКСТА и не ссылается ни на людей, ни на клиентов.
    #
    # Прежняя редакция этой записи добавляла «а удалить их было бы нечем —
    # DELETE прикладной роли не выдан». С ревизии 0034 это НЕВЕРНО: право выдано
    # ради удаления записи звонка по сроку хранения (152-ФЗ, четвёртое место
    # очистки, `app/telephony/retention.py`). Довод строки от этого не слабеет —
    # уборка сида идёт ВЛАДЕЛЬЦЕМ и прикладного права не спрашивает вовсе, —
    # но оставленная ложная половина через фазу читается как действующее
    # ограничение.
    #
    # Цена, названная прямо: повторный `corecrm seed` теперь стирает и кэш, то
    # есть первая сборка индекса после пересида снова считает вектора. Это НЕ
    # противоречит D-31 («рестарт воркера ничего не требует»): пересид — не
    # рестарт, он и корпус пересоздаёт целиком.
    "app.embed_cache",
    # `app.ask_turn` и `app.ask_session` приехали ревизией 0012 (план 02-15).
    # Обе ссылаются на `app.tenant` напрямую, поэтому забытая запись здесь
    # краснеет узлом `test_the_wipe_covers_every_table_that_points_at_the_tenant`
    # — и краснеет по существу: сид перестал бы быть повторяемым ровно после
    # того, как кто-нибудь задал первый вопрос.
    #
    # Порядок внутри пары значим: ход ссылается на сессию. Каскад `on delete
    # cascade` снял бы и его, но полагаться на каскад в списке, который читает
    # человек, значило бы спрятать зависимость.
    "app.ask_turn",
    "app.ask_session",
    "app.session",
    # Ревизия 0056: ключи внешних агентов ссылаются на человека — уходят раньше него.
    "app.mcp_token",
    "app.app_user",
    "app.role_capability",
    "app.role",
)


def wipe_statement(table: str) -> LiteralString:
    """Удаление строк тенанта. ``LiteralString`` — потому что имя таблицы из закрытого списка.

    Таблица вне :data:`WIPE_ORDER` — ``KeyError``: словарь, отвечающий на чужое имя, дал бы
    уборку, которая молча не убирает (узел ``tests/unit/test_seed_wipe_agreement.py``).
    """
    statements: dict[str, LiteralString] = {
        "public.content_span": "delete from public.content_span where tenant_id = %s",
        "public.history_event": "delete from public.history_event where tenant_id = %s",
        "public.note": "delete from public.note where tenant_id = %s",
        # Почтовые таблицы ревизии 0013: план 03-02 добавил их в WIPE_ORDER,
        # но закрытый словарь остался прежним — первый же полный прогон после
        # 0013 падал здесь KeyError'ом, то есть `corecrm seed` перестал быть
        # повторяемым (обнаружено планом 03-06, дефект латентный с 03-02).
        "app.triage_item": "delete from app.triage_item where tenant_id = %s",
        "app.mail_message": "delete from app.mail_message where tenant_id = %s",
        "app.mail_cursor": "delete from app.mail_cursor where tenant_id = %s",
        "app.noise_rule": "delete from app.noise_rule where tenant_id = %s",
        "app.mailbox": "delete from app.mailbox where tenant_id = %s",
        # Мессенджерные таблицы ревизии 0026 (план 07-01) — ровно тот же дефект,
        # что описан абзацем выше, и потому закрыт в ТОМ ЖЕ коммите, что запись
        # в `WIPE_ORDER`: список и этот словарь живут порознь, и «допишем
        # потом» здесь означает KeyError на первом же пересеве контура.
        "app.messenger_message": "delete from app.messenger_message where tenant_id = %s",
        "app.messenger_channel": "delete from app.messenger_channel where tenant_id = %s",
        # Очередь исходящих (ревизия 0027, план 07-06) — та же дисциплина: запись
        # в порядок и запись в словарь операторов делаются ОДНИМ коммитом.
        "app.outbound_message": "delete from app.outbound_message where tenant_id = %s",
        # Ревизия 0028 (план 08-03). Страницы стоят первыми — тем же порядком,
        # что в `WIPE_ORDER`: словарь и порядок обязаны говорить об одном
        # множестве, и гейт `test_seed_wipe_agreement` краснеет KeyError'ом,
        # если правку сделали только в одном из двух объявлений. Так уже
        # случалось трижды (планы 03-02, 06-04 и ревизия 0014).
        "app.document_field": "delete from app.document_field where tenant_id = %s",
        "app.document_page": "delete from app.document_page where tenant_id = %s",
        "app.document": "delete from app.document where tenant_id = %s",
        # Ревизия 0031 (план 09-06): четыре таблицы телефонии. Порядок строк тот
        # же, что в `WIPE_ORDER`: реплика ссылается на версию, версия — на
        # звонок, а звонок композитно на взаимодействие и на клиента. Строки
        # здесь обязательны ровно по тому же доводу, что абзацами выше, —
        # словарь и `WIPE_ORDER` живут порознь, и расхождение краснит
        # `tests/unit/test_seed_wipe_agreement.py` без БД, в быстрой полосе.
        "app.call_reply": "delete from app.call_reply where tenant_id = %s",
        "app.call_transcript": "delete from app.call_transcript where tenant_id = %s",
        # Ревизия 0049 (план 12.1-13): дорожки записи — тем же коммитом, что запись в
        # `WIPE_ORDER`, и в том же порядке (дорожка ссылается на звонок).
        "app.call_track": "delete from app.call_track where tenant_id = %s",
        "app.call": "delete from app.call where tenant_id = %s",
        "app.telephony_config": "delete from app.telephony_config where tenant_id = %s",
        # Воронка: ревизии 0035 и 0036 (планы 10-02, 10-03). Порядок строк тот
        # же, что в `WIPE_ORDER`: сделка ссылается на стадию и воронку, стадия
        # — на воронку. Строки обязательны по тому же доводу, что абзацами
        # выше: словарь и `WIPE_ORDER` живут порознь, и расхождение краснит
        # `tests/unit/test_seed_wipe_agreement.py` без БД.
        "app.deal": "delete from app.deal where tenant_id = %s",
        "app.stage": "delete from app.stage where tenant_id = %s",
        "app.pipeline": "delete from app.pipeline where tenant_id = %s",
        "public.interaction": "delete from public.interaction where tenant_id = %s",
        "public.identity": "delete from public.identity where tenant_id = %s",
        "public.contact": "delete from public.contact where tenant_id = %s",
        "app.agent_run": "delete from app.agent_run where tenant_id = %s",
        "app.email_draft": "delete from app.email_draft where tenant_id = %s",
        # Предпросмотр импорта — ревизия 0037, план 10-15. Та же дисциплина:
        # запись в порядок и запись в словарь операторов делаются ОДНИМ коммитом.
        "app.import_batch": "delete from app.import_batch where tenant_id = %s",
        # Отклонённые пары — ревизия 0040, план 10-18. Та же дисциплина: запись
        # в порядок и запись в словарь операторов делаются ОДНИМ коммитом.
        # Забытая здесь строка даёт `KeyError` в середине уборки контура, а не
        # красный узел, — и находится полным прогоном сида, а не диффом.
        "app.duplicate_dismissal": ("delete from app.duplicate_dismissal where tenant_id = %s"),
        # Задача и отметка о напоминании — ревизия 0022, план 06-11. Отметка
        # ссылается на задачу, значит её delete обязан стоять раньше.
        "app.task_reminder": "delete from app.task_reminder where tenant_id = %s",
        "app.task": "delete from app.task where tenant_id = %s",
        # Этапы доски задач — ревизия 0055, план 12.2-01. Тем же коммитом, что запись в
        # `WIPE_ORDER`, и в том же порядке: задача ссылается на этап, значит этап — после.
        "app.task_stage": "delete from app.task_stage where tenant_id = %s",
        # Ревизия 0023 (план 06-12): кейсы оценочного набора. Строка здесь
        # обязательна ровно по тому же доводу, что три абзаца выше, — словарь и
        # `WIPE_ORDER` живут порознь, и расхождение краснит
        # `tests/unit/test_seed_wipe_agreement.py` без БД, в быстрой полосе.
        "app.agent_eval_case": "delete from app.agent_eval_case where tenant_id = %s",
        # Ревизия 0024 (план 06-13): состояние разбора очереди «Что происходит».
        # Строка здесь обязательна по тому же доводу: словарь и `WIPE_ORDER`
        # живут порознь, и расхождение краснит
        # `tests/unit/test_seed_wipe_agreement.py` без БД, в быстрой полосе.
        "app.agent_feed_triage": "delete from app.agent_feed_triage where tenant_id = %s",
        # Ревизия 0017 (план 06-04) — ТРЕТИЙ экземпляр того же дефекта, что
        # описан абзацем выше: список уборки и этот словарь живут порознь, и
        # расхождение обнаруживалось только полным прогоном сида. С этого плана
        # его ловит узел `tests/unit/test_seed_wipe_agreement.py` — без БД и в
        # быстрой полосе, потому что «нашли на третий раз» и «нашли на первый»
        # различаются ровно наличием гейта.
        "app.agent_policy": "delete from app.agent_policy where tenant_id = %s",
        # Ревизия 0044 (план 11-09): журнал отказов контура. Строка здесь
        # обязательна тем же коммитом, что запись в `WIPE_ORDER`: словарь и
        # порядок живут порознь, и расхождение краснит
        # `tests/unit/test_seed_wipe_agreement.py` без БД, в быстрой полосе.
        "app.contour_error": "delete from app.contour_error where tenant_id = %s",
        # Ревизия 0045 (план 12-07): конфигурация контура и байты логотипа — тем же
        # коммитом, что запись в `WIPE_ORDER`, и в том же порядке (конфигурация
        # ссылается на байты). Забытая здесь строка — `KeyError` в середине уборки.
        "app.tenant_config": "delete from app.tenant_config where tenant_id = %s",
        "app.tenant_logo": "delete from app.tenant_logo where tenant_id = %s",
        "public.client": "delete from public.client where tenant_id = %s",
        "app.index_state": "delete from app.index_state where tenant_id = %s",
        "app.outbox": "delete from app.outbox where tenant_id = %s",
        "app.record_grant": "delete from app.record_grant where tenant_id = %s",
        "app.custom_field_def": "delete from app.custom_field_def where tenant_id = %s",
        "app.embed_cache": "delete from app.embed_cache where tenant_id = %s",
        "app.ask_turn": "delete from app.ask_turn where tenant_id = %s",
        "app.ask_session": "delete from app.ask_session where tenant_id = %s",
        "app.session": "delete from app.session where tenant_id = %s",
        "app.mcp_token": "delete from app.mcp_token where tenant_id = %s",
        "app.app_user": "delete from app.app_user where tenant_id = %s",
        "app.role_capability": "delete from app.role_capability where tenant_id = %s",
        "app.role": "delete from app.role where tenant_id = %s",
    }
    return statements[table]


# ---------------------------------------------------------------------------
# Операция
# ---------------------------------------------------------------------------

#: Актор следа удаления: системный, с идентификатором, выведенным из имени операции (RESEARCH
#: Q3). Человека за удалением журнал не знает — оператор работает секретом владельца кластера, а
#: не учёткой контура; кто набрал команду, называет журнал запуска обёртки.
DELETE_ACTOR: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://contour/delete-actor")

#: Имя действия в журнале. Команды шины с этим именем НЕТ (операция владельца) — поверхность
#: продукта не меняется.
DELETE_COMMAND: Final = "tenant.delete"

#: Префикс строк глагола — форма ``tenant create: `` (UI-SPEC § Copywriting).
PREFIX: Final = "tenant delete: "

#: Строки оператора (``12-PATTERNS § 3.7``): константы, а не литералы в вызове — узлы читают
#: вывод по этим словам; каждая кодируется в cp1251.
CONFIRM_MISMATCH: Final = (
    "--confirm «{confirm}» не совпал с --slug «{slug}» — ничего не удалено: удаление"
    " необратимо, и опечатка в одном из двух имён не должна стоить контура"
)
NO_CONTOUR: Final = "контура «{slug}» нет — удалять нечего, база не тронута"
NOT_OWNER: Final = (
    "удаление контура — операция владельца базы (в поставке — сервис migrate): под ролью,"
    " подчинённой RLS, строки контура не видны, и уборка сняла бы ноль строк. Ничего не удалено"
)
DOCUMENTS_ABSENT: Final = (
    "корня байтов {root} нет — том documents не смонтирован; ничего не удалено"
)
DATABASE_DOWN: Final = "база недоступна — ничего не удалено, подробности в журнале процесса"
FAILED: Final = (
    "удаление отвергнуто базой, транзакция откачена — ничего не удалено, подробности в журнале"
    " процесса"
)
DELETED: Final = (
    "контур «{slug}» ({tenant_id}) удалён: снято строк {rows} в {tables} таблицах; журнал"
    " обезличен — строк журнала {journal}, образов строк {images}; след — строка журнала"
    " {action_id} (tenant.delete, исход ok)"
)
ALREADY: Final = (
    "контур «{slug}» ({tenant_id}) уже удалён {deleted_at} — база не тронута, доделываются байты"
)
BYTES_REMOVED: Final = "байты контура сняты — файлов {files}"
BYTES_REFUSED: Final = (
    "строки контура удалены и закоммичены, а байты не сняты: файловая система отказала —"
    " подробности в журнале процесса. Повторите tenant delete с теми же именами: повтор базу не"
    " тронет и доделает байты"
)
REMNANTS: Final = (
    "вне базы остаются до своего срока: сообщения очереди, память воркера, мёртвые кортежи до"
    " VACUUM, docker logs и снимки бэкапа — docs/RUNBOOK.md, «Удаление контура»"
)

#: Роль сеанса обязана видеть весь реестр и все строки контура: суперпользователь (владелец
#: кластера в поставке, ``D-10-36``) или роль с обходом RLS.
_OWNER_SQL: Final[LiteralString] = (
    "select rolsuper or rolbypassrls from pg_roles where rolname = current_user"
)

#: Второй рубеж после проверки роли (форма снимка ``backup``): под ролью, подчинённой RLS,
#: запрос с выключенным ``row_security`` отказывает громко, а не отдаёт ноль строк.
_ROW_SECURITY_OFF_SQL: Final[LiteralString] = "select set_config('row_security', 'off', true)"

#: Строка реестра по слагу ВМЕСТЕ с надгробием: повтор на удалённом контуре обязан его увидеть,
#: чтобы доделать байты (исключение переписи читателей реестра, ``test_tenant_enumerators``).
_CONTOUR_SQL: Final[LiteralString] = (
    "select id, deleted_at from app.tenant where slug = %s for update"
)

_ACTOR_SQL: Final[LiteralString] = (
    "select set_config('app.tenant_id', %s, true),"
    "       set_config('app.actor_kind', 'system', true),"
    "       set_config('app.actor_id', %s, true)"
)

_BEGIN_SQL: Final[LiteralString] = (
    "select app.begin_action(%s, '{}'::jsonb, 'tenant', %s::uuid, 'irreversible', null)"
)

_TOMBSTONE_SQL: Final[LiteralString] = (
    "update app.tenant set deleted_at = now()"
    " where id = %s and deleted_at is null returning deleted_at"
)

_DEPERSONALISE_SQL: Final[LiteralString] = (
    "select audit_images, journal_rows from app.depersonalise_contour(%s)"
)

_OUTCOME_SQL: Final[LiteralString] = (
    "update app.action_log set outcome = 'ok', finished_at = now() where id = %s"
)


class _Cursor(Protocol):
    @property
    def rowcount(self) -> int: ...

    def fetchone(self) -> Any: ...


class OwnerConnection(Protocol):
    """Соединение владельца: ``execute`` и ``transaction`` — ровно то, что зовёт операция."""

    def execute(self, query: LiteralString, params: tuple[object, ...] = ..., /) -> _Cursor: ...

    def transaction(self) -> AbstractContextManager[Any]: ...


class DeletionRefused(RuntimeError):
    """Отказ строкой оператора; ``reason`` — код причины для журнала. Транзакция откачена."""

    def __init__(self, line: str, reason: str) -> None:
        super().__init__(line)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class DeletionReport:
    """Что сделала база. ``already`` — повтор на надгробии: база не тронута."""

    tenant_id: uuid.UUID
    slug: str
    deleted_at: datetime
    already: bool
    #: ``(таблица, строк)`` — только таблицы, где у контура были строки, в порядке уборки.
    removed: tuple[tuple[str, int], ...] = ()
    journal_rows: int = 0
    audit_images: int = 0
    action_id: int | None = None

    @property
    def rows(self) -> int:
        return sum(count for _table, count in self.removed)


def delete_contour(conn: OwnerConnection, slug: str) -> DeletionReport:
    """Снять строки контура ``slug`` одной транзакцией владельца; байты — забота вызывающего.

    Порядок шагов и почему он такой — докстрока модуля. Отказы — :class:`DeletionRefused` до
    первой записи (роль не владелец, контура нет); всё прочее — исключение драйвера, и
    транзакция откатывается целиком: половина снятого контура хуже целого.
    """
    with conn.transaction():
        owner = conn.execute(_OWNER_SQL).fetchone()
        if owner is None or not owner[0]:
            raise DeletionRefused(NOT_OWNER, "not-owner")
        conn.execute(_ROW_SECURITY_OFF_SQL)
        found = conn.execute(_CONTOUR_SQL, (slug,)).fetchone()
        if found is None:
            raise DeletionRefused(NO_CONTOUR.format(slug=echoed(slug)), "no-contour")
        tenant_id = uuid.UUID(str(found[0]))
        if found[1] is not None:
            return DeletionReport(tenant_id=tenant_id, slug=slug, deleted_at=found[1], already=True)

        conn.execute(_ACTOR_SQL, (str(tenant_id), str(DELETE_ACTOR)))
        begun = conn.execute(_BEGIN_SQL, (DELETE_COMMAND, str(tenant_id))).fetchone()
        if begun is None:
            raise RuntimeError("app.begin_action не вернул номер действия")
        action_id = int(begun[0])

        stamped = conn.execute(_TOMBSTONE_SQL, (tenant_id,)).fetchone()
        if stamped is None:  # строка заблокирована шагом 1 — иначе быть не может
            raise RuntimeError(f"надгробие контура {tenant_id} не встало")

        removed: list[tuple[str, int]] = []
        for table in WIPE_ORDER:
            count = conn.execute(wipe_statement(table), (tenant_id,)).rowcount
            if count > 0:
                removed.append((table, count))

        erased = conn.execute(_DEPERSONALISE_SQL, (tenant_id,)).fetchone()
        if erased is None:
            raise RuntimeError("app.depersonalise_contour не вернул чисел")
        conn.execute(_OUTCOME_SQL, (action_id,))

    return DeletionReport(
        tenant_id=tenant_id,
        slug=slug,
        deleted_at=stamped[0],
        already=False,
        removed=tuple(removed),
        journal_rows=int(erased[1]),
        audit_images=int(erased[0]),
        action_id=action_id,
    )


def report_lines(report: DeletionReport) -> tuple[str, ...]:
    """Строки базы — без префикса глагола; байты и остатки печатает вызывающий."""
    slug = echoed(report.slug)
    if report.already:
        moment = report.deleted_at.isoformat(timespec="seconds")
        return (ALREADY.format(slug=slug, tenant_id=report.tenant_id, deleted_at=moment),)
    return (
        DELETED.format(
            slug=slug,
            tenant_id=report.tenant_id,
            rows=report.rows,
            tables=len(report.removed),
            journal=report.journal_rows,
            images=report.audit_images,
            action_id=report.action_id,
        ),
    )
