"""OPS-04: миграции идемпотентны, схема видна, каждая таблица закрыта RLS.

Эти тесты — причина, по которой первая задача волны миграций сформулирована как
«применить и убедиться», а не «написать»: весь SQL был написан при исследовании,
но ни разу не исполнялся, потому что демон Docker был выключен.
"""

from __future__ import annotations

import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from alembic import command
from psycopg.rows import TupleRow

from corecrm.app.tasks.stages import DEFAULT_TASK_STAGE_NAMES
from corecrm.cli import _alembic_config, schema_head, schema_revision
from tests.conftest import APP_ROLE
from tests.integration import test_auth
from tests.task_stage_support import forget_task_stages, task_board_literal

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Схемы, которые сканируют guard-запросы. `public` попадает сюда потому, что в
#: ней живёт служебная таблица Alembic и туда же по невнимательности приезжает
#: любая забытая таблица.
SCANNED_SCHEMAS = ["public", "app", "audit"]

#: Полный состав доменных схем на текущем head. Сравнение точное, а не «хотя бы
#: эти»: таблица, приехавшая в схему без ревизии-владельца, обязана всплыть.
#: Каждая миграционная ревизия дописывает сюда свои таблицы — та же дисциплина,
#: что у ``NOT_AUDITED`` в ``tests/boundary/test_db_guards.py``.
EXPECTED_TABLES = {
    # 0001_foundation
    "app.tenant",
    "app.app_user",
    # 0002_access
    "app.role",
    "app.role_capability",
    "app.session",
    # 0003_domain_shape — доменные таблицы этой ревизии живут в схеме `public`
    # и потому в это множество не попадают: запрос ниже сканирует `app` и
    # `audit`. Полный состав `public` закрыт другими проверками — RLS-покрытием
    # (`test_every_table_has_rls_force_and_a_policy`) и словарём `NOT_AUDITED`.
    "app.index_state",
    # 0004_audit
    "app.action_log",
    "app.outbox",
    "audit.change_log",
    # 0005_visibility
    "app.user_subtree",
    "app.record_grant",
    # 0006_custom_fields
    "app.custom_field_def",
    # 0010_embed_cache
    "app.embed_cache",
    # 0012_ask_session — диалог ASK живёт ВНЕ домена, как app.session: без
    # аудита, без before-образов и со своей политикой по автору (D-43, D-44).
    "app.ask_session",
    "app.ask_turn",
    # 0013_mail — схема почтовой фазы: конфиг ящиков, курсор ingest'а,
    # провенанс писем (включая шум), очередь триажа, шумовые правила.
    "app.mailbox",
    "app.mail_cursor",
    "app.mail_message",
    "app.triage_item",
    "app.noise_rule",
    # 0014_agent_run — память о ходе агента: дедуп триггера, исход, колонки
    # версий, которыми отвечается AUDIT-03. Роль `agent` таблицы не заводит:
    # четвёртый код живёт в CHECK'е уже существующей `app.role` (решение K-1).
    "app.agent_run",
    # 0017_agent_policy — append-only ревизии политики тенанта. Отдельная
    # таблица, а не колонки в `app.tenant`: версионируемость означает НОВУЮ
    # СТРОКУ на каждое изменение, и колонка с `UPDATE` на вопрос «какая
    # политика действовала в момент действия» ответить не может.
    "app.agent_policy",
    # 0020_email_draft — черновик письма, который готовит агент и отправляет
    # человек. Отдельная таблица, а не флаг «черновик» внутри `email.send`:
    # обратимость — свойство ДЕКЛАРАЦИИ команды, а не значения её поля.
    "app.email_draft",
    # 0022_task — задача с исполнителем и сроком (TASK-01…03) плюс отметка о
    # напоминании. Отметка живёт ОТДЕЛЬНОЙ таблицей, а не колонкой задачи:
    # колонка попала бы в `audit.change_log` под тем же `row_id`, и обнаружение
    # конфликта (`revert_conflict._CONFLICTS_SQL`) сочло бы напоминание чужой
    # правкой — то есть откат постановки задачи требовал бы подтверждения после
    # первого же напоминания.
    "app.task",
    "app.task_reminder",
    # 0023_agent_eval_case — кейс оценочного набора, положенный человеком
    # («это неверно», AUDIT-10). Отдельная таблица, а не поле у `app.action_log`:
    # журнал append-only и бессрочен, а кейс обратим («я передумал») и обязан
    # уходить вместе с откатом пометки. Колонки названы ключами
    # `worker/tests/fixtures/s4_cases.json` — экспорт «БД → JSON» обязан быть
    # переименованием ноля колонок, иначе форматы разойдутся на границе.
    "app.agent_eval_case",
    # 0024_agent_feed_triage — состояние разбора очереди «Что происходит»
    # (AUDIT-09). Отдельная таблица, а не колонка `app.action_log`: разрешённый
    # набор изменяемых колонок append-only-триггера (`outcome`, `finished_at`,
    # `undone_by`) — рубеж, который силён своей узостью, и расширять его ради
    # состояния интерфейса значило бы ослабить доказательство «журнал
    # append-only». Ключ — `(tenant_id, run_id)`: разбор адресует ХОД (P6-10),
    # потому что человек принимает ОДНО решение об одном ходе.
    "app.agent_feed_triage",
    # 0026_messenger — входящая половина фазы каналов: провенанс КАЖДОЙ реплики
    # мессенджера, включая шум. Калька `app.mail_message` с тремя названными
    # отличиями, из которых несущее — `body_offset`: письмо ЕСТЬ единица, а
    # сессия РАСТЁТ, и координата реплики внутри склеенного тела ретрофитом не
    # выводится ни при каких условиях (тот же класс, что `content_span.char_*`).
    "app.messenger_message",
    # 0026_messenger — конфиг канала тенанта. Таблица, а не переменная
    # окружения: продукт мультитенантный, и «канал включён» — свойство ТЕНАНТА,
    # а не процесса; переменная включила бы канал сразу всем или никому.
    # Прецедент — `app.mailbox`. Секрет живёт путём (`token_file`), значения
    # токена в схеме нет и не будет.
    "app.messenger_channel",
    # 0027_messenger_outbound — очередь исходящих реплик. Очередь в Postgres, а
    # не в JetStream: транспорт не сериализует отправку по чату и не помнит,
    # сколько сообщений ушло в этот чат за последнюю секунду. `attempts` и
    # `not_before` заведены ВМЕСТЕ с таблицей — замер D30 фазы 6 показал, что
    # ретрай без предела приезжает сам, если его не запретить.
    "app.outbound_message",
    # 0028_documents — метаданные документа клиента. Байты лежат в файловом
    # хранилище контура по пути от content-hash (D-08), в Postgres только то,
    # что участвует в предикате: хэш, размер, MIME, состояние разбора и отчёт.
    # `bytea` отвергнут отдельно — он раздул бы дампы и реплики ради данных,
    # которые никогда не спрашиваются `where`.
    "app.document",
    # 0028_documents — страницы разобранного документа. ИСХОДНИК ДЛЯ ПОКАЗА
    # (Экран 29), а не второй провенанс: адрес цитаты остаётся `span_id`
    # (D-14), и уникальности `(source_id, ord)` на `public.content_span`
    # по-прежнему нет — перепрогон разбора кладёт спаны РЯДОМ (D-17).
    "app.document_page",
    # 0030_document_fields — извлечённое из документа поле клиента (AGENT-22).
    # Первая таблица продукта, которую пишет АГЕНТ, и первая, у которой ссылка
    # на источник объявлена ОГРАНИЧЕНИЕМ (`span_id not null`, D-18): половина
    # утверждения живёт в валидаторе модели команды и уезжает в tool-схему,
    # половина — здесь и ловит всех, включая прямой SQL. Внешнего ключа на
    # `public.content_span` при этом НЕТ намеренно: фрагмент мог исчезнуть при
    # переиндексации, и строка обязана остаться — промах по адресу даёт
    # `SPAN_NOT_FOUND`, а не пропажу записанного факта.
    "app.document_field",
    # 0031_telephony — доменная строка звонка. Ключ идемпотентности —
    # `(tenant_id, call_id)`, где `call_id` есть значение `CHANNEL(linkedid)`, а
    # НЕ `Channel.id`: последний в ARI — это одно ПЛЕЧО, и входящий звонок на
    # внутренний номер порождает минимум два. Ключ по плечу создал бы две строки
    # истории на один разговор, и обе выглядели бы исправными.
    "app.call",
    # 0031_telephony — ВЕРСИЯ расшифровки, а не расшифровка. Перепрогон кладёт
    # НОВУЮ строку рядом со старой, потому что `span_id` заморожен на
    # `(source_id, ord, chunker_version)`, а выданная ссылка на фрагмент обязана
    # продолжать резолвиться. `ord_from`/`ord_to` заведены сразу и пусты: они
    # единственное, чем корпусный запрос отличит спаны текущей версии от прежних,
    # не получая `grant update` на append-only `public.content_span`.
    "app.call_transcript",
    # 0031_telephony — реплика расшифровки. `side` закрыт ДВУМЯ значениями:
    # сторона есть свойство ДОРОЖКИ раздельной записи (`MixMonitor` r()/t()), а не
    # догадка о голосе; третье значение открыло бы дверь диаризации по смешанному
    # файлу, запрещённой фазой прямым текстом.
    "app.call_reply",
    # 0049_call_tracks (план `12.1-13`, `D-09-14`) — дорожки записи звонка: по строке на
    # ПЛЕЧО (`side` из тех же двух значений, что у реплики). `app.call.recording_sha256`
    # остаётся адресом ПЕРВОЙ, скачиваемой дорожки; дочерняя таблица несёт ВСЕ дорожки,
    # и её видят расшифровка, сметание сроков, бэкап и перенос раскладки. Адрес второго
    # плеча в бессрочном `app.action_log.params` пережил бы срок хранения молча.
    "app.call_track",
    # 0031_telephony — конфиг телефонии тенанта: текст уведомления о записи
    # (152-ФЗ) и срок хранения. Таблица, а не переменная окружения, — прецедент
    # `app.mailbox` и `app.messenger_channel`: продукт мультитенантный, и оба
    # значения суть свойства ТЕНАНТА, а не процесса.
    "app.telephony_config",
    # 0035_pipeline_and_stages — воронка продаж. Отдельная таблица с ОДНОЙ
    # строкой на тенанта, а не перечисление стадий внутри `app.tenant`:
    # DEAL-02 требует настраиваемых СТАДИЙ, а решение 1 владельца закладывает
    # схему под многие воронки, чтобы вторая стала СТРОКОЙ, а не миграцией.
    "app.pipeline",
    # 0035_pipeline_and_stages — стадия воронки. Колонок `jsonb` у неё НЕТ и не
    # будет (решение 10 владельца): гейт `test_design_no_score.py` читает имена
    # колонок DDL и имена свойств OpenAPI, но не содержимое мешка, — значит
    # `{"probability": 0.7}` внутри `metadata jsonb` прошёл бы оба его узла
    # зелёными. У HubSpot, названного роадмапом референсом, это поле для сделок
    # ОБЯЗАТЕЛЬНО, то есть копирование формы внесло бы ровно то, что продукт
    # запретил трижды. `delete` прикладной роли не выдан: убирание — архивация.
    "app.stage",
    # 0036_deal — сделка. Сумма В РУБЛЯХ (единица — комментарием колонки и
    # узлом с пробой срывом), стадия ТОЙ ЖЕ воронки композитной ссылкой
    # (tenant_id, stage_id, pipeline_id), колонок `jsonb` ноль. `delete`
    # прикладной роли ВЫДАН — ради отката `deal.create`; `client_id` в
    # `update` вошёл ревизией `0039` (план `10-17`, `client.merge`) — номер
    # `0038` план называл до того, как его занял `0038_import_parsing_door`.
    "app.deal",
    # 0037_import_batch — предпросмотр импорта: доменная строка СО СРОКОМ
    # (аналога в дереве нет — три половины, `10-PATTERNS § 4.1`). Два `jsonb`
    # (`matched`, `errors`) — ЗАКОННОЕ исключение из решения 10 владельца,
    # довод первым разделом докстроки ревизии; `delete` прикладной роли ВЫДАН
    # под ОДНУ названную операцию — сметание просроченных (`corecrm sweep`).
    "app.import_batch",
    # 0040_duplicate_dismissal (план `10-18`) — пара карточек, про которую
    # человек сказал «это разные». ТАБЛИЦА, а не колонка и не флаг во
    # фронтенде: утверждение относится к ПАРЕ, а не к одной из сторон, и
    # очередь кандидатов, из которой отклонённое не уходит, очередью не
    # является (`AUDIT-09`). Пара нормализована `CHECK (left_id < right_id)`,
    # уникальность ЧАСТИЧНАЯ (`where revoked_at is null`) — иначе после отката
    # отклонить ту же пару второй раз было бы нечем. `delete` прикладной роли
    # НЕ выдан: компенсация — колоночный `update (revoked_at)`.
    "app.duplicate_dismissal",
    # 0044_contour_journal (план `11-09`) — журнал отказов контура: отказ,
    # который иначе виден только в логе контейнера, с компонентом, машинным
    # кодом и русской причиной. Строка СЫРАЯ (одно событие — одна строка,
    # группирует запрос `11-10`), код закрыт ФОРМОЙ `CHECK`-ом; `delete` прикладной
    # роли ВЫДАН под одну операцию — подрезку окна на записи; `update` не выдан.
    "app.contour_error",
    # 0045_tenant_config (план `12-07`) — конфигурация контура, объявленная
    # заказчиком (тема, класс по 41-ФЗ, слой): одна строка на контур, нет строки —
    # «ничего не объявлено», форма темы закрыта CHECK-ами, `zz_audit` на строке. И
    # байты логотипа с адресом по содержимому, сверенным CHECK-ом с хэшем:
    # неизменяемые (`select, insert`), не больше 262 144 байт, без аудита.
    "app.tenant_config",
    "app.tenant_logo",
    # 0055_task_board (план `12.2-01`) — этап доски задач контура: свои у контура, как
    # стадии воронки, ровно один финальный и всегда последний. Отдельная таблица, а не
    # строка `app.pipeline`: `_PIPELINE_SQL … limit 1` подменил бы доску сделок. `delete`
    # прикладной роли НЕ выдан: убирание — архивация (форма `0035`). Колонок `jsonb` ноль.
    "app.task_stage",
    # 0056_mcp_token — ключ внешнего агента к поверхности MCP: форма `app.session`, но срок
    # неизменяем, а `insert` и отзыв прикладной роли НЕ выданы — их делает глагол владельцем.
    "app.mcp_token",
}

#: Ревизия, стоящая ПЕРЕД ``0008_spans_scope``. Узел подсадки откатывается ровно
#: до неё: предмет проверки — обратная операция именно этой ревизии, а не всей
#: цепочки.
BEFORE_SPANS_SCOPE = "0007_archived_tax_id"

#: Два ПОСТОРОННИХ CHECK'а, подсаживаемых на ``app.index_state`` перед откатом.
#:
#: Оба стоят на колонках, к скоупу отношения не имеющих, и оба называют в тексте
#: определения слово, по которому ревизия ``0008`` искала свои констрейнты
#: подстрокой: один — ``client`` (его искал ``downgrade``), другой — ``person``
#: (его искал ``upgrade``). Пережить обязаны оба: одна проба покрыла бы только
#: одно направление.
#:
#: **Почему не ``skipped_without_client``, хотя именно эта колонка и есть живой
#: пример из ``02-REVIEW § WR-08``.** Её заводит ревизия ``0011``, и в обычной
#: цепочке её ``downgrade`` отрабатывает РАНЬШЕ ``0008`` — то есть колонка, а
#: вместе с ней и любой её CHECK, исчезает до того, как ``0008`` дойдёт до своего
#: поиска. Проба на ней была бы уничтожена посторонней ревизией и краснела бы
#: одинаково и до правки, и после. Случайная защита, которая сегодня прячет
#: выстрел, здесь снята намеренно: пробы стоят на колонках ревизии ``0003``,
#: доживающих до ``0008`` в обе стороны.
FOREIGN_CHECKS = {
    "index_state_engine_version_is_never_a_client_name": (
        "check (engine_version is null or engine_version <> 'client-layer')"
    ),
    "index_state_embed_model_version_is_never_a_person_name": (
        "check (embed_model_version is null or embed_model_version <> 'person-encoder')"
    ),
}

#: Колонки скоупа. Ровно их констрейнты ревизия ``0008`` имеет право снимать.
SCOPE_COLUMNS = ("scope_kind", "scope_id")

#: Ревизия, стоящая ПЕРЕД ``0016_action_provenance``. Узел провенанса
#: откатывается ровно до неё: предмет проверки — обратная операция именно этой
#: ревизии, а не всей цепочки (тот же приём, что у ``BEFORE_SPANS_SCOPE``).
BEFORE_ACTION_PROVENANCE = "0015_agent_run_blocker"

#: Что ревизия ``0016`` обязана оставить в схеме: колонка → (тип, nullable).
#:
#: Проверяется ЯВНО, а не только слепком: roundtrip сравнивает базу с самой
#: собой и был бы зелёным у ревизии, не сделавшей ничего. ``YES`` во второй
#: позиции — намеренно: журнал бессрочен (D-15), действия человека хода не имеют,
#: и ``NOT NULL`` потребовал бы backfill бессрочной таблицы.
PROVENANCE_COLUMNS: dict[tuple[str, str], tuple[str, str]] = {
    ("action_log", "run_id"): ("uuid", "YES"),
    ("action_log", "policy_revision"): ("integer", "YES"),
    ("agent_run", "trigger_action_id"): ("bigint", "YES"),
}

#: Частичные индексы ревизии ``0016``: имя → куски определения, обязанные в нём
#: быть. Предикат проверяется НАРАВНЕ с колонками: индекс без ``where`` — это
#: другой индекс, покрывающий весь бессрочный журнал, а не его агентскую часть.
PROVENANCE_INDEXES: dict[str, tuple[str, ...]] = {
    "action_log_run_ix": ("(tenant_id, run_id, id DESC)", "WHERE (run_id IS NOT NULL)"),
    "action_log_agent_ix": ("(tenant_id, id DESC)", "WHERE (actor_kind = 'agent'::text)"),
}

#: Ревизия, стоящая ПЕРЕД ``0017_agent_policy``. Тот же приём, что у
#: ``BEFORE_ACTION_PROVENANCE``: предмет проверки — обратная операция ИМЕННО
#: этой ревизии, а не проходимость всей цепочки до ``base``.
BEFORE_AGENT_POLICY = "0016_action_provenance"

#: Индексы ревизии ``0017``: имя → куски определения, обязанные в нём быть.
#:
#: **``DESC`` в ``agent_policy_current_ix`` проверяется наравне с колонками.**
#: Индекс по ``(tenant_id, revision)`` без ``desc`` — это ДРУГОЙ индекс: вопрос
#: «какая ревизия действует» задаётся как ``order by revision desc limit 1``, и
#: по возрастающему индексу он становится проходом по всей истории политики
#: тенанта вместо одного индексного шага.
#:
#: **Уникальность here per-tenant, и `(tenant_id, revision)` — её порядок тоже
#: часть предмета.** Глобальный unique по ``revision`` был бы каналом утечки
#: факта существования записи у чужого тенанта (``STACK.md`` §6).
POLICY_INDEXES: dict[str, tuple[str, ...]] = {
    "agent_policy_revision_uq": ("CREATE UNIQUE INDEX", "(tenant_id, revision)"),
    "agent_policy_current_ix": ("(tenant_id, revision DESC)",),
}

#: Ревизия, стоящая ПЕРЕД ``0018_agent_run_blockers_phase6``. Тот же приём и тот
#: же довод, что у ``BEFORE_AGENT_POLICY``.
BEFORE_PHASE6_BLOCKERS = "0017_agent_policy"

#: Ключи, которые ``CHECK`` обязан разрешать ПОСЛЕ ревизии ``0018``.
BLOCKERS_AFTER_0018 = frozenset(
    {
        "budget_model",
        "budget_commands",
        "budget_time",
        "cooldown",
        "depth",
        "unverified_fact",
        "out_of_scope",
        "model_down",
        "answer_unusable",
        "domain_rejected",
        "gated",
        "policy_denied",
        "not_confident",
    }
)

#: Ключи, которые ``CHECK`` разрешал ДО неё — то есть то, что оставила ``0015``
#: и чего не трогали ни ``0016``, ни ``0017``. Перечислены ЛИТЕРАЛОМ, а не
#: вычитанием четырёх новых из тринадцати: множество отката — самостоятельное
#: утверждение о базе, и вывод его из нового набора сделал бы узел зелёным при
#: ЛЮБОЙ ошибке в ``downgrade``, лишь бы она была симметрична ошибке в
#: ``upgrade``.
BLOCKERS_BEFORE_0018 = frozenset(
    {
        "budget_model",
        "budget_commands",
        "budget_time",
        "cooldown",
        "depth",
        "unverified_fact",
        "out_of_scope",
        "model_down",
        "answer_unusable",
    }
)

#: Ревизия, стоящая ПЕРЕД ``0019_agent_write_rights``. Тот же приём и тот же
#: довод, что у ``BEFORE_AGENT_POLICY``: предмет — обратная операция ИМЕННО этой
#: ревизии, а не проходимость всей цепочки.
BEFORE_AGENT_WRITE_RIGHTS = "0018_agent_run_blockers_phase6"

#: Права, которые ревизия ``0019`` выдаёт роли ``agent``. Перечислены здесь
#: литералом, а не импортом из ``DEFAULT_ROLES``: узел проверяет МИГРАЦИЮ, а
#: сверка миграции с тем же кодом, который она дублирует, была бы зелёной при
#: любой ошибке, лишь бы она была одинаковой в обоих местах.
AGENT_WRITE_RIGHTS = frozenset({"note:create", "client:update"})

#: Ревизия, стоящая ПЕРЕД ``0020_email_draft``. Тот же приём и тот же довод, что
#: у :data:`BEFORE_AGENT_WRITE_RIGHTS`: узел меряет обратную операцию ИМЕННО
#: этой ревизии.
BEFORE_EMAIL_DRAFT = "0019_agent_write_rights"

#: Права, которые ревизия ``0020`` выдаёт роли ``agent``. ``email:send`` здесь
#: НЕ описка: без права снятие ``email.send: deny`` не изменило бы ничего —
#: пришёл бы ``Forbidden``, — и объявленный рубеж политики был бы недоказуем
#: срывом. Довод целиком — в докстроке ревизии.
#:
#: Перечислены литералом, а не импортом из ``DEFAULT_ROLES``: узел проверяет
#: МИГРАЦИЮ, а сверка миграции с тем же кодом, который она дублирует, была бы
#: зелёной при любой ошибке, лишь бы она была одинаковой в обоих местах.
AGENT_DRAFT_RIGHTS = frozenset({"email:draft", "email:send"})

#: Право на черновик, которое ревизия ``0020`` довыдаёт РОЛЯМ ЛЮДЕЙ. Черновик
#: готовит не только агент: человек, у которого есть ``email:send``, тем более
#: может подготовить письмо и не отправить его.
HUMAN_DRAFT_RIGHT = "email:draft"

#: Ревизия, стоящая ПЕРЕД ``0021_client_brief``. Тот же приём и тот же довод,
#: что у :data:`BEFORE_EMAIL_DRAFT`: узел меряет обратную операцию ИМЕННО этой
#: ревизии, а не проходимость всей цепочки.
BEFORE_CLIENT_BRIEF = "0020_email_draft"

#: Куски, которые обязаны быть в ``comment on column public.client.brief``.
#: Комментарий проверяется, а не просто существование колонки: CLIENT-10 требует
#: буквально «предвычисленное саммари, не расчёт по запросу», и это утверждение
#: о СПОСОБЕ получения — то есть ровно то, что следующий читатель схемы обязан
#: прочитать в базе, а не вывести из имени колонки.
BRIEF_COMMENT_PIECES = ("CLIENT-10", "не расчёт по запросу")

#: Ревизия, стоящая ПЕРЕД ``0022_task``. Тот же приём и тот же довод, что у
#: :data:`BEFORE_CLIENT_BRIEF`: узел меряет обратную операцию ИМЕННО этой
#: ревизии, а не проходимость всей цепочки.
BEFORE_TASK = "0021_client_brief"

#: Сама ревизия задач. Показания узла прав снимаются на НЕЙ, а не на ``head``:
#: узел, читающий права после всей цепочки, краснеет от ЧУЖОЙ ревизии прав и не
#: говорит ничего про свою. Этот дефект уже случался дважды — у ``0019`` (чинил
#: план ``06-07``) и у ``0020`` (чинит этот план), — и оба раза он был не виден
#: до появления следующей ревизии прав.
TASK_REVISION = "0022_task"

#: Право, которое ревизия ``0022`` довыдаёт роли ``agent``. Ровно ОДНО:
#: ``task:close`` агенту не выдаётся, потому что закрывать чужие задачи — это
#: говорить «сделано» за человека, который делал.
AGENT_TASK_RIGHT = "task:create"

#: Права, которые получают ВСЕ роли людей. Перечислять их кодами честнее, чем
#: «все, кроме agent»: последнее выдало бы права любой роли, которую заведут
#: потом (форма ревизии ``0020`` дословно).
HUMAN_TASK_RIGHTS = frozenset({"task:create", "task:close"})

#: Ревизия, стоящая ПЕРЕД ``0023_agent_eval_case``. Тот же приём и тот же довод,
#: что у :data:`BEFORE_TASK`: узел меряет обратную операцию ИМЕННО этой ревизии,
#: а не проходимость всей цепочки.
BEFORE_AGENT_EVAL_CASE = "0022_task"

#: Сама ревизия оценочного набора. Показания узла прав снимаются на НЕЙ, а не на
#: ``head``: узел, читающий права после всей цепочки, краснеет от ЧУЖОЙ ревизии
#: прав и не говорит ничего про свою.
EVAL_CASE_REVISION = "0023_agent_eval_case"

#: Право, которое ревизия ``0023`` довыдаёт РОЛЯМ ЛЮДЕЙ — и только им.
#:
#: Агенту оно не выдаётся, и это решение, а не пропуск: обратная связь
#: существует ровно затем, чтобы её давал ЧЕЛОВЕК. Право у агента сделало бы
#: оценочный набор самооценкой модели — то есть прибором, который меряет сам
#: себя. Тот же довод, по которому ``task:close`` не достался агенту ревизией
#: ``0022``, только резче: там декоративное право закрывало бы чужую работу,
#: здесь — обнуляло бы смысл набора.
FEEDBACK_RIGHT = "agent_feedback:create"

#: Ревизия, стоящая ПЕРЕД ``0024_agent_feed_triage``. Тот же приём и тот же
#: довод, что у :data:`BEFORE_AGENT_EVAL_CASE`: узел меряет обратную операцию
#: ИМЕННО этой ревизии, а не проходимость всей цепочки.
BEFORE_AGENT_FEED_TRIAGE = "0023_agent_eval_case"

#: Сама ревизия очереди разбора. Показания узла прав снимаются на НЕЙ, а не на
#: ``head``: узел, читающий права после всей цепочки, краснеет от ЧУЖОЙ ревизии
#: прав и не говорит ничего про свою.
FEED_TRIAGE_REVISION = "0024_agent_feed_triage"

#: Право, которое ревизия ``0024`` довыдаёт РОЛЯМ ЛЮДЕЙ — и только им.
#:
#: Агенту оно не выдаётся, и это решение, а не пропуск: очередь существует ровно
#: затем, чтобы её разбирал ЧЕЛОВЕК. Право у агента сделало бы AUDIT-09
#: самоотчётом модели — то есть очередью, которая пустеет сама.
TRIAGE_RIGHT = "agent_feed:triage"

#: Ревизия, стоящая ПЕРЕД ``0025_digest_capability``. Тот же приём и тот же
#: довод, что у :data:`BEFORE_AGENT_FEED_TRIAGE`: узел меряет обратную операцию
#: ИМЕННО этой ревизии, а не проходимость всей цепочки.
BEFORE_DIGEST_CAPABILITY = "0024_agent_feed_triage"

#: Сама ревизия дайджеста. Показания узла прав снимаются на НЕЙ, а не на
#: ``head``.
DIGEST_REVISION = "0025_digest_capability"

#: Право, которое ревизия ``0025`` довыдаёт — И ТОЛЬКО РОЛИ ``agent``.
#:
#: Это первая ревизия прав фазы, направленная В ДРУГУЮ СТОРОНУ: ``0022``,
#: ``0023`` и ``0024`` выдавали права ролям ЛЮДЕЙ. Довод — предмет: дайджест
#: отправляет ПРОЦЕСС между ходами, а не человек кнопкой. Расписание — конфиг
#: поставки, а не пульт (правило A-09), экрана «разослать сейчас» нет, и право у
#: роли людей выглядело бы рубежом, ничего не ограничивая.
DIGEST_RIGHT = "digest:send"

#: Ревизия, стоящая ПЕРЕД ``0026_messenger``. Тот же приём и тот же довод, что у
#: :data:`BEFORE_DIGEST_CAPABILITY`: узел меряет обратную операцию ИМЕННО этой
#: ревизии, а не проходимость всей цепочки до ``base`` — последняя сегодня
#: непроходима по чужой причине (три известных красных, ``deferred-items.md``
#: фазы 6), и узел, зависящий от неё, мерил бы чужой мусор.
BEFORE_MESSENGER = "0025_digest_capability"

#: Ревизия, стоящая ПЕРЕД ``0027_messenger_outbound``. Тот же приём и тот же
#: довод, что у :data:`BEFORE_MESSENGER`: предмет узла — обратная операция
#: ИМЕННО этой ревизии, а не проходимость цепочки до ``base``.
BEFORE_OUTBOUND = "0026_messenger"

#: Ревизия, стоящая ПЕРЕД ``0029_document_feed_join``. Тот же приём и тот же
#: довод, что у :data:`BEFORE_MESSENGER`: узел меряет обратную операцию ИМЕННО
#: этой ревизии, а не проходимость цепочки до ``base``.
BEFORE_FEED_JOIN = "0028_documents"

#: Ревизия исходящей половины каналов: очередь, две двери забора и третья —
#: кросс-тенантного чтения конфига каналов, плюс право ``messenger:send``.
OUTBOUND_REVISION = "0027_messenger_outbound"

#: Право, которое ревизия ``0027`` довыдаёт СУЩЕСТВУЮЩИМ контурам.
#:
#: Направление — обратное ``0025``: его получают роли ЛЮДЕЙ и НЕ получает
#: ``agent``. Довод у самой ревизии: поверхности ``agent`` у команды нет вовсе,
#: и право у роли агента было бы не декоративным, а вводящим в заблуждение —
#: оно выглядело бы разрешением на то, чего команда не предлагает.
MESSENGER_SEND_RIGHT = "messenger:send"

#: Роли, которые право получают, и роль, которая НЕ получает. Кортежи, а не
#: перечисление по месту: узел утверждает обе стороны, и разошедшиеся копии
#: списка проверяли бы разные множества.
MESSENGER_SEND_ROLES = ("admin", "head", "manager")
MESSENGER_SEND_DENIED_ROLES = ("agent",)

#: Ревизия, стоящая ПЕРЕД ``0030_document_fields``. Тот же приём и тот же довод,
#: что у :data:`BEFORE_MESSENGER`.
BEFORE_DOCUMENT_FIELDS = "0029_document_feed_join"

#: Ревизия извлечённого поля: таблица, уникальный индекс, триггер аудита, RLS,
#: колоночный ``update`` и право ``document:update``.
DOCUMENT_FIELDS_REVISION = "0030_document_fields"

#: Право, которое ревизия ``0030`` довыдаёт СУЩЕСТВУЮЩИМ контурам.
#:
#: Направление — ТРЕТЬЕ из встречавшихся, и потому названо отдельно: ``0025``
#: отдавал право только агенту, ``0027`` — только людям, ``0030`` отдаёт
#: ОБОИМ. Довод у самой ревизии: у ``document.set_field`` поверхностей две, и
#: агенту право нужно ровно затем, чтобы его удерживала ПОЛИТИКА, а не
#: отсутствие права.
DOCUMENT_FIELD_RIGHT = "document:update"

#: Роли, которые право получают. Здесь их ЧЕТЫРЕ, и множества «получают» и «не
#: получают» впервые разошлись с парой ``0027``: отрицательной стороны у этой
#: ревизии нет вовсе, и сказать это надо вслух, а не оставить пустым кортежем,
#: который читается как забытый.
DOCUMENT_FIELD_ROLES = ("admin", "head", "manager", "agent")

Fingerprint = dict[str, list[tuple[str, ...]]]


def _fingerprint(conn: psycopg.Connection[TupleRow]) -> Fingerprint:
    """Слепок схемы: таблицы, колонки, индексы, политики, флаги RLS, гранты."""
    queries = {
        "tables": """
            select n.nspname, c.relname, c.relrowsecurity, c.relforcerowsecurity
              from pg_class c join pg_namespace n on n.oid = c.relnamespace
             where c.relkind = 'r' and n.nspname = any(%s)
             order by 1, 2
        """,
        "columns": """
            select table_schema, table_name, column_name, data_type, is_nullable
              from information_schema.columns
             where table_schema = any(%s)
             order by 1, 2, 3
        """,
        "indexes": """
            select schemaname, indexname, indexdef
              from pg_indexes where schemaname = any(%s) order by 1, 2
        """,
        "policies": """
            select schemaname, tablename, policyname, permissive, roles::text, qual, with_check
              from pg_policies where schemaname = any(%s) order by 1, 2, 3
        """,
        "grants": """
            select table_schema, table_name, grantee, privilege_type
              from information_schema.role_table_grants
             where table_schema = any(%s) and grantee = 'corecrm_app'
             order by 1, 2, 3, 4
        """,
    }
    return {
        name: [tuple(str(value) for value in row) for row in conn.execute(sql, (SCANNED_SCHEMAS,))]
        for name, sql in queries.items()
    }


def _plpgsql_functions(conn: psycopg.Connection[TupleRow]) -> list[tuple[str, str]]:
    """Тела всех рукописных функций наблюдаемых схем: полное имя → определение.

    :func:`_fingerprint` их НЕ видит — он читает таблицы, колонки, индексы,
    политики и гранты. Ревизия ``0016`` меняет две функции через
    ``create or replace``, и откат, вернувший колонки, но оставивший переписанное
    тело, прошёл бы слепок незамеченным: в базе осталась бы функция, вставляющая
    колонки, которых больше нет, — то есть ``begin_action``, падающая на первом
    же действии после отката.

    Отбор по ЯЗЫКУ, а не по схеме: в ``public`` живут C-функции расширения
    ``pg_trgm``, к рукописному SQL проекта отношения не имеющие, и их
    определения только зашумили бы сравнение.
    """
    return [
        (str(row[0]), str(row[1]))
        for row in conn.execute(
            """
            select n.nspname || '.' || p.proname, pg_get_functiondef(p.oid)
              from pg_proc p
              join pg_namespace n on n.oid = p.pronamespace
              join pg_language  l on l.oid = p.prolang
             where n.nspname = any(%s) and l.lanname = 'plpgsql'
             order by 1
            """,
            (SCANNED_SCHEMAS,),
        )
    ]


#: Слепок схемы плюс тела рукописных функций — то, что откат обязан вернуть.
SchemaState = tuple[Fingerprint, list[tuple[str, str]]]


def _rollback_states(
    migrated_db: str,
    before_revision: str,
    fingerprint: Callable[[psycopg.Connection[TupleRow]], Fingerprint] = _fingerprint,
) -> tuple[
    SchemaState,
    SchemaState,
    SchemaState,
    SchemaState,
]:
    """``(head, откат, повторный upgrade, эталон)`` для отката ОДНОЙ ревизии.

    Механика одна на все узлы отката, поэтому и живёт она в одном месте: до
    ревизии ``0017`` тело было скопировано в узел провенанса целиком, и вторая
    копия разошлась бы с первой ровно так же, как расходились копии списка
    уборки в ``seed`` (``01-10``) и копия словаря ``blocker`` в гейтах (``05-25``).

    **Эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе — оба слова существенны**, и
    разбор их обоих оставлен в докстроке
    :func:`test_the_provenance_revision_rolls_back_to_the_state_of_0015`: там он
    написан на живом примере, а не в общем виде. Коротко: «вернулось к N» и
    «вернулось к тому, что мы про N думаем» — разные утверждения; а путь
    «опустить общую базу до ``base``» разрушает данные соседних узлов сессии и
    вдобавок непроходим из-за чужого мусора (``deferred-items.md`` фазы 6).

    Ни одного ``assert`` здесь нет намеренно: помощник, падающий посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.
    Сравнивает вызывающий — после того, как база вернулась на ``head``.

    ``fingerprint`` — какой слепок снимать; по умолчанию :func:`_fingerprint`. Ревизия,
    чей откат меняет то, чего обычный слепок не видит (колоночные гранты, триггеры и их
    включённость, констрейнты, права на функции), передаёт расширенный —
    :func:`_catalog_fingerprint` (план ``12.2-02``). Механика при этом остаётся одна.
    """
    cfg = _alembic_config(migrated_db)

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        at_head = (fingerprint(connection), _plpgsql_functions(connection))

    command.downgrade(cfg, before_revision)
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        rolled_back = (fingerprint(connection), _plpgsql_functions(connection))

    command.upgrade(cfg, "head")
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        restored = (fingerprint(connection), _plpgsql_functions(connection))

    fresh = f"corecrm_ref_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        admin.execute(f'create database "{fresh}"')
    fresh_url = _swap_database(migrated_db, fresh)
    try:
        command.upgrade(_alembic_config(fresh_url), before_revision)
        with psycopg.connect(fresh_url, autocommit=True) as connection:
            reference = (fingerprint(connection), _plpgsql_functions(connection))
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as admin:
            admin.execute(f'drop database if exists "{fresh}" with (force)')

    return at_head, rolled_back, restored, reference


@pytest.fixture
def conn(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        yield connection


def test_upgrade_created_the_expected_shape(conn: psycopg.Connection[TupleRow]) -> None:
    """Схема существует в реальной БД, а не только в тексте ревизии."""
    schemas = {
        row[0]
        for row in conn.execute(
            "select nspname from pg_namespace where nspname in ('app', 'audit')"
        )
    }
    assert schemas == {"app", "audit"}

    tables = {
        f"{row[0]}.{row[1]}"
        for row in conn.execute(
            """
            select n.nspname, c.relname
              from pg_class c join pg_namespace n on n.oid = c.relnamespace
             where c.relkind = 'r' and n.nspname in ('app', 'audit')
            """
        )
    }
    assert tables == EXPECTED_TABLES

    version = conn.execute("select version_num from alembic_version").fetchone()
    assert version is not None
    assert version[0] == schema_head()


def test_every_table_has_rls_force_and_a_policy(conn: psycopg.Connection[TupleRow]) -> None:
    """Таблица без RLS/FORCE/политики — открытая дверь, добавленная по невнимательности.

    `alembic_version` исключается не косметически: служебная таблица Alembic
    живёт в сканируемой схеме `public`, RLS ей не нужна, и без исключения этот
    критерий красный с первой же волны.
    """
    bad = conn.execute(
        """
        select n.nspname || '.' || c.relname
          from pg_class c join pg_namespace n on n.oid = c.relnamespace
         where c.relkind = 'r'
           and n.nspname in ('public', 'app', 'audit')
           and c.relname <> 'alembic_version'
           and (not c.relrowsecurity
                or not c.relforcerowsecurity
                or (select count(*) from pg_policy p where p.polrelid = c.oid) = 0)
        """
    ).fetchall()
    assert bad == [], f"таблицы без полноценной RLS: {bad}"


def test_app_role_is_not_owner_and_cannot_bypass_rls(conn: psycopg.Connection[TupleRow]) -> None:
    """Владелец таблицы и BYPASSRLS обходят политики — значит роль приложения не тот и не то."""
    role = conn.execute(
        "select rolbypassrls, rolsuper from pg_roles where rolname = 'corecrm_app'"
    ).fetchone()
    assert role is not None, "роль corecrm_app не создана"
    assert role[0] is False, "corecrm_app имеет BYPASSRLS"
    assert role[1] is False, "corecrm_app — суперпользователь"

    owners = conn.execute(
        """
        select n.nspname || '.' || c.relname, pg_get_userbyid(c.relowner)
          from pg_class c join pg_namespace n on n.oid = c.relnamespace
         where c.relkind = 'r' and n.nspname in ('app', 'audit')
        """
    ).fetchall()
    assert owners, "таблиц не найдено — проверка владельца была бы вакуумной"
    assert all(owner != "corecrm_app" for _, owner in owners), owners


def test_guc_after_commit_is_empty_string_so_nullif_is_mandatory(migrated_db: str) -> None:
    """Assumption A3, проверенная на живом PostgreSQL 18.4.

    После `set_config(..., is_local => true)` и COMMIT кастомный GUC остаётся
    **пустой строкой**, а не SQL NULL. Значит `''::uuid` — ошибка, а не NULL, и
    `nullif(..., '')` в предикате политики обязателен: без него запрос вне
    контекста тенанта падал бы с ошибкой вместо fail-closed «ноль строк».
    """
    with psycopg.connect(migrated_db) as probe:
        probe.execute("select set_config('app.tenant_id', %s, true)", (str(uuid.uuid4()),))
        probe.commit()
        row = probe.execute(
            """
            select current_setting('app.tenant_id', true) is null,
                   current_setting('app.tenant_id', true),
                   nullif(current_setting('app.tenant_id', true), '') is null
            """
        ).fetchone()
        assert row is not None
        assert row[0] is False, "GUC оказался SQL NULL — предпосылка A3 изменилась"
        assert row[1] == "", f"ожидалась пустая строка, получено {row[1]!r}"
        assert row[2] is True
        probe.commit()

    with (
        psycopg.connect(migrated_db) as probe,
        pytest.raises(psycopg.errors.InvalidTextRepresentation),
    ):
        probe.execute("select ''::uuid").fetchone()


def test_double_migrate_is_noop(migrated_db: str) -> None:
    """Повторный upgrade head не трогает ни одной строки схемы."""
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        before = _fingerprint(connection)

    command.upgrade(_alembic_config(migrated_db), "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        after = _fingerprint(connection)

    assert before == after
    assert schema_revision(migrated_db) == schema_head()


def test_downgrade_upgrade_roundtrip(migrated_db: str) -> None:
    """downgrade base снимает всё, upgrade head возвращает ровно то же."""
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        before = _fingerprint(connection)

    cfg = _alembic_config(migrated_db)
    command.downgrade(cfg, "base")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        leftovers = connection.execute(
            "select nspname from pg_namespace where nspname in ('app', 'audit')"
        ).fetchall()
    assert leftovers == [], f"downgrade оставил схемы: {leftovers}"
    assert schema_revision(migrated_db) is None

    command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        after = _fingerprint(connection)

    assert before == after


def test_the_provenance_revision_left_its_columns_and_partial_indexes(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия ``0016`` оставила три колонки и два ЧАСТИЧНЫХ индекса.

    Узел положительный и потому обязательный: roundtrip ниже сравнивает базу
    саму с собой и был бы зелёным у ревизии, не сделавшей ничего. Здесь
    проверяется, что она сделала ровно объявленное.

    Предикаты индексов сверяются наравне с колонками. ``action_log_run_ix`` без
    ``where run_id is not null`` покрывал бы весь бессрочный журнал ради выборки
    по ходу, а ``action_log_agent_ix`` без ``where actor_kind = 'agent'`` был бы
    дубликатом уже существующего ``action_log_tenant_id_desc_idx`` ревизии
    ``0004`` — то есть вторым индексом на ту же пару колонок.
    """
    columns = {
        (str(row[0]), str(row[1])): (str(row[2]), str(row[3]))
        for row in conn.execute(
            """
            select table_name, column_name, data_type, is_nullable
              from information_schema.columns
             where table_schema = 'app'
               and (table_name, column_name) in
                   (('action_log', 'run_id'), ('action_log', 'policy_revision'),
                    ('agent_run', 'trigger_action_id'))
            """
        )
    }
    assert columns == PROVENANCE_COLUMNS, f"колонки провенанса разошлись с объявленными: {columns}"

    definitions = {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes"
            " where schemaname = 'app' and indexname = any(%s)",
            (list(PROVENANCE_INDEXES),),
        )
    }
    missing = sorted(set(PROVENANCE_INDEXES) - set(definitions))
    assert missing == [], f"ревизия 0016 не создала индексы: {missing}"
    for name, fragments in PROVENANCE_INDEXES.items():
        for fragment in fragments:
            assert fragment in definitions[name], (
                f"индекс {name} потерял «{fragment}»: {definitions[name]}"
            )


def test_the_provenance_revision_rolls_back_to_the_state_of_0015(migrated_db: str) -> None:
    """Откат ``0016`` возвращает базу к состоянию ``0015`` — вместе с ТЕЛАМИ функций.

    Эталон состояния ``0015`` строится ЗАНОВО и **в отдельной базе**. Оба слова
    существенны, и по разным причинам.

    *Заново* — потому что «вернулось к 0015» и «вернулось к тому, что мы про
    0015 думаем» — разные утверждения, и второе зелено даже при ``downgrade``,
    восстановившем функцию «примерно»: тела ревизии ``0004`` длинные, и
    расхождение в одной строке ``row(...)`` глазами не видно.

    *В отдельной* — потому что путь «опустить общую базу до ``base`` и поднять
    обратно» здесь неприменим дважды. Он **разрушает данные соседних узлов**
    сессии (``migrated_db`` сессионная), и он же **упирается в чужой мусор**:
    ``test_agent_api.seed_neighbour_with_a_fresh_run`` намеренно оставляет после
    себя тенант с ролью ``agent`` и БЕЗ роли ``manager``, а ``downgrade``
    ревизии ``0014`` переводит учётки агента на менеджера соединением с ролью
    ``manager`` — которого в том тенанте нет. Строка остаётся на роли ``agent``,
    ``delete from app.role where code = 'agent'`` падает ``ForeignKeyViolation``,
    и весь путь до ``base`` становится непроходимым (запись в
    ``deferred-items.md`` фазы 6). Чистая база от этого свободна по построению —
    и заодно эталон получается ЧИСТО ПРЯМОЙ миграцией, без единого отката,
    то есть самым сильным определением «состояния 0015», какое возможно.

    Приём не новый: ``test_migrate_check_exit_codes`` ниже заводит временную
    базу тем же способом и тем же ``_swap_database``.

    Все ``assert`` стоят ПОСЛЕ последнего ``upgrade`` намеренно: тест, упавший
    посередине цепочки, оставил бы недомигрированную базу всем последующим
    узлам сессии, и красным стал бы не он один.
    """
    at_head, rolled_back, restored, reference = _rollback_states(
        migrated_db, BEFORE_ACTION_PROVENANCE
    )

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_back[0] == reference[0], "downgrade 0016 оставил схему не в состоянии 0015"
    assert rolled_back[1] == reference[1], (
        "downgrade 0016 вернул колонки, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )
    assert restored == at_head, "повторный upgrade не вернул состояние head"


def test_the_policy_revision_left_its_table_and_its_two_indexes(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия ``0017`` создала таблицу политики, оба индекса и оба рубежа.

    Узел положительный и потому обязательный: узел отката ниже сравнивает базу
    саму с собой и был бы зелёным у ревизии, не сделавшей ничего.

    Проверяются ЧЕТЫРЕ независимых свойства, и ни одно не выводится из
    остальных: ``FORCE`` (без него владелец обходит политику), политика с
    ``WITH CHECK`` (``USING`` не покрывает INSERT), оба индекса вместе с
    порядком сортировки и BEFORE-триггер append-only. Форма записи — та же, что
    у ``PROVENANCE_INDEXES``: кусок определения обязан присутствовать
    ДОСЛОВНО, потому что индекс без ``DESC`` — это другой индекс.
    """
    flags = conn.execute(
        "select c.relrowsecurity, c.relforcerowsecurity"
        "  from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'app' and c.relname = 'agent_policy'"
    ).fetchone()
    assert flags is not None, "ревизия 0017 не создала app.agent_policy"
    assert flags[0] is True, "RLS на таблице политики не включена"
    assert flags[1] is True, "нет FORCE — владелец обходит политику тенанта"

    policies = {
        str(row[0]): (row[1], row[2])
        for row in conn.execute(
            "select policyname, qual, with_check from pg_policies"
            " where schemaname = 'app' and tablename = 'agent_policy'"
        )
    }
    assert "tenant_isolation" in policies, f"политика изоляции не найдена: {sorted(policies)}"
    using, with_check = policies["tenant_isolation"]
    assert using is not None and with_check is not None, (
        "политика без WITH CHECK фильтрует чтение и пропускает запись в чужой тенант"
    )

    definitions = {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes"
            " where schemaname = 'app' and indexname = any(%s)",
            (list(POLICY_INDEXES),),
        )
    }
    missing = sorted(set(POLICY_INDEXES) - set(definitions))
    assert missing == [], f"ревизия 0017 не создала индексы: {missing}"
    for name, fragments in POLICY_INDEXES.items():
        for fragment in fragments:
            assert fragment in definitions[name], (
                f"индекс {name} потерял «{fragment}»: {definitions[name]}"
            )

    triggers = {
        str(row[0])
        for row in conn.execute(
            "select t.tgname from pg_trigger t"
            "  join pg_class c on c.oid = t.tgrelid"
            "  join pg_namespace n on n.oid = c.relnamespace"
            " where not t.tgisinternal and n.nspname = 'app' and c.relname = 'agent_policy'"
        )
    }
    assert "aa_agent_policy_append_only" in triggers, (
        f"на таблице политики нет BEFORE-триггера append-only: {sorted(triggers)}"
    )


def test_the_policy_revision_rolls_back_to_the_state_of_0016(migrated_db: str) -> None:
    """Откат ``0017`` возвращает базу к состоянию ``0016``.

    Механика и её доводы — в докстроке узла провенанса выше и в
    :func:`_rollback_states`; здесь другой предмет и та же форма.

    Тела функций сверяются наравне со слепком, хотя ``0017`` ни одной
    существующей функции не переписывает: узел, проверяющий только то, что
    ревизия трогает СЕГОДНЯ, перестаёт краснеть в день, когда она начнёт
    трогать что-то ещё, — а ``create or replace`` в миграции слепком не виден
    (ровно этим и была куплена находка ``0016``).
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_AGENT_POLICY)

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_back[0] == reference[0], (
        "downgrade 0017 оставил схему не в состоянии 0016: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0017 вернул таблицы, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )
    assert restored == at_head, "повторный upgrade не вернул состояние head"


def _blocker_check(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Ключи, которые ДЕЙСТВУЮЩИЙ ``CHECK`` разрешает ``app.agent_run.blocker``.

    **Читается определение ограничения, а не слепок схемы, и это не придирка.**
    :func:`_fingerprint` видит таблицы, колонки, индексы, политики и гранты —
    и НЕ видит ``CHECK``. Узел отката, построенный на нём, был бы для ревизии
    ``0018`` вакуумным по построению: словарь причин остановки — это ровно
    ``CHECK`` и ничего кроме, и «слепок совпал» означало бы здесь «мы ничего не
    сравнили». Тот же приём и тот же довод, что у :func:`_index_state_checks`.

    Поиск идёт ПО КОЛОНКЕ (``conkey`` содержит ``attnum``), а не по имени: имя
    ограничению дал Postgres ревизией ``0014``, и предположение о нём сделало бы
    читателя молча пустым на кластере, где таблицу пересоздавали.
    """
    rows = conn.execute(
        """
        select pg_get_constraintdef(c.oid)
          from pg_constraint as c
          join pg_attribute  as a
            on a.attrelid = c.conrelid and a.attname = 'blocker'
         where c.conrelid = 'app.agent_run'::regclass
           and c.contype  = 'c'
           and a.attnum   = any (c.conkey)
        """
    ).fetchall()
    assert rows, (
        "у app.agent_run нет CHECK на колонке blocker: словарь причин остановки "
        "перестал быть закрытым в базе, и читатель, вернувший пустое множество, "
        "сделал бы узел отката зелёным молча"
    )
    return frozenset(re.findall(r"'([a-z_]+)'", " ".join(str(row[0]) for row in rows)))


def _blocker_is_accepted(conn: psycopg.Connection[TupleRow], blocker: str) -> bool:
    """Принимает ли база строку хода с этой причиной остановки.

    Ограничение проверяется ВСТАВКОЙ, а не только текстом определения: «CHECK
    перечисляет ключ» и «база принимает ход с этим ключом» — разные
    утверждения, и второе есть то, что происходит в бою внутри ``finish()``.

    Тенант заводится свой и убирается тут же: узел не имеет права оставить
    после себя строку с ключом фазы 6 — она сделала бы ``downgrade`` ревизии
    ``0018`` непроходимым для всех последующих узлов сессии.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"b-{tenant_id.hex[:12]}", "Контур словаря причин"),
    )
    try:
        try:
            conn.execute(
                "insert into app.agent_run"
                " (id, tenant_id, trigger_event_id, actor_id, outcome, blocker, finished_at)"
                " values (%s, %s, %s, %s, 'escalated', %s, now())",
                (uuid.uuid4(), tenant_id, uuid.uuid4(), uuid.uuid4(), blocker),
            )
        except psycopg.errors.CheckViolation:
            return False
        return True
    finally:
        conn.execute("delete from app.agent_run where tenant_id = %s", (tenant_id,))
        conn.execute("delete from app.tenant where id = %s", (tenant_id,))


def test_the_phase6_revision_opened_four_more_keys_of_the_closed_dictionary(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия ``0018`` довела словарь до ТРИНАДЦАТИ ключей — в самой базе.

    Узел положительный и потому обязательный: узел отката ниже сравнивает базу
    саму с собой и был бы зелёным у ревизии, не сделавшей ничего.

    Сверяется и текст ограничения, и ПОВЕДЕНИЕ: ключ, перечисленный в
    определении, но отвергнутый вставкой, означал бы второе ограничение рядом со
    старым — ровно тот исход, ради предотвращения которого ``0015`` и ``0018``
    ищут действующее ограничение по колонке, а не по имени.
    """
    assert _blocker_check(conn) == BLOCKERS_AFTER_0018, (
        f"CHECK словаря причин разошёлся с решением плана 06-06: только в базе "
        f"{sorted(_blocker_check(conn) - BLOCKERS_AFTER_0018)}, только в плане "
        f"{sorted(BLOCKERS_AFTER_0018 - _blocker_check(conn))}"
    )
    for blocker in ("domain_rejected", "gated", "policy_denied", "not_confident"):
        assert _blocker_is_accepted(conn, blocker), (
            f"CHECK перечисляет {blocker!r}, но база строку с ним не принимает — "
            f"на колонке стоит ВТОРОЕ ограничение рядом со старым"
        )
    assert not _blocker_is_accepted(conn, "policy_gated"), (
        "база приняла причину, которой в словаре нет: словарь перестал быть закрытым"
    )


def test_the_phase6_blocker_revision_rolls_back_to_the_state_of_0015(
    migrated_db: str, conn: psycopg.Connection[TupleRow]
) -> None:
    """Откат ``0018`` возвращает ``CHECK`` в редакцию, оставленную ``0015``.

    **Слепком схемы это НЕ проверяется**, поэтому и узел отдельный:
    :func:`_fingerprint` ``CHECK``-и не читает, и ``_rollback_states`` на этой
    ревизии сравнил бы базу с самой собой без единого различия — то есть был бы
    зелен и при ``downgrade``, не делающем ничего. Предмет здесь один и он
    читается напрямую: перечень ключей и то, что база по нему ОТКАЗЫВАЕТ.

    Наблюдения снимаются внутри ``try``, а все ``assert`` стоят ПОСЛЕ
    последнего ``upgrade``: узел, упавший посередине цепочки, оставил бы
    недомигрированную базу всем последующим узлам сессии — та же дисциплина, что
    у узлов отката ``0016`` и ``0017`` выше.
    """
    cfg = _alembic_config(migrated_db)
    at_head = _blocker_check(conn)
    try:
        command.downgrade(cfg, BEFORE_PHASE6_BLOCKERS)
        rolled_back = _blocker_check(conn)
        refused_after_rollback = not _blocker_is_accepted(conn, "domain_rejected")
        kept_after_rollback = _blocker_is_accepted(conn, "answer_unusable")
    finally:
        command.upgrade(cfg, "head")

    restored = _blocker_check(conn)

    assert schema_revision(migrated_db) == schema_head()
    assert at_head == BLOCKERS_AFTER_0018
    assert rolled_back == BLOCKERS_BEFORE_0018, (
        f"downgrade 0018 оставил CHECK не в редакции 0015: лишние "
        f"{sorted(rolled_back - BLOCKERS_BEFORE_0018)}, пропавшие "
        f"{sorted(BLOCKERS_BEFORE_0018 - rolled_back)}"
    )
    assert refused_after_rollback, (
        "после отката база всё ещё принимает ход с ключом фазы 6 — значит "
        "downgrade перечислил ключи, но действующее ограничение не сменил"
    )
    assert kept_after_rollback, (
        "откат 0018 унёс девятый ключ answer_unusable: downgrade обязан вернуть "
        "редакцию 0015, а не редакцию 0014"
    )
    assert restored == at_head, "повторный upgrade не вернул словарь в состояние head"


def _capabilities_of(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, code: str
) -> set[str]:
    """Права роли ``code`` у тенанта — прочитанные из ``app.role_capability``."""
    return {
        str(row[0])
        for row in conn.execute(
            "select rc.capability"
            "  from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s and r.code = %s",
            (tenant_id, code),
        )
    }


def _a_contour_without_the_phase6_rights(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0018``: агент без права записи.

    Именно такой контур и есть предмет backfill'а: новые тенанты берут права из
    ``DEFAULT_ROLES``, а существующим их не выдал бы никто. Роли и права
    вставляются РУКАМИ, а не сидом: сид читает ``DEFAULT_ROLES``, то есть уже
    исправленный код, — и узел проверял бы код вместо миграции.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"r-{tenant_id.hex[:12]}", "Контур до выдачи прав"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record",)),
        ("admin", "Админ", ("client:read",)),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_write_rights_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0019`` выдаёт права СУЩЕСТВУЮЩИМ тенантам — и снимает их откатом.

    **Права — ДАННЫЕ, а не код (Pitfall 8), и половины проверяются порознь.**
    ``app/defaults.py`` отвечает за НОВЫХ тенантов (онбординг и сид читают
    ``DEFAULT_ROLES``) и за актора ПРОЦЕССА агента, который строит набор из кода.
    Эта ревизия отвечает за тех, кто уже заведён: сид отработал, роли созданы, и
    декларация до них не доедет никогда. Узел на декларации живёт в
    ``test_agent_write.py`` и этот не дублирует — он про другую половину.

    Контур строится РУКАМИ в состоянии «до ``0019``»: вызвать сид значило бы
    прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный узел при
    ревизии, не делающей ничего.

    Все ``assert`` стоят ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.

    **Показания снимаются на ``0019``, а не на ``head``, и это правка плана
    ``06-07``.** До неё узел читал права после подъёма до ``head`` — то есть
    после ВСЕЙ цепочки, — и первая же следующая ревизия прав (``0020`` выдаёт
    агенту ``email:draft`` и ``email:send``) сделала бы его красным, не сказав
    ничего про ``0019``. Предмет узла — обратная операция ИМЕННО этой ревизии,
    значит и подъём обязан останавливаться на ней.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_AGENT_WRITE_RIGHTS)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_phase6_rights(connection)
            before_agent = _capabilities_of(connection, tenant_id, "agent")
            before_admin = _capabilities_of(connection, tenant_id, "admin")
        command.upgrade(cfg, BEFORE_EMAIL_DRAFT)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after_agent = _capabilities_of(connection, tenant_id, "agent")
            after_admin = _capabilities_of(connection, tenant_id, "admin")
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_AGENT_WRITE_RIGHTS)
            rolled_agent = _capabilities_of(connection, tenant_id, "agent")
            rolled_admin = _capabilities_of(connection, tenant_id, "admin")
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert before_agent == {"agent_run:record"}, (
        f"контур собран не в состоянии «до 0019»: {sorted(before_agent)}"
    )
    assert not (AGENT_WRITE_RIGHTS & before_agent), before_agent
    assert after_agent == {"agent_run:record"} | AGENT_WRITE_RIGHTS, (
        f"ревизия 0019 не довыдала права существующему тенанту: {sorted(after_agent)}"
    )
    assert after_admin == before_admin | {"agent_policy:update"}, (
        f"ревизия 0019 не довыдала admin право менять политику: {sorted(after_admin)}"
    )
    assert rolled_agent == before_agent, (
        f"downgrade 0019 оставил агенту право записи: {sorted(rolled_agent)}. "
        f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
    )
    assert rolled_admin == before_admin, (
        f"downgrade 0019 оставил admin право: {sorted(rolled_admin)}"
    )


def _a_contour_without_the_draft_rights(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0019``: права записи есть, черновика нет.

    Четыре роли, а не две: ``email:draft`` едет и агенту, и КАЖДОЙ роли людей, и
    контур из двух ролей оставил бы половину миграции непроверенной — забытый
    код роли выглядел бы зелёным.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"d-{tenant_id.hex[:12]}", "Контур до черновика"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record", "note:create", "client:update")),
        ("admin", "Админ", ("client:read", "email:send")),
        ("head", "Руководитель", ("client:read", "email:send")),
        ("manager", "Менеджер", ("client:read", "email:send")),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_draft_revision_grants_the_draft_right_and_the_named_send_right(
    migrated_db: str,
) -> None:
    """Ревизия ``0020``: черновик — всем, отправка — агенту НАМЕРЕННО.

    **``email:send`` агенту — не описка, и узел существует ради этого.** Без
    права снятие ``email.send: deny`` из дефолтной политики не изменило бы
    ничего: пришёл бы ``Forbidden``, то есть отказ по ПРАВАМ, — и объявленный
    рубеж политики был бы недоказуем срывом. Прибор обязан мерить то, что
    заявлен мерить: право есть, запрещает политика, и запрет краснеет при
    снятии (``test_email_draft.py``).

    Форма узла — ``test_the_write_rights_revision_backfills_existing_contours``
    дословно, и показания снимаются на ``0020``, а не на ``head``: предмет —
    обратная операция ИМЕННО этой ревизии.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_EMAIL_DRAFT)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_draft_rights(connection)
            before = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        # Показания снимаются на `0020`, а не на `head`. **Правка плана
        # `06-11`, и она чинит тот же дефект, который план `06-07` уже чинил у
        # соседнего узла — но починил только у него.** Здесь `after` читался
        # после подъёма до `head`, то есть после ВСЕЙ цепочки; пока следующие
        # ревизии прав не выдавали, узел был зелен. Первая же, которая выдала
        # (`0022` даёт агенту `task:create`), покрасила его — не сказав ничего
        # про `0020`. Предмет узла — обратная операция ИМЕННО этой ревизии,
        # значит и подъём обязан на ней останавливаться.
        command.upgrade(cfg, BEFORE_CLIENT_BRIEF)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_EMAIL_DRAFT)
            rolled = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert not (AGENT_DRAFT_RIGHTS & before["agent"]), (
        f"контур собран не в состоянии «до 0020»: {sorted(before['agent'])}"
    )
    assert after["agent"] == before["agent"] | AGENT_DRAFT_RIGHTS, (
        f"ревизия 0020 не довыдала агенту обе capability: {sorted(after['agent'])}. "
        f"email:send среди них НАМЕРЕННО — без него рубеж политики недоказуем срывом"
    )
    for code in ("admin", "head", "manager"):
        assert after[code] == before[code] | {HUMAN_DRAFT_RIGHT}, (
            f"ревизия 0020 не довыдала роли {code} право на черновик: {sorted(after[code])}"
        )
    for code, capabilities in rolled.items():
        assert capabilities == before[code], (
            f"downgrade 0020 оставил роли {code} лишние права: {sorted(capabilities)}. "
            f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
        )


def test_the_brief_revision_added_one_nullable_column_and_named_the_requirement(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия ``0021``: одна колонка ``public.client.brief jsonb null`` и её комментарий.

    **``null`` означает «блока нет», а не «блок пустой», и разница наблюдаема:**
    карточка без блока не рисует его вовсе (``06-UI-SPEC`` D-72), а блок с
    пустыми строками нарисовала бы заголовок без содержимого. Поэтому колонка
    объявлена ``nullable`` намеренно, а не «пока так».

    Комментарий проверяется наравне с типом. Требование CLIENT-10 говорит о
    СПОСОБЕ получения («предвычисленное саммари, не расчёт по запросу»), и
    утверждение о способе обязано жить там, где его прочитает следующий автор
    запроса, — в схеме, а не в плане, который к тому времени будет закрыт.
    """
    row = conn.execute(
        "select c.data_type, c.is_nullable,"
        "       col_description(('public.' || c.table_name)::regclass, c.ordinal_position)"
        "  from information_schema.columns c"
        " where c.table_schema = 'public' and c.table_name = 'client'"
        "   and c.column_name = 'brief'"
    ).fetchone()
    assert row is not None, "ревизия 0021 не добавила public.client.brief"
    data_type, nullable, comment = str(row[0]), str(row[1]), str(row[2] or "")
    assert data_type == "jsonb", f"brief объявлена {data_type!r}, а не jsonb"
    assert nullable == "YES", (
        "brief объявлена not null: «блока нет» стало неотличимо от «блок пустой»"
    )
    missing = [piece for piece in BRIEF_COMMENT_PIECES if piece not in comment]
    assert missing == [], (
        f"comment on column public.client.brief не называет требование дословно: "
        f"не хватает {missing}; сам комментарий — {comment!r}"
    )


def test_the_brief_revision_rolls_back_to_the_state_of_0020(migrated_db: str) -> None:
    """Откат ``0021`` возвращает базу к состоянию ``0020``.

    Форма и довод — ``test_the_policy_revision_rolls_back_to_the_state_of_0016``
    дословно: эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе, потому что «вернулось к
    ``0020``» и «вернулось к тому, что мы про ``0020`` думаем» — разные
    утверждения.

    У этой ревизии откат ДЕШЁВ и полон, в отличие от пятого значения закрытого
    словаря ``public.history_event.source_kind``, которое план ``06-07``
    отверг ровно по обратной причине: колонку можно снять вместе с данными, а
    строки бессрочной append-only ленты — нечем.
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_CLIENT_BRIEF)

    assert schema_revision(migrated_db) == schema_head()
    assert restored == at_head, "повторный upgrade не восстановил схему 0021"
    assert rolled_back[0] == reference[0], (
        "downgrade 0021 оставил схему не в состоянии 0020: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0021 вернул таблицы, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def _index_state_checks(conn: psycopg.Connection[TupleRow]) -> dict[str, str]:
    """Все CHECK'и ``app.index_state``: имя → текст определения."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            """
            select con.conname, pg_get_constraintdef(con.oid)
              from pg_constraint con
             where con.conrelid = 'app.index_state'::regclass
               and con.contype = 'c'
            """
        )
    }


def _scope_checks(conn: psycopg.Connection[TupleRow]) -> dict[str, str]:
    """CHECK'и, стоящие на колонках скоупа. Отбор — по колонке, а не по тексту."""
    return {
        str(row[0]): str(row[1])
        for row in conn.execute(
            """
            select con.conname, pg_get_constraintdef(con.oid)
              from pg_constraint con
             where con.conrelid = 'app.index_state'::regclass
               and con.contype = 'c'
               and exists (
                 select 1
                   from pg_attribute att
                  where att.attrelid = con.conrelid
                    and att.attnum = any(con.conkey)
                    and att.attname = any(%s)
               )
            """,
            (list(SCOPE_COLUMNS),),
        )
    }


def test_the_scope_rollback_spares_a_foreign_check_that_merely_says_client(
    migrated_db: str,
) -> None:
    """WR-08: откат ``0008`` снимает свои два констрейнта и не трогает чужие.

    **Почему без подсадки этой проверки не существует.** Сегодня на
    ``app.index_state`` нет ни одного постороннего CHECK'а, в тексте которого
    встречается ``client`` или ``person``, — поэтому
    ``test_downgrade_upgrade_roundtrip`` зелен и означает ровно то, что означал
    бы на пустой таблице: проверял бы отсутствие того, чего и так нет.
    Констрейнты подсаживаются здесь именно затем, чтобы у выстрела появилась
    мишень.

    **Что именно ловится.** ``_drop_scope_checks`` искал констрейнты ПОДСТРОКОЙ
    в тексте определения. Слово ``client`` встречается в имени колонки
    ``skipped_without_client`` (ревизия ``0011``), слово ``person`` — в любом
    поле, называющем контактное лицо. Первый же естественный
    ``check (skipped_without_client >= 0)`` делал бы откат ревизии, несущей
    RESTRICTIVE-политику видимости ``ACCESS-05``, разрушительным и молчаливым.

    Обе стороны проверяются одним циклом: ``downgrade`` искал ``client``,
    ``upgrade`` ищет ``person``, поэтому пробы две и уцелеть обязаны обе.
    """
    cfg = _alembic_config(migrated_db)

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        for name, definition in FOREIGN_CHECKS.items():
            connection.execute(f"alter table app.index_state add constraint {name} {definition}")
        planted = _index_state_checks(connection)
        scope_before = _scope_checks(connection)

    # Защита от вакуумности: если подсадка не состоялась или отбор по колонке
    # ничего не нашёл, узел обязан краснеть здесь, а не «пройти» ниже.
    assert set(FOREIGN_CHECKS) <= set(planted), (
        f"подсадка не состоялась — на таблице только {sorted(planted)}"
    )
    assert len(scope_before) == 2, (
        f"констрейнтов на колонках скоупа {len(scope_before)}, ожидалось два: "
        f"{sorted(scope_before)}"
    )
    assert all("client" in definition for definition in scope_before.values()), scope_before

    try:
        command.downgrade(cfg, BEFORE_SPANS_SCOPE)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after_downgrade = _index_state_checks(connection)
            scope_after_downgrade = _scope_checks(connection)

        command.upgrade(cfg, "head")
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after_upgrade = _index_state_checks(connection)
            scope_after_upgrade = _scope_checks(connection)
    finally:
        command.upgrade(cfg, "head")
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            for name in FOREIGN_CHECKS:
                connection.execute(f"alter table app.index_state drop constraint if exists {name}")

    survived_down = sorted(set(FOREIGN_CHECKS) & set(after_downgrade))
    assert survived_down == sorted(FOREIGN_CHECKS), (
        "откат 0008 снёс посторонний CHECK: уцелели "
        f"{survived_down}, на таблице {sorted(after_downgrade)}"
    )
    survived_up = sorted(set(FOREIGN_CHECKS) & set(after_upgrade))
    assert survived_up == sorted(FOREIGN_CHECKS), (
        "накат 0008 снёс посторонний CHECK: уцелели "
        f"{survived_up}, на таблице {sorted(after_upgrade)}"
    )

    # Своё ревизия при этом снимает и ставит по-прежнему: после отката скоуп
    # называется `person`, после наката — снова `client`. Иначе «ничего не
    # тронуто» означало бы, что ревизия перестала работать вовсе.
    assert len(scope_after_downgrade) == 2, sorted(scope_after_downgrade)
    assert all("person" in value for value in scope_after_downgrade.values()), scope_after_downgrade
    assert scope_after_upgrade == scope_before, (
        f"форма констрейнтов скоупа после цикла разошлась: "
        f"было {scope_before}, стало {scope_after_upgrade}"
    )


def _swap_database(url: str, database: str) -> str:
    """Подменить имя базы в DSN, сохранив всё остальное."""
    head, sep, tail = url.rpartition("/")
    assert sep, url
    query = tail.partition("?")[2]
    return f"{head}/{database}" + (f"?{query}" if query else "")


def test_migrate_check_exit_codes(migrated_db: str) -> None:
    """`migrate --check` — ненулевой код на непроапгрейженной БД, нулевой после migrate."""
    fresh = f"corecrm_check_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        admin.execute(f'create database "{fresh}"')
    fresh_url = _swap_database(migrated_db, fresh)

    def run(*args: str) -> int:
        return subprocess.run(
            [sys.executable, "-m", "corecrm.cli", "--database-url", fresh_url, *args],
            capture_output=True,
            check=False,
        ).returncode

    try:
        assert run("migrate", "--check") != 0, "check на пустой БД обязан быть ненулевым"
        assert run("migrate") == 0
        assert run("migrate", "--check") == 0
    finally:
        with psycopg.connect(migrated_db, autocommit=True) as admin:
            admin.execute(f'drop database if exists "{fresh}" with (force)')


def _a_contour_without_the_task_rights(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0021``: задач не умеет никто.

    Четыре роли, а не две: ``task:create`` едет и агенту, и КАЖДОЙ роли людей, а
    ``task:close`` — только людям. Контур из двух ролей оставил бы половину
    миграции непроверенной, и забытый код роли выглядел бы зелёным (форма
    ``_a_contour_without_the_draft_rights`` дословно).
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур до задач"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record", "note:create", "client:update")),
        ("admin", "Админ", ("client:read", "email:draft")),
        ("head", "Руководитель", ("client:read", "email:draft")),
        ("manager", "Менеджер", ("client:read", "email:draft")),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_task_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0022``: постановка — всем, закрытие — только людям.

    **Половина ВТОРАЯ права, и она отвечает за СУЩЕСТВУЮЩИЕ контуры.** Первая —
    ``app/defaults.py``: оттуда права берут онбординг, сид и актор ПРОЦЕССА
    агента, который строит набор В КОДЕ. У заведённого раньше тенанта сид уже
    отработал, роли созданы, и декларация до него не доедет никогда. Узел на
    декларации живёт в ``test_tasks.py`` и этот его не дублирует — он про другую
    половину.

    **``task:close`` агенту не выдаётся, и это проверяется ИМЕНЕМ.** Право
    закрывать чужие задачи означало бы, что «сделано» говорит не тот, кто делал;
    выданное «за компанию», оно выглядело бы как рубеж, ничего не ограничивая.

    Контур строится РУКАМИ в состоянии «до ``0022``»: вызвать сид значило бы
    прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный узел при
    ревизии, не делающей ничего. Показания снимаются на ``0022``, а не на
    ``head``: предмет — обратная операция ИМЕННО этой ревизии.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_TASK)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_task_rights(connection)
            before = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        command.upgrade(cfg, TASK_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_TASK)
            rolled = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert not (HUMAN_TASK_RIGHTS & before["agent"]), (
        f"контур собран не в состоянии «до 0022»: {sorted(before['agent'])}"
    )
    assert after["agent"] == before["agent"] | {AGENT_TASK_RIGHT}, (
        f"ревизия 0022 выдала агенту не то: {sorted(after['agent'])}. "
        f"task:close агенту не выдаётся — закрывать чужие задачи он не должен"
    )
    for code in ("admin", "head", "manager"):
        assert after[code] == before[code] | HUMAN_TASK_RIGHTS, (
            f"ревизия 0022 не довыдала роли {code} обе capability: {sorted(after[code])}"
        )
    for code, capabilities in rolled.items():
        assert capabilities == before[code], (
            f"downgrade 0022 оставил роли {code} лишние права: {sorted(capabilities)}. "
            f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
        )


def test_the_task_revision_rolls_back_to_the_state_of_0021(migrated_db: str) -> None:
    """Откат ``0022`` возвращает базу к состоянию ``0021``.

    Форма и довод — ``test_the_brief_revision_rolls_back_to_the_state_of_0020``
    дословно: эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе, потому что «вернулось к
    ``0021``» и «вернулось к тому, что мы про ``0021`` думаем» — разные
    утверждения.

    Откат здесь полон и дёшев: обе таблицы снимаются вместе со своими строками,
    а бессрочная ``app.action_log`` не трогается и трогаться не может (D-15) —
    задача уходит, след её постановки остаётся.
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_TASK)

    assert schema_revision(migrated_db) == schema_head()
    assert restored == at_head, "повторный upgrade не восстановил схему 0022"
    assert rolled_back[0] == reference[0], (
        "downgrade 0022 оставил схему не в состоянии 0021: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0022 вернул таблицы, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def test_the_open_task_index_serves_both_bands_of_the_screen(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """ОДИН частичный индекс закрывает и «просроченные», и «на сегодня».

    План просил два индекса и разрешил обойтись одним, если один закрывает оба
    запроса, — с условием записать это. Записано: обе полосы экрана 21
    отбираются одним предикатом ``closed_at is null`` и одним диапазоном по
    ``due_at``, различаясь только границей внутри диапазона, — то есть второй
    индекс был бы копией первого с другим комментарием.

    Проверяется СОСТАВ индексов таблицы, а не план запроса: план зависит от
    статистики (на пустой таблице Postgres выберет seq scan при любом индексе), а
    предмет узла — что второго индекса не завели.
    """
    indexes = {
        str(row[0]): str(row[1])
        for row in conn.execute(
            "select indexname, indexdef from pg_indexes"
            " where schemaname = 'app' and tablename = 'task'"
        )
    }
    assert "task_tenant_due_open_ix" in indexes, f"индексы задачи: {sorted(indexes)}"
    definition = indexes["task_tenant_due_open_ix"]
    assert "closed_at IS NULL" in definition, (
        f"индекс не частичный — закрытые задачи растят его вечно: {definition}"
    )
    assert "due_at" in definition and "tenant_id" in definition, definition
    by_due = [name for name, ddl in indexes.items() if "due_at" in ddl]
    assert by_due == ["task_tenant_due_open_ix"], (
        f"индексов по сроку больше одного: {sorted(by_due)}. Обе полосы экрана 21 "
        f"отбираются одним диапазоном, и второй индекс был бы копией первого"
    )


def _a_contour_without_the_feedback_right(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0022``: помечать неверным не умеет никто.

    Четыре роли, а не три: право едет ТОЛЬКО людям, и контур без роли ``agent``
    оставил бы непроверенной ровно ту половину миграции, которая ничего не
    делает намеренно. Форма — ``_a_contour_without_the_task_rights`` дословно.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур до обратной связи"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record", "note:create", "task:create")),
        ("admin", "Админ", ("client:read", "task:close")),
        ("head", "Руководитель", ("client:read", "task:close")),
        ("manager", "Менеджер", ("client:read", "task:close")),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_eval_case_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0023``: право пометки — людям, агенту НИ ОДНОГО.

    **Половина ВТОРАЯ права, и она отвечает за СУЩЕСТВУЮЩИЕ контуры.** Первая —
    ``app/defaults.py``: оттуда права берут онбординг, сид и актор ПРОЦЕССА
    агента, который строит набор В КОДЕ. У заведённого раньше тенанта сид уже
    отработал, роли созданы, и декларация до него не доедет никогда. Узел на
    декларации живёт в ``test_agent_feedback.py`` и этот его не дублирует — он
    про другую половину, и красит его снятие ИМЕННО миграции данных.

    Контур строится РУКАМИ в состоянии «до ``0023``»: вызвать сид значило бы
    прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный узел при
    ревизии, не делающей ничего.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_AGENT_EVAL_CASE)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_feedback_right(connection)
            before = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        command.upgrade(cfg, EVAL_CASE_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_AGENT_EVAL_CASE)
            rolled = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert FEEDBACK_RIGHT not in before["admin"], (
        f"контур собран не в состоянии «до 0023»: {sorted(before['admin'])}"
    )
    assert after["agent"] == before["agent"], (
        f"ревизия 0023 выдала агенту право обратной связи: {sorted(after['agent'])}. "
        f"Набор, который модель наполняет сама, меряет сам себя"
    )
    for code in ("admin", "head", "manager"):
        assert after[code] == before[code] | {FEEDBACK_RIGHT}, (
            f"ревизия 0023 не довыдала роли {code} право пометки: {sorted(after[code])}"
        )
    for code, capabilities in rolled.items():
        assert capabilities == before[code], (
            f"downgrade 0023 оставил роли {code} лишние права: {sorted(capabilities)}. "
            f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
        )


def test_the_eval_case_revision_rolls_back_to_the_state_of_0022(migrated_db: str) -> None:
    """Откат ``0023`` возвращает базу к состоянию ``0022``.

    Форма и довод — ``test_the_task_revision_rolls_back_to_the_state_of_0021``
    дословно: эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе, потому что «вернулось к
    ``0022``» и «вернулось к тому, что мы про ``0022`` думаем» — разные
    утверждения.
    """
    at_head, rolled_back, restored, reference = _rollback_states(
        migrated_db, BEFORE_AGENT_EVAL_CASE
    )

    assert schema_revision(migrated_db) == schema_head()
    assert restored == at_head, "повторный upgrade не восстановил схему 0023"
    assert rolled_back[0] == reference[0], (
        "downgrade 0023 оставил схему не в состоянии 0022: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0023 вернул таблицы, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def test_the_columns_of_a_case_are_the_keys_of_the_golden_set(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Пять колонок названы ключами ``s4_cases.json``, и ``group`` — одна из них.

    ``group`` — зарезервированное слово PostgreSQL, поэтому колонка с таким
    именем существует только в кавычках. Имя выбрано сознательно: экспорт «БД →
    JSON» обязан быть переименованием ноля колонок, а любое переименование на
    этой границе и есть место, где два набора разойдутся формой и перестанут
    быть сравнимыми.
    """
    columns = {
        str(row[0]): (str(row[1]), str(row[2]))
        for row in conn.execute(
            "select column_name, data_type, is_nullable from information_schema.columns"
            " where table_schema = 'app' and table_name = 'agent_eval_case'"
        )
    }
    for name in ("group", "text", "why"):
        assert columns.get(name, ("", ""))[0] == "text", f"колонки {name} нет или она не text"
        assert columns[name][1] == "NO", f"{name} допускает NULL — кейс без него не кейс"
    assert columns["expected_tool"] == ("text", "YES")
    assert columns["expected_args"] == ("jsonb", "YES"), (
        "аргументы правильного ответа обязаны лежать документом, а не строкой: "
        "форма золотого набора — объект, и текстовая колонка развалила бы сверку"
    )
    assert columns["action_id"][0] == "bigint", "ссылка на журнал сменила тип"


def _a_contour_without_the_triage_right(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0023``: разбирать очередь не умеет никто.

    Четыре роли, а не три: право едет ТОЛЬКО людям, и контур без роли ``agent``
    оставил бы непроверенной ровно ту половину миграции, которая ничего не
    делает намеренно. Форма — ``_a_contour_without_the_feedback_right`` дословно.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур до очереди разбора"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record", "note:create", "task:create")),
        ("admin", "Админ", ("client:read", "agent_feedback:create")),
        ("head", "Руководитель", ("client:read", "agent_feedback:create")),
        ("manager", "Менеджер", ("client:read", "agent_feedback:create")),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_feed_triage_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0024``: право разбора — людям, агенту НИ ОДНОГО.

    **Половина ВТОРАЯ права, и она отвечает за СУЩЕСТВУЮЩИЕ контуры.** Первая —
    ``app/defaults.py``: оттуда права берут онбординг, сид и актор ПРОЦЕССА
    агента, который строит набор В КОДЕ. У заведённого раньше тенанта сид уже
    отработал, роли созданы, и декларация до него не доедет никогда. Узел на
    декларации живёт в ``test_agent_feed_queue.py`` и этот его не дублирует — он
    про другую половину, и красит его снятие ИМЕННО миграции данных.

    Контур строится РУКАМИ в состоянии «до ``0024``»: вызвать сид значило бы
    прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный узел при
    ревизии, не делающей ничего.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_AGENT_FEED_TRIAGE)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_triage_right(connection)
            before = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        command.upgrade(cfg, FEED_TRIAGE_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_AGENT_FEED_TRIAGE)
            rolled = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert TRIAGE_RIGHT not in before["admin"], (
        f"контур собран не в состоянии «до 0024»: {sorted(before['admin'])}"
    )
    assert after["agent"] == before["agent"], (
        f"ревизия 0024 выдала агенту право разбора: {sorted(after['agent'])}. "
        f"Очередь, которую модель разбирает сама, разбором не является"
    )
    for code in ("admin", "head", "manager"):
        assert after[code] == before[code] | {TRIAGE_RIGHT}, (
            f"ревизия 0024 не довыдала роли {code} право разбора: {sorted(after[code])}"
        )
    for code, capabilities in rolled.items():
        assert capabilities == before[code], (
            f"downgrade 0024 оставил роли {code} лишние права: {sorted(capabilities)}. "
            f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
        )


def test_the_feed_triage_revision_rolls_back_to_the_state_of_0023(migrated_db: str) -> None:
    """Откат ``0024`` возвращает базу к состоянию ``0023``.

    Форма и довод — ``test_the_eval_case_revision_rolls_back_to_the_state_of_0022``
    дословно: эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе, потому что «вернулось к
    ``0023``» и «вернулось к тому, что мы про ``0023`` думаем» — разные
    утверждения.
    """
    at_head, rolled_back, restored, reference = _rollback_states(
        migrated_db, BEFORE_AGENT_FEED_TRIAGE
    )

    assert schema_revision(migrated_db) == schema_head()
    assert restored == at_head, "повторный upgrade не восстановил схему 0024"
    assert rolled_back[0] == reference[0], (
        "downgrade 0024 оставил схему не в состоянии 0023: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0024 вернул таблицы, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def test_the_state_of_triage_lives_outside_the_append_only_journal(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ключ разбора — ``(tenant_id, run_id)``, и колонки в журнале нет.

    Два утверждения одним узлом, потому что они об ОДНОМ решении. Первое:
    состояние разбора адресует ХОД (P6-10) — значит первичный ключ обязан быть
    парой, а не суррогатом, иначе «разобрано дважды» стало бы представимым.
    Второе: ``app.action_log`` не получил четвёртой изменяемой колонки —
    расширять разрешённый набор append-only-триггера ради состояния интерфейса
    значило бы ослабить рубеж, который сегодня узкий и проверяемый.
    """
    key = [
        str(row[0])
        for row in conn.execute(
            "select a.attname from pg_index i"
            "  join pg_attribute a on a.attrelid = i.indrelid and a.attnum = any(i.indkey)"
            " where i.indrelid = 'app.agent_feed_triage'::regclass and i.indisprimary"
            " order by a.attname"
        )
    ]
    assert key == ["run_id", "tenant_id"], f"первичный ключ разбора: {key}"

    journal = {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'app' and table_name = 'action_log'"
        )
    }
    leaked = sorted(name for name in journal if "triage" in name or "triaged" in name)
    assert leaked == [], (
        f"состояние разбора протекло колонкой в бессрочный журнал: {leaked}. "
        f"Отдельная таблица заведена ровно затем, чтобы этого не случилось"
    )


def _a_contour_without_the_digest_right(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0024``: дайджест не шлёт никто.

    Четыре роли, а не одна: право едет ТОЛЬКО агенту, и контур без ролей людей
    оставил бы непроверенной ровно ту половину миграции, которая ничего не
    делает намеренно. Форма — ``_a_contour_without_the_triage_right`` дословно.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур до дайджеста"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record", "note:create", "email:send")),
        ("admin", "Админ", ("client:read", "agent_feed:triage")),
        ("head", "Руководитель", ("client:read", "agent_feed:triage")),
        ("manager", "Менеджер", ("client:read", "agent_feed:triage")),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_digest_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0025``: право дайджеста — агенту, и НИ ОДНОЙ роли людей.

    **Половина ВТОРАЯ права, и она отвечает за СУЩЕСТВУЮЩИЕ контуры.** Первая —
    ``app/defaults.py``: оттуда права берут онбординг, сид и актор ПРОЦЕССА
    агента, который строит набор В КОДЕ. У заведённого раньше тенанта сид уже
    отработал, роли созданы, и декларация до него не доедет никогда. Узел на
    декларации живёт в ``test_digest.py`` и этот его не дублирует — он про
    другую половину, и красит его снятие ИМЕННО миграции данных.

    Без этой половины дайджест на СТАРОМ контуре не уходит, и не уходит МОЛЧА:
    отправка идёт из цикла процесса, цикл на отказе не падает, а строки в
    журнале не появляется вовсе — то есть «дайджест не приходит» пришлось бы
    диагностировать по отсутствию письма.

    Контур строится РУКАМИ в состоянии «до ``0025``»: вызвать сид значило бы
    прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный узел при
    ревизии, не делающей ничего.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_DIGEST_CAPABILITY)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_digest_right(connection)
            before = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        command.upgrade(cfg, DIGEST_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_DIGEST_CAPABILITY)
            rolled = {
                code: _capabilities_of(connection, tenant_id, code)
                for code in ("agent", "admin", "head", "manager")
            }
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert DIGEST_RIGHT not in before["agent"], (
        f"контур собран не в состоянии «до 0025»: {sorted(before['agent'])}"
    )
    assert after["agent"] == before["agent"] | {DIGEST_RIGHT}, (
        f"ревизия 0025 не довыдала агенту право дайджеста: {sorted(after['agent'])}"
    )
    for code in ("admin", "head", "manager"):
        assert after[code] == before[code], (
            f"ревизия 0025 выдала роли {code} право рассылать дайджест: "
            f"{sorted(after[code])}. Расписание — конфиг, а не кнопка"
        )
    for code, capabilities in rolled.items():
        assert capabilities == before[code], (
            f"downgrade 0025 оставил роли {code} лишние права: {sorted(capabilities)}. "
            f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
        )


def test_the_digest_revision_touches_no_schema_at_all(migrated_db: str) -> None:
    """Ревизия ``0025`` — ТОЛЬКО данные: слепок схемы до и после совпадает.

    Утверждение не косметическое. Дайджест не заводит ни одного нового дома
    состояния: содержимое считается запросом, «когда ушёл последний» отвечается
    журналом, расписание — константа поставки. Колонка «дата последней
    отправки» или таблица счётчиков разошлись бы с журналом при первом крахе
    между отправкой и её записью — тот же довод, которым фаза отвергла таблицу
    счётчиков метрик.

    Узел краснеет в тот день, когда ревизия прав обзаведётся ``create table``, —
    то есть когда решение «второго дома не заводим» перестанет исполняться.

    **Показания снимаются НА ``0025``, а не на ``head``, и это правка плана
    ``07-01``.** Прежняя редакция сравнивала слепок ``head`` со слепком
    ``0024`` — утверждение верное ровно до тех пор, пока ``head`` И ЕСТЬ
    ``0025``. Первая же следующая ревизия со схемой (``0026``, две таблицы
    каналов) сделала узел красным, не сказав о дайджесте НИЧЕГО: он мерил
    чужую ревизию. Тот же дефект и то же лечение, что у
    ``test_the_write_rights_revision_backfills_existing_contours`` (``06-07``):
    предмет узла — ИМЕННО эта ревизия, значит и обе точки замера обязаны стоять
    вокруг неё.
    """
    cfg = _alembic_config(migrated_db)
    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, DIGEST_REVISION)
            at_digest = _fingerprint(connection)
            command.downgrade(cfg, BEFORE_DIGEST_CAPABILITY)
            before = _fingerprint(connection)
        finally:
            command.upgrade(cfg, "head")

    assert before == at_digest, (
        "ревизия 0025 изменила СХЕМУ: у дайджеста появился дом состояния, которого "
        "решение фазы не предусматривает"
    )


def test_the_messenger_revision_rolls_back_to_the_state_of_0025(migrated_db: str) -> None:
    """Откат ``0026`` возвращает базу к состоянию ``0025``.

    Форма и довод — ``test_the_brief_revision_rolls_back_to_the_state_of_0020``
    дословно: эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе, потому что «вернулось к
    ``0025``» и «вернулось к тому, что мы про ``0025`` думаем» — разные
    утверждения.

    Предмет здесь шире, чем у ревизий прав: ``0026`` создаёт таблицы, индексы,
    политики И гранты, и откат, снявший таблицу, но оставивший политику или
    грант, слепком ловится, а глазами — нет.
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_MESSENGER)

    assert schema_revision(migrated_db) == schema_head()
    assert restored == at_head, "повторный upgrade не восстановил схему 0026"
    assert rolled_back[0] == reference[0], (
        "downgrade 0026 оставил схему не в состоянии 0025: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0026 вернул таблицы, но не тела функций: "
        f"{sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def test_the_messenger_revision_plants_no_channel_row_for_existing_contours(
    migrated_db: str,
) -> None:
    """Ревизия ``0026`` НЕ создаёт строк конфига существующим тенантам — и это решение.

    Узел выглядит зеркалом ревизий прав ``0019``–``0025``, а утверждает
    ОБРАТНОЕ, и разница содержательна. Право, не выданное существующему
    тенанту, не появится у него никогда — поэтому там backfill обязателен.
    Строка конфига канала, не созданная тенанту, означает ровно то же, что
    строка с ``enabled = false``: канал не настроен (``not_configured``).
    Backfill «для полноты» завёл бы строки, которых никто не просил, и вместе с
    ними вопрос «а с каким ``token_file``».

    Контур строится в состоянии «до ``0026``» — то есть тенант существует ДО
    того, как таблица появилась. Иначе узел был бы вакуумным: тенант, заведённый
    после миграции, не имеет к backfill'у отношения (случай №3 каталога).

    Писателя таблице заводит план ``07-18`` (``corecrm channel set`` и строка
    сида). До него таблица пуста, и это состояние названо, а не случайно.
    """
    cfg = _alembic_config(migrated_db)
    tenant_id = uuid.uuid4()
    try:
        command.downgrade(cfg, BEFORE_MESSENGER)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            connection.execute(
                "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
                (tenant_id, f"c-{tenant_id.hex[:12]}", "Контур до каналов"),
            )
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        planted = connection.execute(
            "select count(*) from app.messenger_channel where tenant_id = %s", (tenant_id,)
        ).fetchone()
        alive = connection.execute(
            "select count(*) from app.tenant where id = %s", (tenant_id,)
        ).fetchone()
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    assert alive is not None and alive[0] == 1, (
        "тенант «до 0026» не пережил подъём — узел мерил бы пустоту"
    )
    assert planted is not None
    assert planted[0] == 0, (
        "ревизия 0026 завела строку конфига существующему тенанту: backfill «для полноты» "
        "создал бы строки, которых никто не просил, и вопрос «а с каким token_file» вместе "
        "с ними. Отсутствие строки И ЕСТЬ not_configured"
    )


def _a_contour_without_the_messenger_send_right(
    conn: psycopg.Connection[TupleRow],
) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0026``: ответить в канал не может никто.

    Четыре роли, а не три: право едет ролям ЛЮДЕЙ, и контур без роли ``agent``
    оставил бы непроверенной ровно ту половину миграции, которая не делает
    ничего НАМЕРЕННО. Форма — ``_a_contour_without_the_digest_right`` дословно.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"o-{tenant_id.hex[:12]}", "Контур до исходящих"),
    )
    for code, display, caps in (
        ("agent", "Автономный агент", ("agent_run:record", "note:create", "email:send")),
        ("admin", "Админ", ("client:read", "email:send")),
        ("head", "Руководитель", ("client:read", "email:send")),
        ("manager", "Менеджер", ("client:read", "email:send")),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_outbound_revision_rolls_back_to_the_state_of_0026(migrated_db: str) -> None:
    """Откат ``0027`` возвращает базу к состоянию ``0026``.

    Предмет шире, чем у ревизий прав: ``0027`` создаёт таблицу, четыре индекса,
    политику, гранты И ТРИ SECURITY DEFINER-функции. Откат, снявший таблицу, но
    оставивший дверь, слепком ловится, а глазами — нет: функция, читающая
    несуществующую таблицу, молчит до первого вызова.

    Эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе — «вернулось к ``0026``» и
    «вернулось к тому, что мы про ``0026`` думаем» суть разные утверждения.
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_OUTBOUND)

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_back[0]["tables"] != at_head[0]["tables"], (
        "откат не изменил состав таблиц — узел мерил бы ПУСТОТУ. Так он зелен и в тот "
        "день, когда ревизии 0027 нет вовсе: сравнение состояния с самим собой сходится "
        "всегда"
    )
    assert restored == at_head, "повторный upgrade не восстановил схему 0027"
    assert rolled_back[0] == reference[0], (
        "downgrade 0027 оставил схему не в состоянии 0026: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        "downgrade 0027 вернул таблицы, но не тела функций (двери забора пережили "
        f"свою таблицу): {sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def test_the_outbound_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0027``: право ответа в канал — ролям ЛЮДЕЙ, и НИ ОДНОЙ строкой агенту.

    **Половина ВТОРАЯ права, и она отвечает за СУЩЕСТВУЮЩИЕ контуры.** Первая —
    ``app/defaults.py``: оттуда права берут онбординг и сид. У заведённого
    раньше тенанта сид уже отработал, роли созданы, и декларация до него не
    доедет никогда — то есть без этой половины «Ответить» на карточке отвечало
    бы ``Forbidden`` ровно у тех заказчиков, которые пользуются продуктом дольше
    всех.

    Узел на ДЕКЛАРАЦИИ живёт в ``tests/boundary/test_capability_completeness.py``
    и этот его не дублирует: тот краснеет от снятия строки в ``DEFAULT_ROLES``,
    этот — от снятия миграции данных. Обе половины краснеют поодиночке, и это
    измерено пробой срывом плана ``07-06``.

    Контур строится РУКАМИ в состоянии «до ``0027``»: вызвать сид значило бы
    прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный узел при
    ревизии, не делающей ничего (случай №3 каталога проб).
    """
    cfg = _alembic_config(migrated_db)
    codes = MESSENGER_SEND_ROLES + MESSENGER_SEND_DENIED_ROLES
    try:
        command.downgrade(cfg, BEFORE_OUTBOUND)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_messenger_send_right(connection)
            before = {code: _capabilities_of(connection, tenant_id, code) for code in codes}
        command.upgrade(cfg, OUTBOUND_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {code: _capabilities_of(connection, tenant_id, code) for code in codes}
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_OUTBOUND)
            rolled = {code: _capabilities_of(connection, tenant_id, code) for code in codes}
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    for code in codes:
        assert MESSENGER_SEND_RIGHT not in before[code], (
            f"контур собран не в состоянии «до 0027»: у роли {code} уже есть право "
            f"{MESSENGER_SEND_RIGHT} — узел мерил бы собственную фикстуру"
        )
    for code in MESSENGER_SEND_ROLES:
        assert after[code] == before[code] | {MESSENGER_SEND_RIGHT}, (
            f"ревизия 0027 не довыдала роли {code} право ответа в канал: {sorted(after[code])}"
        )
    for code in MESSENGER_SEND_DENIED_ROLES:
        assert after[code] == before[code], (
            f"ревизия 0027 выдала роли {code} право отправки в канал: {sorted(after[code])}. "
            f"Поверхности agent у команды нет вовсе — право выглядело бы разрешением на "
            f"то, чего команда агенту не предлагает"
        )
    for code, capabilities in rolled.items():
        assert capabilities == before[code], (
            f"downgrade 0027 оставил роли {code} лишние права: {sorted(capabilities)}. "
            f"Ревизия, чей откат прав не снимает, объявляет откат существующим и им не является"
        )


# ---------------------------------------------------------------------------
# Ревизия 0028: документ и его страницы
# ---------------------------------------------------------------------------

#: Колонки ``app.document``, на которые прикладной роли выдан ``update``.
#: Три от ревизии ``0028``: состояние разбора, его отчёт и версия конвейера —
#: всё, что процесс разбора (план ``08-04``) имеет право менять у уже положенного
#: документа. ``content_hash`` и ``filename`` в набор не входят и не войдут:
#: первое — адрес байтов, второе — то, что сказал человек.
#:
#: **``client_id`` — ЧЕТВЁРТАЯ, и она от ревизии ``0039`` (план ``10-17``).**
#: Документ есть РЕБРО карточки (``EDGE_TABLES``, ``app/clients/merge.py``), и
#: без права перевесить ссылку обход рёбер команды ``client.merge`` упал бы на
#: документе, оставив объединение наполовину сделанным. Прежняя редакция этой
#: строки числила ``client_id`` среди «того, что сказал человек», и это
#: по-прежнему верно для ПРАВКИ ПОЛЯ: писатель у права ровно один — команда
#: объединения, — а грант колоночный именно затем, чтобы вторым писателем никто
#: не стал. Комментарий у гранта в ревизии ``0039`` называет его полным
#: предложением.
#:
#: Узел равенства ниже сломался ровно в тот день, ради которого написан.
#: Правильная правка здесь — ОДНО имя; правка, заменяющая равенство на
#: вхождение, снимает прибор. Тот же разбор дословно — у ``DEAL_UPDATABLE``
#: (``test_deal_schema.py``), расширенного тем же грантом.
DOCUMENT_UPDATABLE = {"parse_state", "parse_report", "pipeline_version", "client_id"}

#: То же для страниц: перепрогон переписывает ТЕКСТ под тем же ключом, но не
#: имеет права перевесить страницу на другой документ.
DOCUMENT_PAGE_UPDATABLE = {"char_from", "text"}


def _updatable_columns(conn: psycopg.Connection[TupleRow], schema: str, table: str) -> set[str]:
    """Колонки таблицы, на которые прикладной роли выдан ``UPDATE``.

    Спрашивается КАТАЛОГ, а не текст ревизии: строчный ``grant update on t``
    Postgres раскладывает по всем колонкам, и в ``column_privileges`` он
    выглядит ровно как колоночный на всех. Различить их можно только счётом —
    поэтому узел сравнивает МНОЖЕСТВО, а не проверяет вхождение.
    """
    return {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.column_privileges"
            " where table_schema = %s and table_name = %s"
            "   and grantee = %s and privilege_type = 'UPDATE'",
            (schema, table, APP_ROLE),
        )
    }


def test_the_documents_revision_grants_a_column_wise_update_and_not_a_row_wise_one(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия ``0028``: ``update`` у обеих таблиц КОЛОНОЧНЫЙ, и это предмет узла.

    Строчный ``update on app.document`` дал бы процессу разбора право переписать
    ``content_hash`` — то есть подменить адрес байтов у уже положенного
    документа, оставив ленту, журнал и ссылку на источник нетронутыми. Заметить
    такое по флагам RLS нельзя: политика тенанта такую правку пропускает,
    тенант-то свой. Прецедент формы и довода — ``app.messenger_channel.
    last_seen_at`` (ревизия ``0026``).

    Сравнение МНОЖЕСТВ, а не вхождений: строчный грант в каталоге неотличим от
    колоночного «на все колонки», и проверка «parse_state в списке» была бы
    зелёной ровно в том случае, ради запрета которого узел написан.

    **Узел покраснел в день, ради которого написан, и продвинут, а не ослаблен:**
    ревизия ``0039`` (план ``10-17``) выдала ``update (client_id)`` шести рёбрам
    команды ``client.merge``, и ``app.document`` — одно из них. Имя добавлено в
    :data:`DOCUMENT_UPDATABLE` поимённо; равенство осталось равенством.
    """
    assert _updatable_columns(conn, "app", "document") == DOCUMENT_UPDATABLE, (
        f"право update на app.document разошлось с объявленным: "
        f"{sorted(_updatable_columns(conn, 'app', 'document'))} против "
        f"{sorted(DOCUMENT_UPDATABLE)}"
    )
    assert _updatable_columns(conn, "app", "document_page") == DOCUMENT_PAGE_UPDATABLE


def test_the_documents_revision_keeps_delete_on_the_document_and_names_why(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """``delete`` у ``app.document`` ЕСТЬ — иначе ``REVERSIBLE`` было бы ложью.

    Отличие от ``app.mail_message`` и ``app.messenger_message``, где удаление
    прикладной роли не выдано вовсе, механическое: провенанс канала кладёт
    ПРОЦЕСС, а документ — КОМАНДА класса ``REVERSIBLE``, и обратное к ``op='I'``
    в generic-откате есть ``DELETE``. Роль без права удаления означала бы
    кнопку «Откатить», падающую в рантайме.

    Вторая половина узла — триггер аудита: без образа ``op = 'I'`` откатчику
    нечего обращать, и класс обратимости снова оказался бы объявлением без
    механизма.
    """
    privileges = {
        str(row[0])
        for row in conn.execute(
            "select privilege_type from information_schema.table_privileges"
            " where table_schema = 'app' and table_name = 'document' and grantee = %s",
            (APP_ROLE,),
        )
    }
    assert {"SELECT", "INSERT", "DELETE"} <= privileges, sorted(privileges)

    triggers = {
        str(row[0])
        for row in conn.execute(
            "select tgname from pg_trigger t join pg_class c on c.oid = t.tgrelid"
            " join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = 'app' and c.relname = 'document' and not t.tgisinternal"
        )
    }
    assert "zz_audit" in triggers, (
        f"на app.document нет триггера аудита: {sorted(triggers)}. document.attach "
        f"объявлен REVERSIBLE, а обращать нечего — образа op = 'I' в audit.change_log "
        f"не появится"
    )


def test_the_documents_revision_left_a_full_unique_index_not_a_partial_one(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ключ идемпотентности — ПОЛНЫЙ уникальный индекс, без ``WHERE``.

    Предикат в conflict-target не нужен именно поэтому, и это отличие от
    ``public.interaction``, где индекс частичный и предикат ОБЯЗАТЕЛЕН
    («Ловушка 5» фаз 3 и 7). Узел утверждает отсутствие частичности, а не
    наличие индекса: индекс с ``WHERE`` тоже существует, тоже уникален и тоже
    называется так же — ошибку дал бы только ``on conflict`` при вставке, то
    есть через план-другой и не у того, кто её внёс.
    """
    row = conn.execute(
        "select indexdef from pg_indexes"
        " where schemaname = 'app' and indexname = 'document_tenant_content_uq'"
    ).fetchone()
    assert row is not None, "нет индекса document_tenant_content_uq"
    definition = str(row[0])
    assert "UNIQUE" in definition.upper(), definition
    assert " WHERE " not in definition.upper(), (
        f"индекс ключа идемпотентности оказался ЧАСТИЧНЫМ: {definition}. "
        f"Тогда on conflict без предиката не найдёт арбитра, и вставка упадёт"
    )


def test_the_feed_join_revision_left_its_index_and_did_not_make_it_unique(
    conn: psycopg.Connection[TupleRow],
) -> None:
    """Ревизия ``0029`` завела ``document_tenant_interaction_ix`` — и не уникальный.

    **Индекс отложила ревизия** ``0028`` **письменно**, и условие возврата
    названо там же: «читателя у такого запроса до Экрана 28 (план 08-07) не
    существует». Читатель появился — соединение ``app.document`` по
    ``(tenant_id, interaction_id)`` стоит в общем куске ТРЁХ запросов страницы
    ленты, то есть выполняется на каждом открытии карточки.

    Утверждаются ОБЕ половины формы. Колонки и их порядок: ``tenant_id`` первым
    делает индекс пригодным и для RLS-предиката, который стоит в каждом запросе
    к таблице, — индекс по одному ``interaction_id`` заставлял бы читать чужие
    строки и отбрасывать их фильтром. И отсутствие уникальности: она была бы
    утверждением «двух документов на одно взаимодействие не бывает никогда»,
    которого схема не требует, — а ошибку дал бы только INSERT, то есть через
    план-другой и не у того, кто её внёс.
    """
    row = conn.execute(
        "select indexdef from pg_indexes"
        " where schemaname = 'app' and indexname = 'document_tenant_interaction_ix'"
    ).fetchone()
    assert row is not None, (
        "нет индекса document_tenant_interaction_ix: соединение строки ленты с "
        "документом стало сканом бессрочной таблицы на каждой прокрутке"
    )
    definition = str(row[0])
    assert "(tenant_id, interaction_id)" in definition, definition
    assert "UNIQUE" not in definition.upper(), (
        f"индекс соединения объявлен УНИКАЛЬНЫМ: {definition}. Это утверждение про "
        f"домен, которого схема не делает, и проверять его будет INSERT, а не узел"
    )


def test_the_feed_join_revision_rolls_back_to_the_state_of_0028(migrated_db: str) -> None:
    """Откат ``0029`` возвращает базу к состоянию ``0028``.

    Предмет узкий — один индекс и один комментарий к нему, — и ровно поэтому
    узел нужен: ``drop index``, забытый в ``downgrade()``, слепком ловится, а
    глазами нет. Первое утверждение отдельно проверяет, что откат вообще
    что-то изменил: сравнение состояния с самим собой сходится всегда, и без
    него узел был бы зелен и в день, когда ревизии ``0029`` нет вовсе.

    Эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе — довод в докстроке
    :func:`_rollback_states`.
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_FEED_JOIN)

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_back[0]["indexes"] != at_head[0]["indexes"], (
        "откат не изменил состав индексов — узел мерил бы ПУСТОТУ"
    )
    assert restored == at_head, "повторный upgrade не восстановил схему 0029"
    assert rolled_back[0] == reference[0], (
        "downgrade 0029 оставил схему не в состоянии 0028: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        f"downgrade 0029 тронул тела функций: {sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def _a_contour_without_the_document_field_right(
    conn: psycopg.Connection[TupleRow],
) -> uuid.UUID:
    """Тенант, каким его оставила ревизия ``0029``: записать поле не может никто.

    Четыре роли, и все четыре право ПОЛУЧАТ — отрицательной стороны у этой
    ревизии нет. Контур строится РУКАМИ в состоянии «до ``0030``»: вызвать сид
    значило бы прочитать уже исправленный ``DEFAULT_ROLES`` и получить зелёный
    узел при ревизии, не делающей ничего. Форма —
    ``_a_contour_without_the_messenger_send_right`` дословно.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"f-{tenant_id.hex[:12]}", "Контур до извлечённых полей"),
    )
    for code, display in (
        ("agent", "Автономный агент"),
        ("admin", "Админ"),
        ("head", "Руководитель"),
        ("manager", "Менеджер"),
    ):
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, code, display),
        )
        for item in ("client:read", "document:create"):
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_id, item),
            )
    return tenant_id


def test_the_document_field_revision_rolls_back_to_the_state_of_0029(migrated_db: str) -> None:
    """Откат ``0030`` возвращает базу к состоянию ``0029``.

    Предмет — таблица, уникальный индекс, триггер аудита, политика и ДВА гранта,
    один из которых колоночный. Колоночный грант глазами не виден вовсе: ревизия,
    снявшая таблицу и оставившая привилегию, в каталоге остаётся, а в дереве —
    нет. Слепок ловит и это.

    Эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе — «вернулось к ``0029``» и
    «вернулось к тому, что мы про ``0029`` думаем» суть разные утверждения.
    """
    at_head, rolled_back, restored, reference = _rollback_states(
        migrated_db, BEFORE_DOCUMENT_FIELDS
    )

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_back[0]["tables"] != at_head[0]["tables"], (
        "откат не изменил состав таблиц — узел мерил бы ПУСТОТУ. Так он зелен и в тот "
        "день, когда ревизии 0030 нет вовсе: сравнение состояния с самим собой сходится "
        "всегда"
    )
    assert restored == at_head, "повторный upgrade не восстановил схему 0030"
    assert rolled_back[0] == reference[0], (
        "downgrade 0030 оставил схему не в состоянии 0029: "
        f"{sorted(set(map(str, rolled_back[0].items())) ^ set(map(str, reference[0].items())))}"
    )
    assert rolled_back[1] == reference[1], (
        f"downgrade 0030 тронул тела функций: {sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def test_the_document_field_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0030``: право записи поля — ЧЕТЫРЁМ ролям, включая агента.

    **Половина ВТОРАЯ права, и она отвечает за СУЩЕСТВУЮЩИЕ контуры.** Первая —
    ``app/defaults.py``: оттуда права берут онбординг и сид. У заведённого
    раньше тенанта сид уже отработал, роли созданы, и декларация до него не
    доедет никогда — то есть без этой половины ход агента отказал бы за
    отсутствием ПРАВА ровно у тех заказчиков, которые пользуются продуктом
    дольше всех, и отказ пришёл бы не от политики.

    Узел на ДЕКЛАРАЦИИ живёт в ``tests/boundary/test_capability_completeness.py``
    и этот его не дублирует: тот краснеет от снятия строки в ``DEFAULT_ROLES``,
    этот — от снятия миграции данных.
    """
    cfg = _alembic_config(migrated_db)
    codes = DOCUMENT_FIELD_ROLES
    try:
        command.downgrade(cfg, BEFORE_DOCUMENT_FIELDS)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            tenant_id = _a_contour_without_the_document_field_right(connection)
            before = {code: _capabilities_of(connection, tenant_id, code) for code in codes}
        command.upgrade(cfg, DOCUMENT_FIELDS_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            after = {code: _capabilities_of(connection, tenant_id, code) for code in codes}
    finally:
        command.upgrade(cfg, "head")

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        try:
            command.downgrade(cfg, BEFORE_DOCUMENT_FIELDS)
            rolled = {code: _capabilities_of(connection, tenant_id, code) for code in codes}
        finally:
            command.upgrade(cfg, "head")
        connection.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
        connection.execute("delete from app.role where tenant_id = %s", (tenant_id,))
        forget_task_stages(connection, tenant_id)
        connection.execute("delete from app.tenant where id = %s", (tenant_id,))

    assert schema_revision(migrated_db) == schema_head()
    for code in codes:
        assert DOCUMENT_FIELD_RIGHT not in before[code], (
            f"контур собран не в состоянии «до 0030»: у роли {code} уже есть право "
            f"{DOCUMENT_FIELD_RIGHT} — узел мерил бы собственную фикстуру"
        )
        assert after[code] == before[code] | {DOCUMENT_FIELD_RIGHT}, (
            f"ревизия 0030 не довыдала роли {code} право записи извлечённого поля: "
            f"{sorted(after[code])}"
        )
        capabilities_rolled = rolled[code]
        assert capabilities_rolled, f"у роли {code} не осталось прав вовсе"
        assert DOCUMENT_FIELD_RIGHT not in capabilities_rolled, (
            f"downgrade 0030 оставил роли {code} право {DOCUMENT_FIELD_RIGHT}: откат схемы "
            f"обязан снять и данные, которые она выдала — {sorted(capabilities_rolled)}"
        )


# ---------------------------------------------------------------------------
# Ревизия 0055 — доска задач (план 12.2-02, критерий 5 «Прежнее не ломается»)
# ---------------------------------------------------------------------------

#: Ревизия ДО доски задач и сама ревизия доски. Голова на диске после ``12.2-01`` — та же
#: ``0055``, но показания снимаются ИМЕННО на ней: предмет — эта ревизия, а не голова.
BEFORE_TASK_BOARD = "0054_contour_liveness"
TASK_BOARD_REVISION = "0055_task_board"

#: Права ревизии ``0055``, ВТОРАЯ половина (первая — ``app/defaults.py``): перенос задачи —
#: трём ролям людей и агенту, настройка этапов — только администратору (решения B1, C1).
#: Списком по ролям, а не одним множеством: агент, получивший ``task_stage:*`` «за компанию»,
#: умел бы обойти любую проверку состава доски, и узел обязан назвать роль.
TASK_BOARD_RIGHTS: dict[str, frozenset[str]] = {
    "admin": frozenset(
        {
            "task:move",
            "task_stage:create",
            "task_stage:rename",
            "task_stage:reorder",
            "task_stage:archive",
        }
    ),
    "head": frozenset({"task:move"}),
    "manager": frozenset({"task:move"}),
    "agent": frozenset({"task:move"}),
}


def _catalog_fingerprint(conn: psycopg.Connection[TupleRow]) -> Fingerprint:
    """Слепок :func:`_fingerprint` плюс четыре рода каталога, которых он не видит.

    Ревизия ``0055`` — первая, чей откат возвращает ТАБЛИЧНЫЙ грант на место колоночных
    (``update`` на ``app.task``), гасит и зажигает триггер аудита и ставит триггер-рубеж с
    функцией, выданной роли приложения. Обычный слепок читает гранты из
    ``information_schema.role_table_grants`` — табличные, и откат, оставивший колоночный
    ``update (client_id, closed_at)`` рядом с вернувшимся табличным, прошёл бы его зелёным.

    * ``column_grants`` — колоночные ACL из ``pg_attribute.attacl`` через ``aclexplode``:
      пустой ACL ``{}`` после ``revoke`` и ``null`` у колонки, которой ничего не выдавали,
      читаются одинаково — нулём строк;
    * ``triggers`` — рукописные триггеры с определением и признаком ``tgenabled``: ревизия,
      забывшая ``enable trigger zz_audit``, оставила бы аудит задачи погашенным навсегда;
    * ``constraints`` — с определением: внешний ключ «тот же тенант» и проверки этапов;
    * ``routine_grants`` — кто может исполнять рукописные функции (``proacl``, а при пустом —
      умолчание владельца): «права ролей» в смысле каталога.
    """
    queries = {
        "column_grants": """
            select n.nspname, c.relname, a.attname, x.grantee::regrole::text, x.privilege_type
              from pg_attribute a
              join pg_class c on c.oid = a.attrelid
              join pg_namespace n on n.oid = c.relnamespace
             cross join lateral aclexplode(a.attacl) as x
             where n.nspname = any(%s) and a.attacl is not null and not a.attisdropped
             order by 1, 2, 3, 4, 5
        """,
        "triggers": """
            select n.nspname, c.relname, t.tgname, t.tgenabled::text, pg_get_triggerdef(t.oid)
              from pg_trigger t
              join pg_class c on c.oid = t.tgrelid
              join pg_namespace n on n.oid = c.relnamespace
             where n.nspname = any(%s) and not t.tgisinternal
             order by 1, 2, 3
        """,
        "constraints": """
            select n.nspname, c.relname, k.conname, k.contype::text, pg_get_constraintdef(k.oid)
              from pg_constraint k
              join pg_class c on c.oid = k.conrelid
              join pg_namespace n on n.oid = c.relnamespace
             where n.nspname = any(%s)
             order by 1, 2, 3
        """,
        "routine_grants": """
            select n.nspname, p.proname, pg_get_function_identity_arguments(p.oid),
                   x.grantee::regrole::text, x.privilege_type
              from pg_proc p
              join pg_namespace n on n.oid = p.pronamespace
              join pg_language l on l.oid = p.prolang
             cross join lateral aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as x
             where n.nspname = any(%s) and l.lanname in ('plpgsql', 'sql')
             order by 1, 2, 3, 4, 5
        """,
    }
    extra = {
        name: [tuple(str(value) for value in row) for row in conn.execute(sql, (SCANNED_SCHEMAS,))]
        for name, sql in queries.items()
    }
    return {**_fingerprint(conn), **extra}


def _a_contour_with_tasks_before_the_board(
    conn: psycopg.Connection[TupleRow], now: datetime
) -> tuple[uuid.UUID, list[uuid.UUID], list[uuid.UUID]]:
    """Живой тенант, каким его оставила ревизия ``0054``: задачи есть, этапов нет.

    Возвращает ``(тенант, открытые в ожидаемом порядке, закрытые в ожидаемом порядке)``.
    Порядок открытых — ``(due_at, created_at, id)``, закрытых — ``(closed_at desc, id)``,
    и каждая ступень ключа куплена своей парой задач, а порядок ВСТАВКИ с ожидаемым не
    совпадает нигде: ревизия, раскладывающая «как легло» (по ``ctid`` или по одному
    ``created_at``), дала бы другой ряд.

    * ``d`` — просрочена, первая по сроку;
    * ``c`` и ``e`` — один срок и один момент постановки: порядок решает ``id``, и ``e`` с
      меньшим ``id`` вставлена ПОЗЖЕ ``c``;
    * ``b`` — тот же срок, что у ``c``/``e``, но поставлена позже них — по ``created_at``
      встаёт после;
    * ``h`` и ``f`` — закрыты в один момент, порядок решает ``id``; ``g`` закрыта раньше
      обеих — последняя.

    Роли — четыре кода с правами «до ``0055``»: узел прав читает, что ревизия довыдала
    именно своё. Строится РУКАМИ: сид прочитал бы уже исправленный ``DEFAULT_ROLES``.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"b-{tenant_id.hex[:12]}", "Контур до доски задач"),
    )
    role_ids: dict[str, uuid.UUID] = {}
    for code, display, caps in (
        ("agent", "Автономный агент", ("client:read", "task:create")),
        ("admin", "Админ", ("client:read", "task:create", "task:close")),
        ("head", "Руководитель", ("client:read", "task:create", "task:close")),
        ("manager", "Менеджер", ("client:read", "task:create", "task:close")),
    ):
        role_ids[code] = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_ids[code], tenant_id, code, display),
        )
        for item in caps:
            conn.execute(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                (tenant_id, role_ids[code], item),
            )
    person = uuid.uuid4()
    conn.execute(
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, role_id, password_hash, manager_id, is_active)"
        " values (%s, %s, %s, %s, %s, null, null, true)",
        (person, tenant_id, f"admin-{tenant_id.hex[:8]}@example.test", "Админ", role_ids["admin"]),
    )
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            tenant_id,
            "ООО «Северный Стандарт»",
            "Северный Стандарт",
            "7707083893",
            person,
        ),
    )

    day = timedelta(days=1)
    tied_open = sorted((uuid.uuid4(), uuid.uuid4()))
    tied_closed = sorted((uuid.uuid4(), uuid.uuid4()))
    a, b, d, g = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    c, e = tied_open[1], tied_open[0]
    f, h = tied_closed[1], tied_closed[0]
    # (задача, срок, момент постановки, момент закрытия) — в порядке ВСТАВКИ.
    rows: tuple[tuple[uuid.UUID, datetime, datetime, datetime | None], ...] = (
        (a, now + 3 * day, now - 5 * day, None),
        (b, now + day, now - day, None),
        (c, now + day, now - 4 * day, None),
        (d, now - 2 * day, now - 2 * day, None),
        (e, now + day, now - 4 * day, None),
        (f, now - 6 * day, now - 9 * day, now - day),
        (g, now - 6 * day, now - 9 * day, now - 3 * day),
        (h, now - 6 * day, now - 9 * day, now - day),
    )
    for task_id, due_at, created_at, closed_at in rows:
        conn.execute(
            "insert into app.task"
            " (id, tenant_id, client_id, title, due_at, assignee_user_id, closed_at, created_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                task_id,
                tenant_id,
                client_id,
                "Задача до доски",
                due_at,
                person,
                closed_at,
                created_at,
            ),
        )
    return tenant_id, [d, e, c, b, a], [h, f, g]


def _zz_audit_on_task(conn: psycopg.Connection[TupleRow]) -> str:
    """Состояние триггера аудита задачи: ``O`` — включён, ``D`` — погашен."""
    row = conn.execute(
        "select tgenabled::text from pg_trigger"
        " where tgrelid = 'app.task'::regclass and tgname = 'zz_audit'"
    ).fetchone()
    assert row is not None, "у app.task нет триггера аудита"
    return str(row[0])


def _placed(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, closed: bool
) -> list[tuple[uuid.UUID, int, bool, object]]:
    """Задачи контура на этапах в порядке доски: ``(задача, позиция этапа, финальный, ранг)``."""
    return [
        (uuid.UUID(str(row[0])), int(row[1]), bool(row[2]), row[3])
        for row in conn.execute(
            "select t.id, s.position, s.is_final, t.rank"
            "  from app.task as t"
            "  join app.task_stage as s on s.tenant_id = t.tenant_id and s.id = t.stage_id"
            " where t.tenant_id = %s and (t.closed_at is not null) = %s"
            " order by t.rank, t.id",
            (tenant_id, closed),
        )
    ]


def test_the_task_board_revision_backfills_existing_contours(migrated_db: str) -> None:
    """Ревизия ``0055``: этапы — живым контурам, задачи — на этапы, образов без автора — ноль.

    Контуры строятся РУКАМИ в состоянии «до ``0055``» — два живых и одно надгробие (ревизия
    ``0047``: контур удалён, строка реестра осталась, всего остального нет). Показания
    снимаются на ``0055``, а не на ``head``: предмет — именно эта ревизия.

    Что утверждается и чем каждое куплено:

    * у живых — ровно четыре этапа ``DEFAULT_TASK_STAGE_NAMES`` по порядку, финальный —
      только четвёртый; у надгробия — НОЛЬ (Pitfall 7: этапы надгробия — остаток удалённого
      контура, который его уборка обязана была бы найти);
    * открытые — на первом этапе, ранги ``1..n`` по ``(due_at, created_at, id)``; закрытые —
      на финальном, ранги по ``(closed_at desc, id)``. Нумерация своя у каждого контура;
    * НОЛЬ образов ``audit.change_log`` задачи и этапа с пустым ``action_id`` после момента
      подъёма (Pitfall 6, ``D-10-37``): образ без автора — «событие, которого никто не
      совершал», и он же сделал бы откат каждой старой постановки задачи конфликтным с
      неизвестным автором. Граница — номер последнего образа ДО подъёма, а не ``tx_time``:
      номер монотонен по построению, момент — с точностью часов;
    * аудит задачи после подъёма ВКЛЮЧЁН — погашенный на засев, он обязан зажечься;
    * инвариант «закрыта ⇔ финальный этап» не нарушен ни одной задачей;
    * права: ревизия довыдала существующим ролям ровно ``TASK_BOARD_RIGHTS``, откат снял
      ровно их (форма узлов ``*_backfills_existing_contours`` выше), а ``closed_at`` откат
      пережил.
    """
    cfg = _alembic_config(migrated_db)
    now = datetime.now(UTC)
    codes = tuple(TASK_BOARD_RIGHTS)
    laid: list[uuid.UUID] = []
    tombstone = uuid.uuid4()
    try:
        command.downgrade(cfg, BEFORE_TASK_BOARD)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            built = [_a_contour_with_tasks_before_the_board(connection, now) for _ in range(2)]
            laid.extend(tenant_id for tenant_id, _, _ in built)
            connection.execute(
                "insert into app.tenant (id, slug, display_name, deleted_at)"
                " values (%s, %s, %s, now())",
                (tombstone, f"z-{tombstone.hex[:12]}", "Удалённый контур"),
            )
            laid.append(tombstone)
            audit_before = _zz_audit_on_task(connection)
            boundary_row = connection.execute(
                "select coalesce(max(id), 0) from audit.change_log"
            ).fetchone()
            assert boundary_row is not None
            boundary = int(boundary_row[0])
            before = {
                tenant_id: {code: _capabilities_of(connection, tenant_id, code) for code in codes}
                for tenant_id, _, _ in built
            }
        command.upgrade(cfg, TASK_BOARD_REVISION)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            stages = {
                tenant_id: [
                    (str(row[0]), int(row[1]), bool(row[2]))
                    for row in connection.execute(
                        "select name, position, is_final from app.task_stage"
                        " where tenant_id = %s order by position",
                        (tenant_id,),
                    )
                ]
                for tenant_id in laid
            }
            open_placed = {
                tenant_id: _placed(connection, tenant_id, closed=False) for tenant_id, _, _ in built
            }
            closed_placed = {
                tenant_id: _placed(connection, tenant_id, closed=True) for tenant_id, _, _ in built
            }
            nameless_row = connection.execute(
                "select count(*) from audit.change_log"
                " where id > %s and table_name in ('app.task', 'app.task_stage')"
                "   and action_id is null",
                (boundary,),
            ).fetchone()
            broken_row = connection.execute(
                "select count(*) from app.task as t"
                "  join app.task_stage as s on s.tenant_id = t.tenant_id and s.id = t.stage_id"
                " where (t.closed_at is not null) <> s.is_final"
            ).fetchone()
            audit_after = _zz_audit_on_task(connection)
            after = {
                tenant_id: {code: _capabilities_of(connection, tenant_id, code) for code in codes}
                for tenant_id, _, _ in built
            }
        command.downgrade(cfg, BEFORE_TASK_BOARD)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled = {
                tenant_id: {code: _capabilities_of(connection, tenant_id, code) for code in codes}
                for tenant_id, _, _ in built
            }
            kept_row = connection.execute(
                "select count(*) from app.task where tenant_id = any(%s) and closed_at is not null",
                ([tenant_id for tenant_id, _, _ in built],),
            ).fetchone()
    finally:
        command.upgrade(cfg, "head")
        for tenant_id in laid:
            test_auth._wipe_contour(migrated_db, tenant_id)

    assert schema_revision(migrated_db) == schema_head()
    assert audit_before == "O", f"аудит задачи погашен ещё до ревизии: {audit_before}"
    assert audit_after == "O", (
        f"ревизия 0055 оставила аудит задачи в состоянии {audit_after!r}: засев гасит его, и "
        f"не зажжённый обратно он молчал бы о каждой следующей правке задачи"
    )
    expected_stages = [
        (name, position, position == len(DEFAULT_TASK_STAGE_NAMES))
        for position, name in enumerate(DEFAULT_TASK_STAGE_NAMES, start=1)
    ]
    for tenant_id, _, _ in built:
        assert stages[tenant_id] == expected_stages, (
            f"живой контур {tenant_id} получил не те этапы: {stages[tenant_id]}"
        )
    assert stages[tombstone] == [], (
        f"надгробие получило этапы: {stages[tombstone]} — остаток удалённого контура (Pitfall 7)"
    )

    for tenant_id, open_order, closed_order in built:
        placed = open_placed[tenant_id]
        assert [row[0] for row in placed] == open_order, (
            f"открытые задачи разложены не по (due_at, created_at, id): {placed}"
        )
        assert {(row[1], row[2]) for row in placed} == {(1, False)}, (
            f"открытая задача не на первом рабочем этапе: {placed}"
        )
        assert [row[3] for row in placed] == list(range(1, len(open_order) + 1)), placed
        closed = closed_placed[tenant_id]
        assert [row[0] for row in closed] == closed_order, (
            f"закрытые задачи разложены не по (closed_at desc, id): {closed}"
        )
        assert {(row[1], row[2]) for row in closed} == {(len(DEFAULT_TASK_STAGE_NAMES), True)}, (
            f"закрытая задача не на финальном этапе: {closed}"
        )
        assert [row[3] for row in closed] == list(range(1, len(closed_order) + 1)), closed

    assert nameless_row is not None and broken_row is not None and kept_row is not None
    assert int(nameless_row[0]) == 0, (
        f"засев оставил {nameless_row[0]} образов задачи/этапа без автора (action_id is null) — "
        f"«события, которых никто не совершал» (D-10-37); аудит на переносе не погашен"
    )
    assert int(broken_row[0]) == 0, (
        f"после ревизии {broken_row[0]} задач нарушают «закрыта ⇔ финальный этап»"
    )

    for tenant_id, _, _ in built:
        for code in codes:
            assert not (TASK_BOARD_RIGHTS[code] & before[tenant_id][code]), (
                f"контур собран не в состоянии «до 0055»: {sorted(before[tenant_id][code])}"
            )
            assert after[tenant_id][code] == before[tenant_id][code] | TASK_BOARD_RIGHTS[code], (
                f"ревизия 0055 довыдала роли {code} не то: {sorted(after[tenant_id][code])}"
            )
            assert rolled[tenant_id][code] == before[tenant_id][code], (
                f"downgrade 0055 оставил роли {code} лишние права: "
                f"{sorted(rolled[tenant_id][code])}"
            )
    assert int(kept_row[0]) == 2 * 3, (
        f"после отката закрытых задач {kept_row[0]}: closed_at обязан пережить откат схемы"
    )


def test_the_task_board_revision_rolls_back_to_the_state_of_0054(migrated_db: str) -> None:
    """Откат ``0055`` возвращает базу ровно к состоянию ``0054``.

    Слепок — расширенный (:func:`_catalog_fingerprint`): ревизия сужает ``update`` на
    ``app.task`` до четырёх колонок, и её откат обязан вернуть ТАБЛИЧНЫЙ грант формы ``0022``
    и не оставить ни одного колоночного — обычный слепок видит только табличные. Плюс триггер
    аудита задачи, погашенный на засев и обязанный гореть, триггер-рубеж с его функцией и её
    грантом, внешний ключ «тот же тенант» и проверки этапов.

    Эталон строится ЗАНОВО и в ОТДЕЛЬНОЙ базе — «вернулось к ``0054``» и «вернулось к тому,
    что мы про ``0054`` думаем» суть разные утверждения (довод :func:`_rollback_states`).
    """
    at_head, rolled_back, restored, reference = _rollback_states(
        migrated_db, BEFORE_TASK_BOARD, fingerprint=_catalog_fingerprint
    )

    assert schema_revision(migrated_db) == schema_head()
    assert rolled_back[0]["tables"] != at_head[0]["tables"], (
        "откат не изменил состав таблиц — узел мерил бы ПУСТОТУ"
    )
    table_update = ("app", "task", APP_ROLE, "UPDATE")
    assert table_update not in at_head[0]["grants"], (
        "на голове у роли приложения табличный update на app.task — ревизия 0055 его не сузила"
    )
    assert table_update in rolled_back[0]["grants"], (
        "откат 0055 не вернул роли приложения табличный UPDATE на app.task (форма 0022)"
    )
    assert restored == at_head, (
        f"повторный upgrade не восстановил схему 0055: {_catalog_drift(restored[0], at_head[0])}"
    )
    # Расхождение — СТРОКАМИ по родам каталога, а не родом целиком: колоночных грантов в
    # кластере десятки, и сообщение «список колоночных грантов другой» не называло бы ни
    # таблицы, ни колонки.
    assert rolled_back[0] == reference[0], (
        "downgrade 0055 оставил каталог не в состоянии 0054: "
        f"{_catalog_drift(rolled_back[0], reference[0])}"
    )
    assert rolled_back[1] == reference[1], (
        f"downgrade 0055 тронул тела функций: {sorted(set(rolled_back[1]) ^ set(reference[1]))}"
    )


def _catalog_drift(left: Fingerprint, right: Fingerprint) -> dict[str, list[tuple[str, ...]]]:
    """Строки, которыми два слепка расходятся, — по родам каталога; совпавшие роды опущены."""
    return {
        name: sorted(set(left.get(name, [])) ^ set(right.get(name, [])))
        for name in sorted(set(left) | set(right))
        if left.get(name) != right.get(name)
    }


def test_task_stage_defaults_agree() -> None:
    """Имена этапов по умолчанию — одни у ревизии и у сервера.

    Два дома одного факта (миграция приложение не импортирует): литерал шапки ``0055``
    засевает живые контуры, ``DEFAULT_TASK_STAGE_NAMES`` — новые (онбординг и сид, план
    ``12.2-05``). Разойдись они — у контуров, живших до обновления, доска называлась бы иначе,
    чем у заведённых после. Литерал читается разбором текста ревизии (``task_board_literal``);
    прецедент — равенство литерала ``0054`` и ``failures.CONTOUR_DELETED_STATE``.
    """
    revision_names = task_board_literal("DEFAULT_STAGE_NAMES")
    assert revision_names == DEFAULT_TASK_STAGE_NAMES, (
        f"ревизия 0055 засевает {revision_names}, сервер кладёт {DEFAULT_TASK_STAGE_NAMES}"
    )
