"""Загрузка сида: ролью-владельцем и с погашенными триггерами аудита (Pitfall 4).

**Сид не является действием пользователя.** У него нет актора, нет команды и нет
номера действия — его место в данных, а не в журнале. Без погашения триггеров
загрузка большого профиля породила бы десятки тысяч строк ``audit.change_log`` с
пустым ``action_id``: журнал заполнился бы событиями, которых никто не совершал,
БД раздулась бы, а загрузка замедлилась в разы. История карточки при этом не
пустеет — она приходит из ``interaction``/``note``/``history_event``, а не из
журнала аудита.

**Гасятся ИМЕННО триггеры аудита и append-only, а не «все пользовательские».**
Это осознанное отличие от буквы ``01-RESEARCH § Pitfall 4``, которая предлагает
``alter table … disable trigger user``. Разница проявится не здесь, а в соседних
планах: ``disable trigger user`` гасит **любой** пользовательский триггер, включая
те, что поддерживают производные данные, — например перестроение поддерева
подчинения. Такой триггер обязан сработать на загрузке сида, иначе производная
таблица останется пустой и «сид загрузился» будет означать «модель видимости
сломана». Поэтому список гасимых триггеров строится **запросом к системному
каталогу** по конвенции имён (``zz_audit`` и ``aa_*_append_only``): новая
аудируемая таблица попадает под него автоматически, а новый триггер другого
назначения — нет.

**Загрузчик работает ролью-владельцем, и это не удобство, а условие.**
Прикладной роли ``corecrm_app`` не выдан ни INSERT на ``app.role``, ни INSERT на
``app.role_capability`` (выдать себе право не должно быть технически возможно), и
права гасить триггеры у неё тоже нет. Попытка загрузить сид прикладной ролью
падает громко и с указанием, чем запускать, — а не молча грузит половину.

**Загрузчик — ПИСАТЕЛЬ спанов активной версии нарезки (D-11, правлен
топологией).** После вставки переписки и заметок он прогоняет по ним
:mod:`corecrm.app.chunking` и кладёт строки ``content_span`` активной версии
РЯДОМ со строками версии генератора. Это следствие топологии, а не удобство:
D-11 называет владельцем таблицы индексатор, но индексатор по D-16 живёт в
``corecrm_worker``, который не может импортировать ``corecrm`` — колесо движка
пиннит ``fastapi==0.115.*`` и ``httpx==0.27.*`` против ``0.141.*``/``0.28.*``
бэкенда, и отказ резолвера ``uv`` и есть причина существования второго проекта.
Значит писателем становится тот, кто уже пишет в эту таблицу и уже стоит на
стороне бэкенда.

Без этого шага корпус плана ``02-13`` пуст по построению: индексатор читает
строго активную версию (D-05), и «модель не нашла» стало бы неотличимо от
«нечего было искать». В фазе 3 тот же чанкер зовёт приёмник почты — второй
нарезки не появляется, и «один нарезчик на всё» держится тем, что второго
физически нет.

Направление импорта проверено по контрактам, а не по ощущению: ``seed`` стоит в
``exhaustive_ignores`` контракта 1 (точки входа видят все слои), контракт 2
ограничивает только ``corecrm.domain`` и ``corecrm.app``, а контракт 4 запрещает
ОБРАТНОЕ направление (``corecrm.api`` → ``corecrm.seed``) — и этот проход его не
заводит: писатель достижим из ``bin/corecrm seed``, а не из процесса, слушающего
сеть.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, LiteralString
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import TupleRow

from corecrm.adapters.db.pool import psycopg_dsn
from corecrm.adapters.file_store import DOCUMENT_STORE
from corecrm.adapters.security.passwords import hash_password
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION, chunk_record
from corecrm.app.documents.storage import DocumentStore
from corecrm.app.identity_keys import exact, stored_key
from corecrm.app.messenger.channels import CHANNELS
from corecrm.app.messenger.ingest import (
    CLASSIFICATION_HISTORY,
    SESSION_CONTINUES,
    SESSION_OPENED,
    record_message,
)
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.telephony import TRANSCRIPT_STATE_INITIAL
from corecrm.app.telephony.ingest import CALL_CHANNEL, record_call_event
from corecrm.app.telephony.recording import (
    STATE_AFTER_ATTACH,
    STATE_AFTER_DELETION,
    STATE_AFTER_FAILURE,
    STATE_AFTER_THE_WAIT,
    STATE_WHILE_TRANSCRIBING,
    RecordingTrack,
    attach_tracks,
    claim_for_transcription,
    expire_awaiting_recordings,
    mark_transcription_failed,
    speakers_of,
)
from corecrm.app.telephony.retention import erase_recording
from corecrm.app.telephony.transcript import (
    TRANSCRIPT_STATE_DONE,
    RecognisedModel,
    RecognisedReply,
    RecognisedTrack,
    record_transcript,
)
from corecrm.app.tenants.deletion import WIPE_ORDER, wipe_statement
from corecrm.logging import get_logger
from corecrm.seed.generator import (
    MESSENGER_BOT_KEY,
    MESSENGER_BOT_NAME,
    TELEPHONY_RECORDING_FORMAT,
    CallConversation,
    Dataset,
    call_events,
    call_material,
    dataset_digest,
    messenger_material,
)

__all__ = [
    "AUDIT_TRIGGER_TABLES",
    "WIPE_ORDER",
    "LoadReport",
    "SeedPrivilegeError",
    "audit_triggers_of",
    "bump_index_epochs",
    "load",
    "max_index_epoch",
    "narrowed_dsn",
    "policy_role",
    "set_triggers",
    "stamp_deals",
    "tables_referencing_tenant",
    "wipe_tenant",
    "write_active_spans",
    "write_calls",
    "write_messenger_sessions",
]

log = get_logger("corecrm.seed")

#: Ключи мессенджерных каналов — СПРОШЕНЫ у реестра, а не выписаны.
#: Выписанный список совпадает с реестром ровно до третьего канала, и разойдётся
#: молча: запрос не падает от того, что не нашёл строк.
_MESSENGER_CHANNEL_KEYS: Final[tuple[str, ...]] = tuple(CHANNELS)

#: SQLSTATE «недостаточно прав». Опознаётся по коду, а не по классу исключения:
#: тот же приём, что в шине команд, и по той же причине — код часть стандарта.
_INSUFFICIENT_PRIVILEGE: Final = "42501"

#: Таблицы, в которые пишет сид, в порядке зависимостей. Список закрытый: он же
#: определяет и порядок вставки, и (в обратном порядке) порядок уборки.
_WRITE_ORDER: Final[tuple[str, ...]] = (
    # С ревизии 0042 (план 11-04) реестр несёт `zz_audit`. Погашение на загрузке
    # и уборке приходит отсюда же — см. абзац у `AUDIT_TRIGGER_TABLES` ниже.
    "app.tenant",
    "app.role",
    "app.role_capability",
    "app.app_user",
    # Дефолтная ревизия политики агента (ревизия 0017, ПИШЕТСЯ с плана 06-07).
    # Ссылается только на `app.tenant`, место в порядке — сразу после людей
    # контура. До 06-07 таблица только УБИРАЛАСЬ сидом; теперь онбординг кладёт
    # в неё ревизию 1, потому что объявление дефолта без применения — это
    # константа в питоне, а не рубеж у тенанта.
    "app.agent_policy",
    # Конфиг канала (ревизия 0013, план 03-07): обе таблицы ссылаются только на
    # ``app.tenant``, место в порядке — сразу после людей контура. В уборке они
    # уже стоят с плана 03-02 (``WIPE_ORDER``) — теперь порядок симметричен.
    "app.mailbox",
    "app.noise_rule",
    # Конфиг МЕССЕНДЖЕРНОГО канала (ревизия 0026, план 07-01; ПИШЕТСЯ с плана
    # 07-18). Ссылается только на ``app.tenant``, поэтому место в порядке —
    # рядом с конфигом почты. В уборке таблица стоит с плана 07-01
    # (``WIPE_ORDER``) — теперь порядок симметричен.
    #
    # ``app.messenger_message`` здесь НЕТ и быть не должно: провенанс реплик
    # кладёт ПРОДУКТОВАЯ цепочка (:func:`write_messenger_sessions`), а не
    # таблица вставок. Вставка мимо цепочки не проверяет ни смещения спанов, ни
    # идемпотентность, ни форму ленты — то есть контур выглядел бы рабочим при
    # сломанной цепочке. Отсутствие этой строки — решение, а не пропуск, и его
    # стережёт узел, запрещающий ``insert into app.messenger_message`` в ``seed/``.
    "app.messenger_channel",
    # Конфиг ТЕЛЕФОНИИ (ревизия 0031, план 09-06; ПИШЕТСЯ с плана 09-21).
    # Ссылается только на ``app.tenant``, поэтому место в порядке — рядом с
    # конфигами почты и мессенджера. В уборке таблица стоит с плана 09-06
    # (``WIPE_ORDER``) — теперь порядок симметричен.
    #
    # **Без этой строки не работает не экран, а ЗАКОН:**
    # ``telephony.retention._EXPIRED_SQL`` делает ``join app.telephony_config``,
    # и тенант без строки конфига не отдаёт сметанию НИ ОДНОГО звонка. Пока
    # писателя не было, проход удаления записей по сроку хранения (152-ФЗ) на
    # сидовом контуре не находил ничего, а прогон оставался зелен: выборка,
    # вернувшая пусто, ошибкой не является.
    #
    # ``app.call``, ``app.call_transcript`` и ``app.call_reply`` здесь НЕТ и быть
    # не должно: провенанс разговора кладёт ПРОДУКТОВАЯ цепочка
    # (:func:`write_calls`), а не таблица вставок. Отсутствие этих трёх строк —
    # решение, а не пропуск, и его стережёт узел, запрещающий
    # ``insert into app.call`` в ``seed/``.
    "app.telephony_config",
    "public.client",
    "public.contact",
    "public.identity",
    "public.interaction",
    "public.note",
    "public.history_event",
    "public.content_span",
)

#: Таблицы, которые сид ТРОГАЕТ, но не пишет: только убирает. Триггеры гасить
#: надо и на них, иначе уборка либо пишет в журнал за никого, либо не проходит
#: вовсе.
#:
#: ``app.email_draft`` (ревизия ``0020``, план ``06-07``) — сегодняшний
#: единственный житель списка: черновики сид не сеет, но убирает (ссылка на
#: ``app.tenant``), а ``zz_audit`` на этой таблице стоит ради generic-отката, и
#: без погашения каждая уборка контура писала бы в ``audit.change_log`` строки с
#: пустым ``action_id`` — события, которых никто не совершал.
#: ``app.task`` (ревизия ``0022``, план ``06-11``) — второй житель по той же
#: причине: задачи сид не сеет, но убирает, а ``zz_audit`` на этой таблице стоит
#: ради generic-отката обеих команд задачи. ``app.task_reminder`` сюда НЕ входит
#: и не должна: аудита у неё нет намеренно (напоминание — не действие по домену),
#: значит и гасить на ней нечего.
#: ``app.agent_eval_case`` (ревизия ``0023``, план ``06-12``) — третий житель по
#: той же причине: кейсы оценочного набора сид не сеет, но убирает, а ``zz_audit``
#: на этой таблице стоит ради generic-отката пометки «это неверно».
#: ``app.agent_feed_triage`` (ревизия ``0024``, план ``06-13``) — четвёртый
#: житель по той же причине: состояние разбора очереди сид не сеет, но убирает
#: (ссылка на ``app.tenant`` и на людей контура), а ``zz_audit`` на этой таблице
#: стоит ради generic-отката пометки «Разобрано».
#: ``app.document`` (ревизия ``0028``, план ``08-03``) — пятый житель по той же
#: причине: документы сид не сеет, но убирает, а ``zz_audit`` на этой таблице
#: стоит ради generic-отката команды ``document.attach``. ``app.document_page``
#: сюда НЕ входит и не должна: аудита у неё нет намеренно (страница — append-only
#: производное от файла), значит и гасить на ней нечего.
#: ``app.document_field`` (ревизия ``0030``, план ``08-08``) — шестой житель по
#: той же причине: извлечённые поля сид не сеет, но убирает, а ``zz_audit`` на
#: этой таблице стоит ради generic-отката команды ``document.set_field``.
#: ``app.call`` (ревизия ``0031``, план ``09-06``) — седьмой житель, и с плана
#: ``09-21`` довод у него ДРУГОЙ, чем у шести соседей. Звонки сид СЕЕТ; в
#: :data:`_WRITE_ORDER` таблицы при этом нет и быть не должно, потому что пишет
#: её ПРОДУКТОВАЯ цепочка (:func:`write_calls`), а не список вставок. Значит
#: место здесь остаётся верным по существу: ``zz_audit`` на этой таблице стоит
#: ради generic-отката команды присоединения записи (план ``09-07``), и гасить
#: его надо на ОБЕИХ операциях — и на уборке, и на посадке цепочкой.
#:
#: Прежний довод («звонки сид не сеет, но убирает») снят ВМЕСТЕ с правкой,
#: которая сделала его ложным: список остался бы верным, а объяснение — нет, и
#: следующий читатель получил бы верный список с неверной причиной и мог бы
#: «починить» список. Проза, оставленная после правки кода, — ложь в докстроке,
#: от которой не краснеет ничего.
#: ``app.call_transcript``, ``app.call_reply`` и ``app.telephony_config`` сюда НЕ
#: входят и не должны: аудита у них нет намеренно (первые две — append-only
#: производное от записи, третья — декларация администратора контура), значит и
#: гасить на них нечего. **Это остаётся верным и после того, как сид начал их
#: писать** — проверено ревизией ``0031``: ``create trigger zz_audit`` в ней
#: ровно один и стоит на ``app.call``. Третья при этом переехала в
#: :data:`_WRITE_ORDER` (план ``09-21``), первые две — нет: их кладёт писатель
#: расшифровки.
#: ``app.pipeline`` и ``app.stage`` (ревизия ``0035``, план ``10-02``) и
#: ``app.deal`` (ревизия ``0036``, планы ``10-03``/``10-06``) — восьмой,
#: девятый и десятый жители по доводу первых шести: воронку, стадии и сделки
#: сид пока не сеет (сидовый план ``10-26`` не исполнялся), но убирает, а
#: ``zz_audit`` на всех трёх стоит ради generic-отката команд ``stage.*`` и
#: ``deal.*``. Найдено полным прогоном на границе волны 5 фазы 10 узлом
#: ``test_the_wipe_covers_every_table_that_points_at_the_tenant``: три таблицы
#: ссылались на ``app.tenant``, а в уборке их не было — то есть ``corecrm seed``
#: переставал быть повторяемым ровно после ``corecrm pipeline init``.
#: ``app.duplicate_dismissal`` (ревизия ``0040``, план ``10-18``) — двенадцатый
#: житель по доводу первых шести: отклонённые пары сид не сеет, но убирает, а
#: ``zz_audit`` на таблице стоит ради generic-отката компенсации «снять
#: отклонение». Без погашения каждая уборка контура писала бы в
#: ``audit.change_log`` строки с пустым ``action_id`` — события, которых никто
#: не совершал.
#: ``app.tenant_config`` (ревизия ``0045``, план ``12-07``) — следующий житель по
#: доводу первых шести: конфигурацию контура сид не сеет, но убирает, а
#: ``zz_audit`` на таблице стоит ради образов объявлений заказчика (тема, класс,
#: слой). Без погашения каждая уборка контура с объявленной темой писала бы в
#: ``audit.change_log`` образ удаления с пустым ``action_id``. ``app.tenant_logo``
#: сюда НЕ входит: аудита у байтов нет намеренно, гасить нечего.
#: ``app.call_track`` (ревизия ``0049``, план ``12.1-13``) — по тому же доводу: с плана
#: ``12.1-23`` (``D-12.1-32``) дорожку сидового звонка кладёт продуктовый писатель
#: ``attach_tracks`` внутри загрузки (триггеры там погашены), а уборка снимает её при включённом
#: ``zz_audit``, который стоит на таблице ради generic-отката ``call.attach_recording``.
#: ``app.task_stage`` (ревизия ``0055``, план ``12.2-01``) — по доводу первых шести: этапы доски
#: задач сид этим планом не сеет (живым контурам их кладёт ревизия, новым — команда), но
#: убирает, а ``zz_audit`` на таблице стоит ради generic-отката команд ``task_stage.*``. Без
#: погашения каждая уборка контура писала бы в ``audit.change_log`` четыре образа удаления с
#: пустым ``action_id`` — события, которых никто не совершал. Рубеж ``task_stage_fits`` на
#: ``app.task`` под конвенцию гашения НЕ попадает намеренно (не ``zz_*`` и не ``aa_*``): он
#: срабатывает только на вставке и правке задачи, и уборка его не будит.
_WIPE_ONLY_WITH_TRIGGERS: Final[tuple[str, ...]] = (
    "app.email_draft",
    "app.task",
    "app.task_stage",
    "app.agent_eval_case",
    "app.agent_feed_triage",
    "app.document",
    "app.document_field",
    "app.call_track",
    "app.call",
    "app.deal",
    "app.stage",
    "app.pipeline",
    "app.import_batch",
    "app.duplicate_dismissal",
    "app.tenant_config",
)

#: Таблицы, у которых надо искать триггеры аудита и append-only.
#:
#: **Это НЕ ``_WRITE_ORDER``, и разница содержательна.** Гасить триггеры нужно
#: не там, куда сид ПИШЕТ, а там, где он трогает строки, — то есть ещё и там,
#: откуда он их УБИРАЕТ.
#:
#: **Прежний житель списка переехал.** ``app.agent_policy`` (ревизия ``0017``)
#: стояла здесь одна, и стояла с оговоркой «сидом не пишется и никогда писаться
#: не будет: политику ставит администратор командой». План ``06-07`` эту
#: оговорку отменил и записал почему: дефолт, объявленный константой и никем не
#: применённый, оставляет рубеж на ОТСУТСТВИИ строки — то есть на том самом
#: случайном механизме, который фаза объявила заменённым на названный. Теперь
#: таблица в :data:`_WRITE_ORDER`, а её append-only-триггер по-прежнему обязан
#: гаснуть на уборке: ``delete`` на ней запрещён даже владельцу, и без
#: погашения ``corecrm seed`` падал бы ``restrict_violation`` на уборке, а не
#: ``ForeignKeyViolation`` на удалении тенанта.
#:
#: **Новый носитель триггера — сам реестр.** С ревизии ``0042`` (план ``11-04``)
#: ``zz_audit`` стоит на ``app.tenant``: операции над контуром аудируются. Сид
#: строку реестра и пишет (загрузка), и удаляет (уборка в :func:`load` и
#: :func:`wipe_tenant`), поэтому погашение на ОБЕИХ обязательно — без него
#: каждая уборка контура писала бы в ``audit.change_log`` образ удаления с
#: пустым ``action_id``, то есть событие, которого никто не совершал (довод
#: жителя ``app.duplicate_dismissal`` дословно). Правки списков это НЕ
#: потребовало: ``app.tenant`` стоит в :data:`_WRITE_ORDER` с первой ревизии, и
#: :func:`audit_triggers_of` находит новый триггер в ``pg_trigger`` сам. Это
#: снято ПРОГОНОМ, а не чтением двух кортежей: до ``0042`` пара
#: ``('app.tenant', 'zz_audit')`` в выдаче отсутствовала (триггера не было),
#: после — есть. Свойство держит узел
#: ``test_the_wipe_scan_finds_the_trigger_of_the_contour_registry``, следствие —
#: узел полного цикла сида точным числом (оба в
#: ``tests/integration/test_tenant_provisioning.py``).
#: Второй записи о реестре в :data:`_WIPE_ONLY_WITH_TRIGGERS` не заводится:
#: одна таблица в двух списках сразу — это два дома одного решения.
AUDIT_TRIGGER_TABLES: Final[tuple[str, ...]] = (*_WRITE_ORDER, *_WIPE_ONLY_WITH_TRIGGERS)

#: Порядок уборки контура и его закрытый словарь запросов живут в
#: :mod:`corecrm.app.tenants.deletion` (план ``12.1-10``): их читают и уборка сида
#: (:func:`load`, :func:`wipe_tenant`), и удаление контура (``corecrm tenant delete``). Дом один
#: — копия расходилась бы молча; слою ``app`` загрузчик сида недоступен (контракт слоёв),
#: поэтому дом там, а здесь — читатель. Публичное имя ``loader.WIPE_ORDER`` остаётся: его зовут
#: узлы сида, и узел ``test_the_wipe_covers_every_table_that_points_at_the_tenant`` сверяет
#: ДОМ с ``pg_constraint`` и держит, что здесь — тот же объект.

_TENANT_REFERENCES_QUERY: Final[LiteralString] = """
select conrelid::regclass::text
  from pg_constraint
 where contype = 'f' and confrelid = 'app.tenant'::regclass
 order by 1
"""

#: Регулярное выражение, а не ``like``: в запросе с параметрами psycopg считает
#: одиночный ``%`` началом плейсхолдера, и шаблон ``'aa\_%\_append\_only'`` не
#: доживает до сервера. Экранирование ``%%`` работает, но читается как опечатка;
#: ``~`` не содержит процентов вовсе.
_TRIGGER_QUERY: Final[LiteralString] = """
select n.nspname || '.' || c.relname as table_name, t.tgname
  from pg_trigger t
  join pg_class c on c.oid = t.tgrelid
  join pg_namespace n on n.oid = c.relnamespace
 where not t.tgisinternal
   and (t.tgname = 'zz_audit' or t.tgname ~ '^aa_.+_append_only$')
   and (n.nspname || '.' || c.relname) = any(%s)
 order by 1, 2
"""


@dataclass(frozen=True, slots=True)
class LoadReport:
    """Что именно сделала загрузка. Печатается CLI и утверждается тестами."""

    tenant_id: str
    profile: str
    digest: str
    counts: dict[str, int]

    #: Погашенные и снова включённые триггеры, парами «таблица, имя».
    triggers: tuple[tuple[str, str], ...]

    #: Логины и пароли синтетических учёток. Печатаются вслух: молчаливый
    #: общий пароль был бы дефектом, напечатанный синтетический — инструментом.
    accounts: tuple[tuple[str, str], ...]

    #: Сколько строк ``content_span`` активной версии положил проход чанкера.
    #: Ноль здесь означает пустой корпус для индексатора (план ``02-13``), то
    #: есть отказ, который иначе обнаружился бы на вопросе пользователя.
    active_spans: int = 0

    #: Сколько ``interaction`` пропущено из-за отсутствия ``client_id`` (D-10).
    #: Класть их некуда — tenant-store в этой фазе не строится (D-08), — но
    #: молчаливый пропуск это ровно тот дефект, где «дырявая история»
    #: неотличима от «модель не нашла». Число печатается и возвращается.
    skipped_without_client: int = 0

    #: Сколько мессенджерных сессий положила продуктовая цепочка и сколько в них
    #: реплик. Ноль означает контур, в котором блок «Каналы» на карточке не
    #: отрисуется вовсе (P7-20 требует идентичности и переписки), — то есть
    #: отказ, который иначе обнаружился бы на экране приёмки.
    messenger_sessions: int = 0
    messenger_replies: int = 0

    #: Сколько разговоров положила продуктовая цепочка телефонии и сколько в них
    #: реплик расшифровки. Ноль означает контур, на котором § Density Acceptance
    #: фазы 9 мерить нечего: все пять её пунктов стоят на карточке со звонками.
    #:
    #: Число реплик — то, что ЛЕЖИТ в базе на конец прохода, а не то, что было
    #: записано: у разговоров, чья запись удалена по сроку хранения, реплики
    #: удалены тем же проходом, и считать их значило бы обещать текст, которого
    #: контур обязался не иметь.
    calls: int = 0
    call_replies: int = 0


class SeedPrivilegeError(RuntimeError):
    """Сид запущен ролью, у которой нет прав владельца.

    Отдельный тип, а не общий ``RuntimeError``: единственный способ ошибиться
    здесь — запустить не тем соединением, и сообщение обязано называть, каким
    надо.
    """


def audit_triggers_of(
    conn: psycopg.Connection[TupleRow], tables: Sequence[str] = AUDIT_TRIGGER_TABLES
) -> tuple[tuple[str, str], ...]:
    """Триггеры аудита и append-only на перечисленных таблицах.

    Читается из ``pg_trigger``, а не берётся из списка в коде: план ``01-09``
    добавляет аудируемую таблицу своей ревизией, и список в коде разошёлся бы с
    реальностью молча — то есть загрузка сида начала бы писать в журнал.
    """
    rows = conn.execute(_TRIGGER_QUERY, (list(tables),)).fetchall()
    return tuple((str(row[0]), str(row[1])) for row in rows)


def tables_referencing_tenant(conn: psycopg.Connection[TupleRow]) -> tuple[str, ...]:
    """Таблицы с внешним ключом на ``app.tenant``, полными именами.

    Читается из каталога, а не перечисляется в коде: ревизия соседнего плана
    заводит таблицу со ссылкой на тенант, и список в коде разошёлся бы с
    реальностью молча — до первого повторного прогона сида у заказчика.
    ``regclass`` отдаёт имя без схемы для того, что лежит в ``search_path``,
    поэтому ``public.`` дописывается здесь.
    """
    rows = conn.execute(_TENANT_REFERENCES_QUERY).fetchall()
    return tuple(
        name if "." in name else f"public.{name}" for name in (str(row[0]) for row in rows)
    )


def set_triggers(
    conn: psycopg.Connection[TupleRow],
    triggers: Iterable[tuple[str, str]],
    *,
    enabled: bool,
) -> None:
    """Включить или выключить перечисленные триггеры.

    Имена приходят из системного каталога, а не снаружи, поэтому подстановка их
    в текст ``ALTER TABLE`` не является каналом инъекции: параметризовать
    идентификатор в DDL PostgreSQL всё равно не позволяет.
    """
    verb = "enable" if enabled else "disable"
    for table, trigger in triggers:
        statement: Any = f"alter table {table} {verb} trigger {trigger}"
        try:
            conn.execute(statement)
        except psycopg.Error as denied:
            if getattr(denied, "sqlstate", None) != _INSUFFICIENT_PRIVILEGE:
                raise
            raise SeedPrivilegeError(
                f"нет прав {verb} trigger {trigger} на {table}. Сид грузится "
                "ролью-владельцем схем, а не прикладной ролью: у прикладной нет ни "
                "права гасить триггеры, ни INSERT на app.role. Запускайте "
                "`bin/corecrm seed` — она поднимает контейнер с DSN владельца."
            ) from denied


def _say(line: str) -> None:
    """Печать, переживающая однобайтовую кодовую страницу консоли Windows.

    Тот же приём, что в ``corecrm.cli``: команда, которая падает на том, что не
    смогла напечатать, чем занята, — худший из режимов отказа.
    """
    try:
        print(line)
    except UnicodeEncodeError:  # pragma: no cover - только консоль Windows
        import sys

        sys.stdout.buffer.write(line.encode("utf-8", "replace") + b"\n")
        sys.stdout.flush()


# ---------------------------------------------------------------------------
# Вставка
# ---------------------------------------------------------------------------

_INSERTS: Final[dict[str, LiteralString]] = {
    "app.tenant": (
        "insert into app.tenant (id, slug, display_name, timezone, created_at)"
        " values (%s, %s, %s, %s, %s)"
    ),
    "app.role": (
        "insert into app.role (id, tenant_id, code, display_name, created_at)"
        " values (%s, %s, %s, %s, %s)"
    ),
    "app.role_capability": (
        "insert into app.role_capability (tenant_id, role_id, capability) values (%s, %s, %s)"
    ),
    "app.app_user": (
        "insert into app.app_user"
        " (id, tenant_id, email, display_name, manager_id, is_active, role_id,"
        "  password_hash, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "app.agent_policy": (
        "insert into app.agent_policy"
        " (id, tenant_id, revision, paused, rules, default_mode, created_at)"
        " values (%s, %s, %s, %s, %s::jsonb, %s, %s)"
    ),
    "app.mailbox": (
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host, smtp_port,"
        "  address, username, password_file, folders, enabled, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "app.noise_rule": (
        "insert into app.noise_rule"
        " (id, tenant_id, rule_kind, header_name, match_kind, value, enabled, note, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    # ``last_seen_at`` и ``forbidden_by_law`` НЕ перечислены: первое —
    # наблюдение процесса, второе — решение о классе организации, и оба
    # остаются умолчанием колонки. Разбор — в докстроке
    # ``generator.MessengerChannelRow``.
    "app.messenger_channel": (
        "insert into app.messenger_channel (tenant_id, channel, enabled, token_file, created_at)"
        " values (%s, %s, %s, %s, %s)"
    ),
    # ``updated_at`` вставляется ЯВНО, не умолчанием ``now()`` колонки: дефолт
    # сделал бы содержимое БД разным у двух прогонов одного сида, и сверка
    # ``database_digest`` в test_determinism краснела бы честно.
    "app.telephony_config": (
        "insert into app.telephony_config (tenant_id, notice_text, retention_days, updated_at)"
        " values (%s, %s, %s, %s)"
    ),
    "public.client": (
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, kpp, ogrn, legal_address,"
        "  responsible_user_id, last_activity_at, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "public.contact": (
        "insert into public.contact"
        " (id, tenant_id, client_id, full_name, role_title, created_at)"
        " values (%s, %s, %s, %s, %s, %s)"
    ),
    # ``match_key`` вставляется ЯВНО, не умолчанием триггера ``0046``: продуктовый
    # писатель на умолчание не опирается (перепись ``test_identity_writers``). Сид
    # кладёт контур БЕЗ реализации ``identity.canonicalize`` — ключ ``exact``.
    "public.identity": (
        "insert into public.identity"
        " (id, tenant_id, contact_id, kind, value, match_key, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s)"
    ),
    "public.interaction": (
        "insert into public.interaction"
        " (id, tenant_id, client_id, contact_id, channel, direction, occurred_at,"
        "  subject, body, record_class, external_id, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "public.note": (
        "insert into public.note"
        " (id, tenant_id, client_id, author_user_id, body, record_class, occurred_at, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s)"
    ),
    "public.history_event": (
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  actor_id, record_class, title, body, payload, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)"
    ),
    "public.content_span": (
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, page, quote, text, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    ),
}


def _rows_for(table: str, dataset: Dataset, hasher: Callable[[str], str]) -> list[tuple[Any, ...]]:
    """Параметры вставки. Порядок значений повторяет порядок колонок в ``_INSERTS``."""
    if table == "app.tenant":
        row = dataset.tenant
        return [(row.id, row.slug, row.display_name, row.timezone, row.created_at)]
    if table == "app.role":
        return [
            (row.id, row.tenant_id, row.code, row.display_name, row.created_at)
            for row in dataset.roles
        ]
    if table == "app.role_capability":
        return [(row.tenant_id, row.role_id, row.capability) for row in dataset.role_capabilities]
    if table == "app.agent_policy":
        # `rules` уезжает СТРОКОЙ json, а не dict: колонка `jsonb`, и приведение
        # делает `%s::jsonb` в запросе — та же форма, что у `history_event`.
        # `created_at` вставляется ЯВНО, не умолчанием `now()`: дефолт сделал бы
        # содержимое БД разным у двух прогонов одного сида, и сверка
        # `database_digest` краснела бы честно.
        return [
            (
                row.id,
                row.tenant_id,
                row.revision,
                row.paused,
                json.dumps(row.rules, ensure_ascii=False, sort_keys=True),
                row.default_mode,
                row.created_at,
            )
            for row in dataset.agent_policies
        ]
    if table == "app.app_user":
        return [
            (
                row.id,
                row.tenant_id,
                row.email,
                row.display_name,
                row.manager_id,
                row.is_active,
                row.role_id,
                None if row.password is None else hasher(row.password),
                row.created_at,
            )
            for row in dataset.users
        ]
    if table == "app.mailbox":
        # ``created_at`` вставляется ЯВНО, не умолчанием ``now()`` колонки:
        # дефолт сделал бы содержимое БД разным у двух прогонов одного сида,
        # и сверка ``database_digest`` в test_determinism краснела бы честно.
        return [
            (
                row.id,
                row.tenant_id,
                row.imap_host,
                row.imap_port,
                row.imap_security,
                row.smtp_host,
                row.smtp_port,
                row.address,
                row.username,
                row.password_file,
                list(row.folders),
                row.enabled,
                row.created_at,
            )
            for row in dataset.mailboxes
        ]
    if table == "app.noise_rule":
        # Строки построены генератором из ``DEFAULT_NOISE_RULES`` (единственный
        # источник набора — corecrm.app.mail.noise); здесь только запись.
        return [
            (
                row.id,
                row.tenant_id,
                row.rule_kind,
                row.header_name,
                row.match_kind,
                row.value,
                row.enabled,
                row.note,
                row.created_at,
            )
            for row in dataset.noise_rules
        ]
    if table == "app.messenger_channel":
        # ``created_at`` вставляется ЯВНО, не умолчанием ``now()`` колонки: тот
        # же довод, что у ящика — дефолт сделал бы содержимое БД разным у двух
        # прогонов одного сида, и сверка ``database_digest`` краснела бы честно.
        return [
            (row.tenant_id, row.channel, row.enabled, row.token_file, row.created_at)
            for row in dataset.messenger_channels
        ]
    if table == "app.telephony_config":
        # ``updated_at`` вставляется ЯВНО и по тому же доводу, что ``created_at``
        # у двух конфигов выше.
        return [
            (row.tenant_id, row.notice_text, row.retention_days, row.updated_at)
            for row in dataset.telephony_configs
        ]
    if table == "public.client":
        return [
            (
                row.id,
                row.tenant_id,
                row.legal_name,
                row.short_name,
                row.inn,
                row.kpp,
                row.ogrn,
                row.legal_address,
                row.responsible_user_id,
                row.last_activity_at,
                row.created_at,
                row.updated_at,
            )
            for row in dataset.clients
        ]
    if table == "public.contact":
        return [
            (row.id, row.tenant_id, row.client_id, row.full_name, row.role_title, row.created_at)
            for row in dataset.contacts
        ]
    if table == "public.identity":
        # Ключ сравнения — ``exact``: строки конфигурации контура сид не кладёт, то
        # есть реализации у засеянного контура нет (B3, ``D-09-12``). Через дом вызова
        # реализации (``stored_key``, WR-B02) — тем же правилом, что у писателей продукта.
        return [
            (
                row.id,
                row.tenant_id,
                row.contact_id,
                row.kind,
                row.value,
                stored_key(exact, row.kind, row.value),
                row.created_at,
            )
            for row in dataset.identities
        ]
    if table == "public.interaction":
        return [
            (
                row.id,
                row.tenant_id,
                row.client_id,
                row.contact_id,
                row.channel,
                row.direction,
                row.occurred_at,
                row.subject,
                row.body,
                row.record_class,
                row.external_id,
                row.created_at,
            )
            for row in dataset.interactions
        ]
    if table == "public.note":
        return [
            (
                row.id,
                row.tenant_id,
                row.client_id,
                row.author_user_id,
                row.body,
                row.record_class,
                row.occurred_at,
                row.created_at,
            )
            for row in dataset.notes
        ]
    if table == "public.history_event":
        return [
            (
                row.id,
                row.tenant_id,
                row.client_id,
                row.occurred_at,
                row.source_kind,
                row.source_id,
                row.actor_kind,
                row.actor_id,
                row.record_class,
                row.title,
                row.body,
                json.dumps(dict(row.payload), ensure_ascii=False),
                row.created_at,
            )
            for row in dataset.history_events
        ]
    if table == "public.content_span":
        return [
            (
                row.id,
                row.tenant_id,
                row.source_kind,
                row.source_id,
                row.ord,
                row.chunker_version,
                row.subject_id,
                row.record_class,
                row.char_from,
                row.char_to,
                row.page,
                row.quote,
                row.text,
                row.created_at,
            )
            for row in dataset.spans
        ]
    raise AssertionError(f"нет правила вставки для {table}")  # pragma: no cover


# ---------------------------------------------------------------------------
# Проход активной версии нарезки
# ---------------------------------------------------------------------------

#: Переписка, из которой строится корпус. Класс записи фильтруется ЗДЕСЬ, на
#: входе писателя: ``derived`` — вывод модели, и в grounding-корпус он не попадает
#: (D-09, ASK-07). Не порождать такие строки надёжнее, чем отсеивать их вторым
#: рубежом на входе индексатора; рубеж плана ``02-13`` остаётся, но канарейкой.
#:
#: ``client_id`` берётся, а не фильтруется в ``where``: строку без карточки надо
#: СОСЧИТАТЬ, а не не увидеть (D-10).
_ACTIVE_INTERACTIONS: Final[LiteralString] = """
select i.id, i.client_id, i.occurred_at, i.subject, i.body, i.direction, i.channel,
       nullif(btrim(k.full_name), '')
  from public.interaction i
  left join public.contact k on k.tenant_id = i.tenant_id and k.id = i.contact_id
 where i.tenant_id = %s and i.record_class = 'observed'
 order by i.id
"""

#: Заметки человека. ``note.client_id`` объявлен ``not null`` ревизией ``0003``,
#: поэтому ветки пропуска у заметок нет и быть не может — ветка, которая не может
#: сработать, была бы непроверяемой заглушкой.
_ACTIVE_NOTES: Final[LiteralString] = """
select n.id, n.client_id, n.occurred_at, n.body
  from public.note n
 where n.tenant_id = %s and n.record_class = 'observed'
 order by n.id
"""

#: Вставка спана активной версии. ``page`` не заполняется: номер страницы знает
#: разбор документа (фаза 8), а не нарезка текста, и подставить сюда порядковый
#: номер абзаца значило бы записать правдоподобное неверное значение.
_ACTIVE_SPAN_INSERT: Final[LiteralString] = (
    "insert into public.content_span"
    " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
    "  record_class, char_from, char_to, quote, text, created_at)"
    " values (%s, %s, %s, %s, %s, %s, %s, 'observed', %s, %s, %s, %s, %s)"
)


def write_active_spans(conn: psycopg.Connection[TupleRow], tenant_id: Any) -> tuple[int, int]:
    """Прогнать чанкер по загруженным записям. Возвращает ``(пропущено, вставлено)``.

    Читает то, что УЖЕ ЛЕЖИТ В БАЗЕ, а не набор в памяти: писателем этой таблицы
    в фазе 3 станет приёмник почты, у которого никакого ``Dataset`` нет, и
    проход, завязанный на форму генератора, пришлось бы писать второй раз — то
    есть завести вторую нарезку в тот же день, когда «один нарезчик на всё» было
    записано решением.

    Строки кладутся РЯДОМ со строками прежней версии, а не вместо них:
    уникальности по ``(source_id, ord)`` нет намеренно, ``update`` на таблицу не
    выдан, и ранее выданные ссылки обязаны продолжать резолвиться (D-05, ASK-04).

    Форму нарезки задаёт :mod:`corecrm.app.chunking`, а не этот модуль. Второй
    реализации здесь не появляется: ``generator._paragraph_spans`` остаётся
    производителем версии 0, и его формула сюда не переносится.
    """
    skipped = 0
    rows: list[tuple[Any, ...]] = []

    for source_id, client_id, occurred_at, subject, body, direction, channel, sender in (
        tuple(row) for row in conn.execute(_ACTIVE_INTERACTIONS, (tenant_id,)).fetchall()
    ):
        if client_id is None:
            skipped += 1
            continue
        rows.extend(
            _span_values(
                tenant_id=tenant_id,
                source_kind=str(channel),
                source_id=source_id,
                subject_id=client_id,
                raw_body=str(body),
                occurred_at=occurred_at,
                subject=None if subject is None else str(subject),
                sender=None if sender is None else str(sender),
                direction=None if direction is None else str(direction),
            )
        )

    for source_id, client_id, occurred_at, body in (
        tuple(row) for row in conn.execute(_ACTIVE_NOTES, (tenant_id,)).fetchall()
    ):
        rows.extend(
            _span_values(
                tenant_id=tenant_id,
                source_kind="note",
                source_id=source_id,
                subject_id=client_id,
                raw_body=str(body),
                occurred_at=occurred_at,
            )
        )

    with conn.cursor() as cursor:
        cursor.executemany(_ACTIVE_SPAN_INSERT, rows)
    return skipped, len(rows)


# ---------------------------------------------------------------------------
# Мессенджерные сессии — ПРОДУКТОВОЙ ЦЕПОЧКОЙ, а не вставкой
# ---------------------------------------------------------------------------
#
# **Сессии кладёт** :func:`corecrm.app.messenger.ingest.record_message`, **и это
# несущее решение, а не стиль.** Вставка мимо цепочки удобнее ровно до первого
# расхождения, после которого она маскирует дефект: параллельный путь не
# проверяет ни смещения спанов (``ord_base``/``char_base`` второй реплики), ни
# идемпотентность по ``external_key``, ни форму строки ленты, ни правило
# продолжения сессии — то есть контур выглядел бы рабочим при сломанной цепочке.
# Тот же довод и тот же прецедент, что у ``plant_message`` полосы эвала.
#
# ЧТО ЭТО СТОИЛО, НАЗВАНО ЗДЕСЬ ПОИМЁННО, А НЕ ОБНАРУЖЕНО ПОТОМ
# -------------------------------------------------------------
#
# Живая цепочка и побайтово воспроизводимый сид (``DATA-02``) несовместимы сами
# по себе: цепочка писала случайные идентификаторы и оставляла ``created_at``
# умолчанию ``now()``, а сверка ``database_digest`` сличает два прогона по
# ``id`` и ``created_at`` включительно. Совместимость стоила ТРЁХ названных
# правок, и каждая записана там, где живёт:
#
# 1. **Идентификаторы цепочки стали производными** от натуральных ключей
#    (``ingest.provenance_id``/``session_id``/``feed_event_id``, golden-узел
#    ``tests/unit/test_messenger_record_ids.py``). Правка в цепочке, а не здесь,
#    потому что случайный идентификатор — свойство цепочки, а не сида.
# 2. **``created_at`` строк, положенных цепочкой, приводится к моменту события**
#    (:data:`_MESSENGER_STAMP_SQL`). Правка здесь, а не в цепочке: в живом
#    канале ``created_at = now()`` ВЕРНО — строка правда записана сейчас, — а у
#    сида все метки времени производны от ``reference_now``, и это его
#    объявленный инвариант, а не общий.
# 3. **Очередь публикации тенанта снимается после прохода** (:data:`_MESSENGER_OUTBOX_SQL`).
#    Цепочка публикует ``interaction.created``, потому что в живом канале
#    событие несущее; у сида инвалидация СВОЯ и явная (``D-30``,
#    :func:`bump_index_epochs`), и она накрывает каждого клиента. Оставленные
#    события были бы вторым путём того же — и узел
#    ``test_a_reseed_works_after_the_contour_has_been_used`` покраснел бы по
#    существу: сид объявлен не порождающим событий шины.
#
# Отвергнутая альтернатива названа тоже: положить сессии ОТДЕЛЬНОЙ командой по
# образцу ``mailseed``. Отвергнута замером — у ``mailseed.append_mail`` нет ни
# одного продуктового вызывающего (только узел), то есть «отдельный шаг» в этом
# дереве означает механизм, которого нечем привести в действие. Ровно эту
# болезнь план 07-18 и лечит.

#: Приведение ``created_at`` к моменту события — для строк, положенных цепочкой.
#:
#: Канал приезжает ПАРАМЕТРОМ из реестра (:data:`_MESSENGER_CHANNEL_KEYS`), а не
#: литералом: имя канала живёт одним домом, и прибитое здесь разошлось бы с
#: реестром в день появления третьего канала — молча, потому что запрос не
#: падает от того, что не нашёл строк.
_MESSENGER_STAMP_SQL: Final[tuple[LiteralString, ...]] = (
    "update public.interaction set created_at = occurred_at"
    " where tenant_id = %(tenant_id)s and channel = any(%(channels)s)",
    "update public.history_event set created_at = occurred_at"
    " where tenant_id = %(tenant_id)s and source_kind = 'interaction'"
    "   and source_id in (select id from public.interaction"
    "                      where tenant_id = %(tenant_id)s and channel = any(%(channels)s))",
    "update app.messenger_message set created_at = occurred_at where tenant_id = %(tenant_id)s",
)

#: Снятие очереди публикации тенанта после прохода сессий. Разбор — выше.
_MESSENGER_OUTBOX_SQL: Final[LiteralString] = "delete from app.outbox where tenant_id = %s"


class _SeedCursor:
    """Курсор синхронного psycopg под асинхронным интерфейсом порта."""

    __slots__ = ("_cursor",)

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    async def fetchone(self) -> Any:
        return self._cursor.fetchone()

    async def fetchall(self) -> Any:
        return self._cursor.fetchall()

    @property
    def rowcount(self) -> int:
        """Сколько строк затронул оператор.

        **Третий проброс, а не третья работа.** Мост транспортный, и это
        единственное, чем он имеет право быть; ``rowcount`` — свойство КУРСОРА,
        которое отдаёт сам psycopg, и здесь оно только переносится через
        границу синхронного и асинхронного миров, как ``fetchone`` и
        ``fetchall`` выше. Ни одного шага цепочки в нём нет.

        Появился с планом ``09-21``, и появился по ЗАМЕРУ, а не про запас:
        ``telephony.retention.erase_recording`` читает ``cursor.rowcount`` у
        четырёх своих операторов (кэш, спаны, реплики, версии) — отчёт сметания
        обязан называть ЧЕТЫРЕ числа, потому что «удалено» без чисел отвечает
        «сработало» там, где расследованию нужно «что именно осталось». Без
        проброса первый же сидовый звонок в состоянии ``recording_deleted``
        падал бы на ``AttributeError``.
        """
        return int(self._cursor.rowcount)


class _SeedUnitOfWork:
    """:class:`corecrm.app.ports.UnitOfWork` поверх соединения загрузчика.

    **Мост транспортный, и это единственное, чем он имеет право быть.** Цепочка
    приёма объявлена асинхронной, потому что в бою её зовёт асинхронный воркер;
    загрузчик держит одно синхронное соединение владельца и одну транзакцию на
    весь сид. Мост переносит вызовы между этими двумя мирами и НЕ содержит ни
    одного шага цепочки: ни классификации, ни правила сессии, ни смещений.

    Цена названа прямо: роль здесь владельческая, RLS обходится, то есть эта
    посадка НЕ доказывает изоляцию тенанта. Она её и не предмет — изоляцию
    доказывает ``tests/integration/test_messenger_ingest.py`` под ролью
    приложения. Предмет здесь один: сессии в контуре появились ТЕМ ЖЕ путём,
    каким их кладёт канал.
    """

    __slots__ = ("_conn",)

    def __init__(self, conn: psycopg.Connection[TupleRow]) -> None:
        self._conn = conn

    async def execute(self, query: Any, params: Any = None, /) -> _SeedCursor:
        return _SeedCursor(self._conn.execute(query, params))


def write_messenger_sessions(
    conn: psycopg.Connection[TupleRow], dataset: Dataset
) -> tuple[int, int]:
    """Положить синтетические сессии продуктовой цепочкой. Возвращает ``(сессий, реплик)``.

    Реплики кладутся ПО ОЧЕРЕДИ, как это сделал бы живой канал: правило
    продолжения сессии, следующий свободный ``ord`` и координата реплики в теле
    считаются продуктом из того, что уже лежит в базе. Разделение «первая
    реплика открывает сессию, последующие растят» проверяется САМИМ сидом — это
    бесплатная сквозная проверка цепочки на каждом пересеве.

    **Исход КАЖДОЙ реплики проверяется, и это не педантизм.** Молчаливая посадка
    в ``triage`` (собеседник не опознан) или молчаливый повтор (ключ реплики
    совпал) дали бы зелёный сид над пустотой: контур загрузился, а переписки в
    нём нет, и обнаружилось бы это на экране, а не здесь.
    """
    material = messenger_material(dataset)
    if not material:
        return 0, 0

    uow = _SeedUnitOfWork(conn)
    tenant_id = dataset.tenant.id
    # Счётчик реплик ПО ЧАТУ, а не по сессии: ``message_id`` у платформы растёт
    # в пределах чата и через границы разговоров не сбрасывается. Счётчик по
    # сессии дал бы двум сессиям одного чата совпадающие ``external_key`` —
    # вторая сессия целиком опознавалась бы повтором и не появлялась бы вовсе.
    numbers: dict[str, int] = {}

    async def lay() -> int:
        laid = 0
        for session in material:
            opened_at = dataset.reference_now - timedelta(days=session.days_before)
            for index, reply in enumerate(session.replies):
                incoming = reply.direction == "in"
                numbers[session.chat_key] = numbers.get(session.chat_key, 0) + 1
                number = numbers[session.chat_key]
                occurred_at = opened_at + timedelta(minutes=reply.minutes_after)
                parsed = ParsedMessage(
                    external_key=f"{session.chat_key}:{number}",
                    chat_key=session.chat_key,
                    # Исходящая реплика приходит с ключом БОТА, а не клиента:
                    # приписать наш ответ учётной записи собеседника значило бы
                    # соврать в том самом поле, по которому цепочка ищет лицо.
                    sender_key=session.sender_key if incoming else MESSENGER_BOT_KEY,
                    sender_display=session.sender_display if incoming else MESSENGER_BOT_NAME,
                    text=reply.body,
                    occurred_at=occurred_at,
                    direction=reply.direction,
                    truncated=False,
                )
                recorded = await record_message(
                    uow,
                    tenant_id=tenant_id,
                    channel=session.channel,
                    parsed=parsed,
                    raw={
                        "update_id": number,
                        "message": {
                            "message_id": number,
                            "date": int(occurred_at.timestamp()),
                            "chat": {"id": session.chat_key},
                            "from": {"id": parsed.sender_key, "is_bot": not incoming},
                            "text": reply.body,
                        },
                    },
                )
                if recorded is None:
                    raise RuntimeError(
                        f"сид: реплика {index} чата {session.chat_key} сочтена повтором — "
                        "ключи реплик обязаны быть различны в пределах чата"
                    )
                if recorded.classification != CLASSIFICATION_HISTORY:
                    raise RuntimeError(
                        f"сид: реплика {index} чата {session.chat_key} отнесена в "
                        f"{recorded.classification!r}, а не в историю: собеседник не опознан, "
                        "и переписки в контуре не появится"
                    )
                expected = SESSION_OPENED if index == 0 else SESSION_CONTINUES
                if recorded.session != expected:
                    raise RuntimeError(
                        f"сид: реплика {index} чата {session.chat_key} дала исход "
                        f"{recorded.session!r}, ожидался {expected!r}: сессия, не выросшая "
                        "второй репликой, — это два отдельных разговора"
                    )
                laid += 1
        return laid

    replies = asyncio.run(lay())

    for statement in _MESSENGER_STAMP_SQL:
        conn.execute(statement, {"tenant_id": tenant_id, "channels": list(_MESSENGER_CHANNEL_KEYS)})
    conn.execute(_MESSENGER_OUTBOX_SQL, (tenant_id,))
    return len(material), replies


# ---------------------------------------------------------------------------
# Звонки — ПРОДУКТОВОЙ ЦЕПОЧКОЙ, а не вставкой
# ---------------------------------------------------------------------------
#
# **Разговоры кладёт** :func:`corecrm.app.telephony.ingest.record_call_event`
# **и писатели состояний рядом с ним, и это несущее решение, а не стиль.**
# Довод дословно тот же, что у мессенджера двумя разделами выше: вставка мимо
# цепочки удобнее ровно до первого расхождения, после которого она маскирует
# дефект. Параллельный путь не проверяет ни идемпотентность по
# ``(tenant_id, call_id)``, ни дописывание итога ВТОРЫМ событием пары, ни
# смещения спанов расшифровки, ни форму строки ленты — то есть контур выглядел
# бы рабочим при сломанной цепочке.
#
# ЧТО ЭТО СТОИЛО, НАЗВАНО ЗДЕСЬ ПОИМЁННО
# ---------------------------------------
#
# Совместимость живой цепочки с побайтово воспроизводимым сидом (``DATA-02``)
# стоила ТРЁХ правок, и каждая записана там, где живёт:
#
# 1. **Идентификаторы цепочки производны** от натуральных ключей
#    (``ingest.call_row_id``/``call_interaction_id``/``feed_event_id``). Правка
#    в ЦЕПОЧКЕ, а не здесь, и сделана она была планом ``09-06``: случайный
#    идентификатор — свойство цепочки, а не сида.
# 2. **Метки времени строк, положенных цепочкой, приводятся к моменту события**
#    (:data:`_CALL_STAMP_SQL`). Правка ЗДЕСЬ, а не в цепочке, по обратной
#    половине того же правила: в живом канале ``created_at = now()`` ВЕРНО —
#    строка правда записана сейчас, — а у сида все метки производны от
#    ``reference_now``, и это его объявленный инвариант, а не общий.
# 3. **Очередь публикации тенанта снимается после прохода**
#    (:data:`_CALL_OUTBOX_SQL`): ``record_call_event`` публикует
#    ``interaction.created``, и сид не имеет права оставить свежему контуру
#    очередь событий про синтетику.

#: Приведение меток времени к моменту события — ШЕСТЬ мест, а не три.
#:
#: **Почему у звонка их вдвое больше, чем у мессенджера, — ЗАМЕР, а не догадка.**
#: Три первых те же: строка провенанса, сессия и лента. Четвёртое и пятое
#: добавляет расшифровка: ``made_at`` и ``created_at`` версии и ``created_at``
#: реплики берут ``default now()`` (ревизия ``0031``), а у мессенджера строки
#: реплики одна и метка у неё одна.
#:
#: **ШЕСТОЕ место — фрагмент звонка, и оно отличается от мессенджерного
#: ИЗМЕРИМО.** У мессенджера ``created_at`` спана приезжает ПАРАМЕТРОМ
#: (``messenger/ingest.py:441-446``, связывается ``parsed.occurred_at``), поэтому
#: шестой строки каналу не нужно. У звонка тот же ``created_at`` стоит ЛИТЕРАЛОМ
#: ``now()`` в самом операторе (``telephony/transcript.py:369-374``), а кортежи
#: ``_span_rows`` метки времени не несут вовсе. ``public.content_span`` при этом
#: УЖЕ стоит в карте ``_READBACK`` вместе с колонкой ``created_at``, то есть без
#: шестой строки сверка двух прогонов покраснела бы на спанах звонка — и
#: покраснела бы по причине, которой в плане не было, неотличимо от пробы срывом.
#:
#: **Литерал ``now()`` в ``_INSERT_SPAN_SQL`` телефонии этот проход НЕ трогает, и
#: это решение с доводом, а не обход.** Превращение его в параметр лечило бы
#: причину, но: (1) потребовало бы нового аргумента у ``record_transcript`` и
#: правки всех её вызывающих — то есть правки ПРОДУКТОВОГО поведения ради сида;
#: (2) «как у соседей» ложно — писателей спанов в продукте ЧЕТЫРЕ, и счёт
#: ничейный: почта и мессенджер связывают параметром, документ
#: (``documents/intake.py:393-398``) и звонок пишут литералом, 2 из 4;
#: (3) противоречит правилу пункта 2 разбора выше.
#:
#: Канал и вид источника приезжают ПАРАМЕТРАМИ из продукта
#: (:data:`~corecrm.app.telephony.ingest.CALL_CHANNEL`), а не литералами: имя
#: канала живёт одним домом, и прибитое здесь разошлось бы с реестром молча —
#: запрос не падает от того, что не нашёл строк.
_CALL_STAMP_SQL: Final[tuple[LiteralString, ...]] = (
    "update app.call set created_at = started_at where tenant_id = %(tenant_id)s",
    "update public.interaction set created_at = occurred_at"
    " where tenant_id = %(tenant_id)s and channel = %(channel)s",
    "update public.history_event set created_at = occurred_at"
    " where tenant_id = %(tenant_id)s and source_kind = 'interaction'"
    "   and source_id in (select id from public.interaction"
    "                      where tenant_id = %(tenant_id)s and channel = %(channel)s)",
    "update app.call_transcript as t set made_at = c.started_at, created_at = c.started_at"
    "  from app.call as c"
    " where c.tenant_id = t.tenant_id and c.id = t.call_uuid and t.tenant_id = %(tenant_id)s",
    "update app.call_reply as r set created_at = c.started_at"
    "  from app.call_transcript as t, app.call as c"
    " where t.tenant_id = r.tenant_id and t.id = r.transcript_id"
    "   and c.tenant_id = t.tenant_id and c.id = t.call_uuid"
    "   and r.tenant_id = %(tenant_id)s",
    "update public.content_span as s set created_at = i.occurred_at"
    "  from public.interaction as i"
    " where i.tenant_id = s.tenant_id and i.id = s.source_id"
    "   and s.tenant_id = %(tenant_id)s and s.source_kind = %(channel)s",
)

#: Снятие очереди публикации тенанта после прохода звонков.
#:
#: Слово в слово повторяет :data:`_MESSENGER_OUTBOX_SQL`, и слито с ним НЕ
#: намеренно: очередь снимает ПРОХОД, сразу за собой, а проход мессенджера идёт
#: раньше — к моменту, когда цепочка звонков опубликует свои
#: ``interaction.created``, та очередь уже снята. Общая константа связала бы
#: судьбу двух проходов: день, когда один из них сузят (например до своих
#: subject'ов), молча сузил бы и второй.
_CALL_OUTBOX_SQL: Final[LiteralString] = "delete from app.outbox where tenant_id = %s"

#: Сторона дорожки сидового звонка (``D-12.1-32``, план ``12.1-23``) — правило позиции
#: обратного заполнения ``0049``: адрес звонка — первая, скачиваемая дорожка, и первой забор
#: кладёт ``-r`` = клиент (замер ``12.1-11``). Так база разработки, обновлённая до ``0049``, и
#: контур, засеянный после неё, несут одни и те же строки ``app.call_track``.
SEED_TRACK_SIDE: Final = "client"

#: Состояния, при которых байтов записи у звонка нет и присоединять нечего.
#: Множество закрытое: ошибка в нём означала бы либо звонок, застрявший в
#: ожидании навсегда, либо :func:`~corecrm.app.telephony.recording.attach_recording`,
#: позванный на строке, которая записи не ждёт.
_CALL_STATES_WITHOUT_RECORDING: Final[frozenset[str]] = frozenset(
    {TRANSCRIPT_STATE_INITIAL, STATE_AFTER_THE_WAIT}
)

#: Что печатает сид про ОТСУТСТВИЕ байтов записи. Строка объявления, а не
#: украшение вывода: см. разбор в докстроке :func:`write_calls`.
CALL_BYTES_ARE_NOT_SEEDED: Final = (
    "seed: БАЙТОВ записей звонков в контуре НЕТ — у сидового звонка есть адрес "
    "записи и нет самой записи, поэтому «Скачать запись» отвечает 404. Это "
    "объявленная заглушка, а не дефект: путь байтов с машины АТС отложен "
    "(D-09-17/D-09-18)"
)


def _call_tracks(
    conversation: CallConversation, *, client_name: str | None, internal_name: str | None
) -> tuple[RecognisedTrack, ...]:
    """Реплики материала — в дорожки писателя, по одной на сторону.

    Дорожка раздельной записи — это ОДНО плечо, то есть один человек, поэтому
    имя говорящего есть свойство дорожки, а не реплики (``09-08``). Имена сюда
    приезжают от ПРОДУКТА (``recording.speakers_of``), а не выдумываются здесь:
    второй ответ на вопрос «чей это номер» разошёлся бы с первым молча.
    """
    signature = RecognisedModel(
        # Подпись синтетическая и НАЗВАНА синтетической: она едет на экран
        # ответом на вопрос «чем сделано», и имя настоящей модели здесь соврало
        # бы — ни одна дорожка сида через распознаватель не проходила.
        model="seed-synthetic",
        model_revision="0",
        quantization="none",
        package_version="seed",
    )
    tracks: list[RecognisedTrack] = []
    for side in ("client", "internal"):
        replies = tuple(
            RecognisedReply(side=line.side, ts_from=line.ts_from, ts_to=line.ts_to, text=line.text)
            for line in conversation.replies
            if line.side == side
        )
        if not replies:
            continue
        tracks.append(
            RecognisedTrack(
                side=side,
                author=client_name if side == "client" else internal_name,
                model=signature,
                replies=replies,
            )
        )
    return tuple(tracks)


def write_calls(
    conn: psycopg.Connection[TupleRow], dataset: Dataset, *, store: DocumentStore
) -> tuple[int, int]:
    """Положить синтетические разговоры продуктовой цепочкой. Возвращает ``(звонков, реплик)``.

    Разговор кладётся ПАРОЙ событий ``StasisStart`` + ``ChannelDestroyed`` одного
    ``linkedid``, как это сделала бы АТС: строку заводит первое, итог разговора
    дописывает второе. Состояние расшифровки затем доводится ПИСАТЕЛЯМИ ПРОДУКТА,
    а не ``update``'ом сида:

    ==================== ============================================
    Состояние            Кто ставит
    ==================== ============================================
    ``awaiting_recording`` приёмник события (умолчание строки)
    ``no_recording``       :func:`~corecrm.app.telephony.recording.expire_awaiting_recordings`
    ``queued``             :func:`~corecrm.app.telephony.recording.attach_recording`
    ``transcribing``       :func:`~corecrm.app.telephony.recording.claim_for_transcription`
    ``done``               :func:`~corecrm.app.telephony.transcript.record_transcript`
    ``failed``             :func:`~corecrm.app.telephony.recording.mark_transcription_failed`
    ``recording_deleted``  :func:`~corecrm.app.telephony.retention.erase_recording`
    ==================== ============================================

    Порядок несущий: ``done`` ставится ДО удаления по сроку. После правки
    ``09-17`` писатель расшифровки на звонке в ``recording_deleted`` получает
    терминальный отказ, и обратный порядок уронил бы сид.

    **БАЙТОВ ЗАПИСИ СИД НЕ КЛАДЁТ, И ЭТО ОБЪЯВЛЕННАЯ ЗАГЛУШКА, А НЕ ДЕФЕКТ.**
    У сидового звонка есть АДРЕС записи (``recording_path`` и
    ``recording_sha256``) и нет самой записи: путь байтов с машины АТС отложен
    (``D-09-17``/``D-09-18``) и в объём этой итерации не входит по решению
    владельца. Следствие названо здесь и печатается в вывод сида
    (:data:`CALL_BYTES_ARE_NOT_SEEDED`): **«Скачать запись» у сидового звонка
    отвечает 404**. По правилу проекта заглушка допустима только явная — с логом
    и зафиксированным ограничением; тихой она быть не имеет права. Обе половины
    объявления утверждает узел ``tests/boundary/test_seed_call_path.py``.

    **Исход КАЖДОГО вызова проверяется, и это не педантизм.** Два из четырёх
    исходов приёмника МОЛЧАТ: «номер не сопоставлен лицу» отдаёт
    ``interaction_id is None`` (звонка не будет в истории клиента), а недосланный
    конец пары отдаёт ``finished is not True`` (звонок останется без
    длительности — CR-01, воспроизведённый в данных). Оба превращаются в
    ``RuntimeError`` с текстом: зелёный сид над пустотой обнаружился бы на
    экране, а не здесь.

    ``store`` приезжает АРГУМЕНТОМ, а не импортируется синглтоном внутри:
    загрузчик не знает, смонтировано ли хранилище, и обязан получить его
    снаружи. Отсутствующий файл для него — законный исход (``_drop_bytes``
    вернёт «снято: нет»), и отказом это не является — ровно потому, что байтов
    сид и не клал.

    **Цена владельческой роли названа прямо.** Мост :class:`_SeedUnitOfWork`
    обходит RLS, и один из семи писателей — ``expire_awaiting_recordings`` —
    БЕЗ предиката по тенанту (его ставит RLS). На владельческом соединении он
    увидел бы и чужие строки. Поэтому исход прохода сверяется РАВЕНСТВОМ
    МНОЖЕСТВ с тем, что проход ожидал перевести: чужая строка, попавшая под
    сметание, становится громким отказом, а не тихой правкой соседнего контура.
    """
    material = call_material(dataset)
    if not material:
        return 0, 0

    uow = _SeedUnitOfWork(conn)
    tenant_id = dataset.tenant.id
    reference_now = dataset.reference_now

    async def lay() -> tuple[int, int]:
        laid: list[tuple[CallConversation, UUID]] = []
        for conversation in material:
            started_at = reference_now - timedelta(
                days=conversation.days_before, minutes=conversation.minutes_before
            )
            events = call_events(conversation, started_at=started_at)
            row_id: UUID | None = None
            for index, event in enumerate(events):
                recorded = await record_call_event(uow, tenant_id=tenant_id, event=event)
                if recorded is None:
                    raise RuntimeError(
                        f"сид: событие {index} разговора {conversation.call_id} строки звонка "
                        "не завело — приёмник счёл его шумом, то есть тип события разошёлся "
                        "с `ingest.CALL_EVENT_TYPES`"
                    )
                if recorded.interaction_id is None:
                    raise RuntimeError(
                        f"сид: разговор {conversation.call_id} не сопоставлен лицу по номеру "
                        f"{conversation.counterpart!r}: строка звонка есть, а истории клиента "
                        "не появится. Телефонная идентичность носителя обязана лежать в "
                        "`public.identity` (kind='phone') ДО прохода"
                    )
                if index == 0:
                    row_id = recorded.call_row_id
                elif recorded.finished is not True:
                    raise RuntimeError(
                        f"сид: второе событие разговора {conversation.call_id} не дописало итог "
                        "(`finished` не True): звонок остался бы без длительности — это CR-01, "
                        "воспроизведённый в данных"
                    )
            assert row_id is not None  # первое событие пары есть всегда
            laid.append((conversation, row_id))

        # 1. Байты — всем, у кого состояние их предполагает. Раньше сметания
        #    ожиданий: присоединение законно и из `no_recording`, но нам нужно,
        #    чтобы сметание НЕ трогало эти строки. Писатель — тот же, что у команды
        #    `call.attach_recording` (`attach_tracks`, ревизия `0049`): адрес звонка и
        #    строка `app.call_track` одной транзакцией (`D-12.1-32`).
        for conversation, row_id in laid:
            if conversation.transcript_state in _CALL_STATES_WITHOUT_RECORDING:
                continue
            attached = await attach_tracks(
                uow,
                call_uuid=row_id,
                tracks=(
                    RecordingTrack(
                        content_hash=conversation.recording_sha256,
                        side=SEED_TRACK_SIDE,
                        filename=conversation.recording_name,
                        recording_format=TELEPHONY_RECORDING_FORMAT,
                    ),
                ),
            )
            if attached is None:
                raise RuntimeError(
                    f"сид: запись разговора {conversation.call_id} не присоединилась — "
                    f"состояние строки не допускает присоединения"
                )

        # 2. Сметание ожиданий — ПРОДУКТОВЫМ проходом, одним на весь набор.
        #    Порог считает он сам из `RECORDING_WAIT`; ждущие записи разговоры
        #    материала моложе четырёх часов и под него не попадают.
        expected_expired = {
            row_id
            for conversation, row_id in laid
            if conversation.transcript_state == STATE_AFTER_THE_WAIT
        }
        given_up = set(await expire_awaiting_recordings(uow, now=reference_now))
        if given_up != expected_expired:
            raise RuntimeError(
                "сид: сметание просроченных ожиданий перевело не то, что проход ожидал: "
                f"лишние {sorted(map(str, given_up - expected_expired))}, "
                f"недостающие {sorted(map(str, expected_expired - given_up))}. Выборка "
                "сметания предиката по тенанту не несёт (его ставит RLS), а сид идёт ролью "
                "владельца — лишние строки означают чужой контур"
            )

        # 3. Заявка, расшифровка, отказ — по каждому разговору в порядке, в
        #    котором эти состояния наступают в поставке.
        replies = 0
        for conversation, row_id in laid:
            state = conversation.transcript_state
            # Три состояния заявки не требуют: два из них записи не имеют вовсе,
            # третье её только что получило. Множество берётся объявленное, а не
            # набирается заново: второй список тех же значений разошёлся бы с
            # первым молча.
            if state in _CALL_STATES_WITHOUT_RECORDING or state == STATE_AFTER_ATTACH:
                continue
            if not await claim_for_transcription(uow, call_uuid=row_id):
                raise RuntimeError(
                    f"сид: разговор {conversation.call_id} не удалось взять в расшифровку — "
                    f"состояние строки уже не {STATE_AFTER_ATTACH!r}"
                )
            if state == STATE_WHILE_TRANSCRIBING:
                continue
            if state == STATE_AFTER_FAILURE:
                if not await mark_transcription_failed(
                    uow, call_uuid=row_id, refusal="seed:synthetic-failure"
                ):
                    raise RuntimeError(
                        f"сид: разговор {conversation.call_id} не удалось пометить неудавшимся"
                    )
                continue

            speakers = await speakers_of(uow, call_uuid=row_id)
            if speakers is None:
                raise RuntimeError(
                    f"сид: имён говорящих у разговора {conversation.call_id} не видно — "
                    "строки звонка нет"
                )
            written = await record_transcript(
                uow,
                tenant_id=tenant_id,
                call_uuid=row_id,
                tracks=_call_tracks(
                    conversation,
                    client_name=speakers.of("client"),
                    internal_name=speakers.of("internal"),
                ),
                transcript_state=TRANSCRIPT_STATE_DONE,
            )
            replies += written.replies_written

            if state == STATE_AFTER_DELETION:
                # Удаление по сроку — ПОСЛЕ `done`, и порядок несущий: писатель
                # расшифровки на звонке в `recording_deleted` получает
                # терминальный отказ (правка 09-17).
                #
                # `now` передаётся ЯВНО и производно от `reference_now`: без
                # него `_MARK_SQL` берёт `coalesce(%s, now())`, то есть часы
                # БАЗЫ, и колонка `recording_deleted_at` — она перечислена в
                # карте `_READBACK` — разошлась бы между двумя прогонами.
                erased = await erase_recording(
                    uow,
                    store,
                    call_uuid=row_id,
                    now=reference_now
                    - timedelta(days=conversation.days_before, minutes=conversation.minutes_before),
                )
                if erased is None:
                    raise RuntimeError(
                        f"сид: запись разговора {conversation.call_id} не удалось стереть — "
                        "строки звонка не видно"
                    )
                replies -= erased.replies_removed
        return len(laid), replies

    calls, replies = asyncio.run(lay())

    for statement in _CALL_STAMP_SQL:
        conn.execute(statement, {"tenant_id": tenant_id, "channel": CALL_CHANNEL})
    conn.execute(_CALL_OUTBOX_SQL, (tenant_id,))
    return calls, replies


# ---------------------------------------------------------------------------
# Явный бамп epoch: вторая половина инвалидации (D-30)
# ---------------------------------------------------------------------------

#: Максимальный ``epoch`` тенанта. Читается **ДО уборки**, и это не деталь.
#:
#: Уборка сносит ``app.index_state`` целиком — иначе внешний ключ на
#: ``app.tenant`` не даст удалить самого тенанта. Значит после загрузки счётчик
#: начинается заново, и воркер, державший store с ``epoch = 1``, после пересида
#: считал бы его свежим: индекс, собранный по СТАРОМУ корпусу, отвечал бы на
#: вопросы по новому. Монотонность через пересид держится только тем, что
#: максимум снят раньше уборки.
_MAX_INDEX_EPOCH: Final[LiteralString] = (
    "select coalesce(max(epoch), 0) from app.index_state where tenant_id = %s"
)

#: Бамп epoch тронутых клиентов — **ОДНИМ явным запросом** (D-30).
#:
#: Загрузчик пишет в БД напрямую, мимо шины команд, поэтому событий в
#: ``app.outbox`` он не порождает. Подделать их он тоже не должен: подделанное
#: событие неотличимо от настоящего в журнале, который существует ради
#: достоверности. Остаётся прямая правка того же столбца, в который смотрит
#: индексатор, — одна форма устаревания на оба пути записи.
#:
#: ``scope_kind='client'`` и ``audience='user'`` — те же значения, что пишет
#: воркер (``corecrm_worker.indexer``). Разойдись они, бамп попадал бы в строки,
#: которых воркер не читает: сид «инвалидировал» бы индекс, а тот оставался бы
#: свежим.
#:
#: ``on conflict`` нужен потому, что строка может уже существовать: уборка
#: сносит строки ТЕКУЩЕГО тенанта, а загрузка идёт одной транзакцией, и повторный
#: вызов внутри неё обязан быть безопасным.
_BUMP_INDEX_EPOCHS: Final[LiteralString] = """
insert into app.index_state (tenant_id, scope_kind, scope_id, audience, epoch, chunker_version)
select c.tenant_id, 'client', c.id, 'user', %s, %s
  from public.client c
 where c.tenant_id = %s
on conflict (tenant_id, scope_kind, scope_id, audience)
do update set epoch = app.index_state.epoch + 1
"""


def max_index_epoch(conn: psycopg.Connection[TupleRow], tenant_id: Any) -> int:
    """Наибольший ``epoch`` тенанта. Ноль, если состояния индекса нет.

    Зовётся ДО уборки: разбор — у :data:`_MAX_INDEX_EPOCH`.
    """
    row = conn.execute(_MAX_INDEX_EPOCH, (tenant_id,)).fetchone()
    return 0 if row is None else int(row[0])


def bump_index_epochs(
    conn: psycopg.Connection[TupleRow], tenant_id: Any, *, base_epoch: int
) -> int:
    """Поднять ``epoch`` каждого клиента тенанта. Возвращает число тронутых строк.

    ``base_epoch`` — максимум, снятый до уборки. Новые строки получают
    ``base_epoch + 1``, то есть строго больше любого числа, которое воркер мог
    запомнить до пересида.
    """
    cursor = conn.execute(_BUMP_INDEX_EPOCHS, (base_epoch + 1, ACTIVE_CHUNKER_VERSION, tenant_id))
    return int(cursor.rowcount)


def _span_values(
    *,
    tenant_id: Any,
    source_kind: str,
    source_id: Any,
    subject_id: Any,
    raw_body: str,
    occurred_at: Any,
    subject: str | None = None,
    sender: str | None = None,
    direction: str | None = None,
) -> list[tuple[Any, ...]]:
    """Параметры вставки одной записи. Порядок значений повторяет ``_ACTIVE_SPAN_INSERT``."""
    return [
        (
            span.id,
            tenant_id,
            source_kind,
            source_id,
            span.ord,
            span.chunker_version,
            subject_id,
            span.char_from,
            span.char_to,
            span.quote,
            span.text,
            occurred_at,
        )
        for span in chunk_record(
            source_id=source_id,
            raw_body=raw_body,
            occurred_at=occurred_at,
            subject=subject,
            sender=sender,
            direction=direction,
        )
    ]


def load(
    dataset: Dataset,
    *,
    database_url: str,
    hasher: Callable[[str], str] = hash_password,
    announce: Callable[[str], None] = _say,
    store: DocumentStore = DOCUMENT_STORE,
) -> LoadReport:
    """Загрузить набор в БД. Возвращает отчёт о том, что произошло.

    Одна транзакция на весь сид: половина загруженного контура хуже пустого,
    потому что выглядит рабочей. Триггеры включаются в ``finally`` **и** были бы
    восстановлены откатом транзакции — два независимых механизма, потому что
    оставленный выключенным триггер аудита это ``T-01-10-03``, и одного мало.

    ``store`` — порт БАЙТОВ, и он стоит на границе, а не внутри прохода звонков:
    тот не знает, смонтировано ли хранилище, и обязан получить его снаружи
    (разбор — в докстроке :func:`write_calls`). Умолчание — тот же единственный
    экземпляр, который поверхность кладёт в шину команд; корень он читает из
    настройки при каждом обращении, поэтому снимок здесь не делается.
    """
    triggers: tuple[tuple[str, str], ...] = ()
    counts: dict[str, int] = {}
    with psycopg.connect(psycopg_dsn(database_url), autocommit=False) as conn:
        # Максимум epoch снимается ДО уборки — разбор у `_MAX_INDEX_EPOCH`.
        base_epoch = max_index_epoch(conn, dataset.tenant.id)
        triggers = audit_triggers_of(conn)
        announce(
            "seed: гасим триггеры аудита и append-only на время загрузки: "
            + ", ".join(f"{table}.{name}" for table, name in triggers)
        )
        log.info("seed.triggers.disable", triggers=[f"{t}.{n}" for t, n in triggers])
        try:
            set_triggers(conn, triggers, enabled=False)

            for table in WIPE_ORDER:
                deleted = conn.execute(wipe_statement(table), (dataset.tenant.id,)).rowcount
                if deleted:
                    log.info("seed.wiped", table=table, rows=deleted)
            conn.execute("delete from app.tenant where id = %s", (dataset.tenant.id,))

            with conn.cursor() as cursor:
                for table in _WRITE_ORDER:
                    rows = _rows_for(table, dataset, hasher)
                    cursor.executemany(_INSERTS[table], rows)
                    counts[table] = len(rows)

            # Проход активной версии — в ТОЙ ЖЕ транзакции, что и всё остальное.
            # Отдельная транзакция дала бы состояние «корпус версии 0 загружен,
            # корпуса активной версии нет», то есть контур, который выглядит
            # рабочим и на первом же вопросе отвечает «не нашёл».
            skipped, active = write_active_spans(conn, dataset.tenant.id)

            # Мессенджерные сессии — ПОСЛЕ прохода активной версии, и порядок
            # здесь несущий. Проход читает каждое ``interaction`` класса
            # ``observed`` и нарезает его заново; цепочка приёма спаны своей
            # сессии УЖЕ положила (они и есть вход индекса ASK). Пройди он
            # позже — каждая сессия получила бы второй набор фрагментов той же
            # активной версии, то есть удвоенный корпус и двойные ссылки.
            sessions, replies = write_messenger_sessions(conn, dataset)

            # Звонки — ПОСЛЕ прохода активной версии и по той же причине, по
            # которой после него идут сессии: проход читает каждое
            # ``interaction`` класса ``observed`` и нарезает его заново, а
            # писатель расшифровки спаны своей версии УЖЕ положил. Пройди он
            # позже — каждый разговор получил бы второй набор фрагментов той же
            # активной версии, то есть удвоенный корпус и двойные ссылки.
            calls, call_replies = write_calls(conn, dataset, store=store)

            # Явный бамп epoch — вторая половина инвалидации (D-30). В ТОЙ ЖЕ
            # транзакции: отдельная дала бы состояние «корпус новый, индекс
            # объявлен свежим», то есть ровно тот отказ, против которого бамп и
            # написан.
            invalidated = bump_index_epochs(conn, dataset.tenant.id, base_epoch=base_epoch)
        finally:
            _restore_triggers(conn, triggers, announce=announce)
        conn.commit()

    announce(
        f"seed: спанов активной версии ({ACTIVE_CHUNKER_VERSION}): {active}; "
        f"писем без карточки пропущено: {skipped}"
    )
    announce(f"seed: мессенджерных сессий {sessions} ({replies} реплик) — положены цепочкой приёма")
    announce(
        f"seed: звонков {calls} ({call_replies} реплик расшифровки) — положены цепочкой приёма"
    )
    # Строка про отсутствие байтов идёт СРАЗУ за строкой про число звонков, а не
    # в конце вывода: администратор читает первые строки, и объявление заглушки,
    # оторванное от предмета, читается как общая оговорка.
    announce(CALL_BYTES_ARE_NOT_SEEDED)
    announce(
        f"seed: epoch индекса поднят у {invalidated} клиентов "
        f"(с {base_epoch} до {base_epoch + 1}) — store'ы воркера пересоберутся"
    )
    log.info("seed.active_spans", written=active, skipped_without_client=skipped)
    log.info("seed.index_epoch", clients=invalidated, epoch=base_epoch + 1)

    accounts = tuple(
        (user.email, user.password) for user in dataset.users if user.password is not None
    )
    report = LoadReport(
        tenant_id=str(dataset.tenant.id),
        profile=dataset.profile.name,
        digest=dataset_digest(dataset),
        counts=counts,
        triggers=triggers,
        accounts=accounts,
        active_spans=active,
        skipped_without_client=skipped,
        messenger_sessions=sessions,
        messenger_replies=replies,
        calls=calls,
        call_replies=call_replies,
    )
    log.info("seed.loaded", tenant_id=report.tenant_id, profile=report.profile, **counts)
    return report


def _silent(_line: str) -> None:
    """Печать, которой нет. Умолчание :func:`wipe_tenant` — разбор там же."""


# ---------------------------------------------------------------------------
# Приведение меток времени сделок (план 10-26)
# ---------------------------------------------------------------------------
#
# ПОЧЕМУ ЭТО ОТДЕЛЬНЫЙ ПРОХОД, А НЕ ЧАСТЬ ``load``
# ------------------------------------------------
#
# Сделки кладутся ПОСЛЕ загрузки и КОМАНДАМИ (``cli.seed_deals``), потому что
# их ценность — не строка ``app.deal``, а строка ``action_log``, образ в
# ``audit.change_log`` и строка ленты, из которой берётся кнопка «Откатить».
# Внутри ``load`` триггеры аудита погашены, и образов не появилось бы ни одного.
#
# Значит метки приводятся третьим тактом: погасить — поправить — включить.
# **Владельцем, и это не вкус.** Замер по ``information_schema.column_privileges``
# (2026-09-28): у роли ``corecrm_app`` на ``app.deal`` есть UPDATE ровно на
# шести колонках (``amount``, ``client_id``, ``currency``, ``stage_entered_at``,
# ``stage_id``, ``title``, ``updated_at``), и ``created_at`` среди них нет —
# бухгалтерскую метку прикладная роль не переписывает по построению схемы.
# ``public.history_event`` вдобавок append-only с ревизии ``0003``: её строку не
# изменить вообще никому, пока триггер стоит.
#
# **Правка ЗДЕСЬ, а не в командах**, и правило ровно то же, по которому
# приводятся метки звонков и сессий: в живом контуре ``now()`` в операторе
# ВЕРЕН — сделка правда заведена сейчас, — а у сида все метки производны от
# ``reference_now``, и это ЕГО объявленный инвариант, а не общий. Превращение
# литерала в параметр потребовало бы нового поля у двух команд реестра и новой
# колонки в их tool-схемах — то есть правки продуктового контракта ради сида.
#
# **Счёт писателей назван числом.** ``stage_entered_at`` в продукте пишут ТРИ
# оператора: ``deal_create._INSERT_SQL`` (``now()`` литералом),
# ``deal_move_stage._UPDATE_SQL`` (``now()`` литералом) и
# ``stage_archive`` — единственный, который колонку НЕ трогает намеренно
# (сделка приезжает на соседнюю стадию вместе со своей датой). Два из трёх
# литералом, и «как у соседей» здесь ничего не решает: решает то, что параметр
# пришлось бы протащить через реестр команд, схему инструмента агента и
# HTTP-контракт.

#: Что приводится. Три оператора, и каждый свой:
#:
#: 1. сама сделка — ``stage_entered_at`` (по нему доска считает «сколько дней
#:    висит»), ``created_at`` и ``updated_at``;
#: 2. строка ленты о ЗАВЕДЕНИИ — к моменту заведения;
#: 3. строка ленты о ПЕРЕНОСЕ — к моменту входа на стадию.
#:
#: Разделение 2 и 3 несущее: лента упорядочена по ``occurred_at``, и приведи обе
#: строки к одному моменту — порядок пары «заведена / перенесена» определялся бы
#: тай-брейком, а не событиями.
#:
#: Имена команд приезжают ПАРАМЕТРАМИ из реестра, а не литералами: имя команды
#: живёт одним домом (``Meta.name``), и прибитое здесь разошлось бы с реестром
#: молча — запрос не падает от того, что не нашёл строк.
_DEAL_STAMP_SQL: Final[tuple[LiteralString, ...]] = (
    "update app.deal as d"
    "   set stage_entered_at = v.entered_at,"
    "       created_at = v.created_at,"
    "       updated_at = greatest(v.entered_at, v.created_at)"
    "  from (select * from unnest(%(ids)s::uuid[], %(entered)s::timestamptz[],"
    "                            %(created)s::timestamptz[])"
    "          as t(deal_id, entered_at, created_at)) as v"
    " where d.id = v.deal_id and d.tenant_id = %(tenant_id)s",
    "update public.history_event as e"
    "   set occurred_at = d.created_at, created_at = d.created_at"
    "  from app.deal as d"
    " where d.tenant_id = e.tenant_id and d.id = (e.payload ->> 'deal_id')::uuid"
    "   and e.tenant_id = %(tenant_id)s and e.tool = %(created_tool)s",
    "update public.history_event as e"
    "   set occurred_at = d.stage_entered_at, created_at = d.stage_entered_at"
    "  from app.deal as d"
    " where d.tenant_id = e.tenant_id and d.id = (e.payload ->> 'deal_id')::uuid"
    "   and e.tenant_id = %(tenant_id)s and e.tool = %(moved_tool)s",
    "update app.pipeline set created_at = %(reference_now)s,"
    "       updated_at = %(reference_now)s where tenant_id = %(tenant_id)s",
    "update app.stage set created_at = %(reference_now)s,"
    "       updated_at = %(reference_now)s where tenant_id = %(tenant_id)s",
)

#: Таблицы, чьи триггеры гасятся на время приведения. Подмножество
#: :data:`AUDIT_TRIGGER_TABLES`, а не весь список: гасить надо ровно там, где
#: трогаются строки, и погашенный лишний триггер — это окно, которого можно не
#: открывать.
_DEAL_STAMP_TABLES: Final[tuple[str, ...]] = (
    "app.deal",
    "app.pipeline",
    "app.stage",
    "public.history_event",
)


#: Снятие очереди публикации тенанта после прохода сделок — НОГА ВЛАДЕЛЬЦА.
#:
#: **Перенесено из ``cli.seed_deals`` планом ``11-23``, а не скопировано: дом один**
#: (узел по AST в ``tests/seed/test_seed_cli.py`` — «уборка очереди прохода сделок
#: имеет один дом на ноге владельца»).
#: Проход сделок с этого плана идёт под ролью политик (:func:`narrowed_dsn`), а
#: прикладной роли на ``app.outbox`` выданы только ``select, insert`` (ревизия
#: ``0004``): уборка под суженным проходом упала бы ``InsufficientPrivilege``
#: (замер плана на свежем кластере). Выдавать ``delete`` ради сида — значит
#: расширить права продукта ради инструмента; поэтому уборка стоит здесь, в той
#: же транзакции владельца, что приведение меток времени.
#:
#: Текст тот же, что у :data:`_MESSENGER_OUTBOX_SQL` и ``_CALL_OUTBOX_SQL``, и
#: слито с ними НЕ намеренно — по их же доводу: очередь снимает ПРОХОД, сразу за
#: собой. Шина публикует доменное событие каждой команды, и сид не имеет права
#: оставить свежему контуру очередь событий про синтетику.
_DEAL_OUTBOX_SQL: Final[LiteralString] = "delete from app.outbox where tenant_id = %s"

#: Роль, для которой написаны политики изоляции, — ИЗ КАТАЛОГА.
#:
#: Таблица людей (``app.app_user``) выбрана потому, что она есть у КАЖДОГО
#: контура и держит политику ``tenant_isolation`` той же формы, что каждая
#: доменная таблица (ревизия ``0001``). Литерал имени роли был бы ещё одним её
#: домом — после ревизий, ``conftest`` и поставки (``deploy/initdb/10-roles.sql``).
_POLICY_ROLE_SQL: Final[LiteralString] = (
    "select unnest(roles) from pg_catalog.pg_policies"
    " where schemaname = 'app' and tablename = 'app_user' and policyname = 'tenant_isolation'"
)


def policy_role(database_url: str) -> str:
    """Имя роли, для которой написана политика ``tenant_isolation`` таблицы людей.

    Ровно одна роль, и не ``public`` — иначе громкий отказ: при двух ролях
    неясно, под какой проход сужать, а ``public`` не роль, под которую можно
    встать. Читает владелец: каталог политик ему виден целиком.
    """
    with psycopg.connect(psycopg_dsn(database_url), autocommit=True) as conn:
        roles = sorted(str(row[0]) for row in conn.execute(_POLICY_ROLE_SQL).fetchall())
    if len(roles) != 1 or roles[0] == "public":
        raise RuntimeError(
            f"политика tenant_isolation таблицы app.app_user написана для ролей {roles}, а "
            "проход сделок сужается ровно до одной роли политик: сузить его не до чего"
        )
    return roles[0]


def narrowed_dsn(database_url: str, role: str) -> str:
    """DSN владельца, на котором сервер сразу встаёт в роль политик (``SET ROLE``).

    Параметр подключения ``options=-c role=<роль>``: соединение отвечает
    ``current_user`` = роль политик при ``session_user`` = владелец (замер плана
    ``11-23`` на свежем кластере), и роль переживает ``RESET ROLE`` и
    ``RESET ALL`` — это значение роли по умолчанию для сеанса. Схема (в том числе
    диалект ``+psycopg``), хост, учётка и остальные параметры сохраняются; уже
    заданные ``options`` ДОПОЛНЯЮТСЯ — libpq взял бы второй ключ и потерял бы
    первый.

    Строку libpq ``ключ=значение`` функция не сужает и отказывает громко: тихо
    вернуть DSN владельца значило бы снова пустить проход мимо политик.
    """
    from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

    if "://" not in database_url:
        raise ValueError(
            "DSN сида — строка libpq «ключ=значение», а не адрес вида scheme://: "
            "проход сделок не может сузить её до роли политик"
        )
    parts = urlsplit(database_url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    given = [value for key, value in query if key == "options"]
    rest = [(key, value) for key, value in query if key != "options"]
    options = " ".join([*given, f"-c role={role}"])
    return urlunsplit(
        parts._replace(query=urlencode([*rest, ("options", options)], quote_via=quote))
    )


def stamp_deals(
    database_url: str,
    *,
    tenant_id: Any,
    reference_now: datetime,
    entered_at: Sequence[tuple[Any, datetime, datetime]],
    announce: Callable[[str], None] = _silent,
) -> int:
    """Привести метки времени сделок к опорному «сейчас» и снять очередь прохода.

    Возвращает число сделок. ``entered_at`` — тройки ``(идентификатор сделки,
    момент входа на стадию, момент заведения)``, посчитанные проходом от
    ``dataset.reference_now``. Считает их ПРОХОД, а не эта функция: второе
    выражение точки отсчёта означало бы, что смещение можно посчитать от чужого
    «сейчас».

    **Очередь публикации снимается здесь ВСЕГДА** — и при пустом материале
    сделок: воронку и стадии проход кладёт командами в любом случае, и их
    события лежат в очереди (:data:`_DEAL_OUTBOX_SQL`, довод там же).

    Триггеры возвращаются и ``finally``, и откатом транзакции — два независимых
    механизма, потому что оставленный выключенным триггер аудита это
    ``T-01-10-03``, и одного мало. Разбор — у :func:`load`, форма та же.
    """
    from corecrm.app.commands.deal_create import CreateDeal
    from corecrm.app.commands.deal_move_stage import MoveDealStage

    ids = [str(deal_id) for deal_id, _, _ in entered_at]
    entered = [moment for _, moment, _ in entered_at]
    created = [moment for _, _, moment in entered_at]
    params: dict[str, Any] = {
        "tenant_id": tenant_id,
        "ids": ids,
        "entered": entered,
        "created": created,
        "created_tool": CreateDeal.Meta.name,
        "moved_tool": MoveDealStage.Meta.name,
        "reference_now": reference_now,
    }

    triggers: tuple[tuple[str, str], ...] = ()
    with psycopg.connect(psycopg_dsn(database_url), autocommit=False) as conn:
        if ids:
            triggers = audit_triggers_of(conn, _DEAL_STAMP_TABLES)
            try:
                set_triggers(conn, triggers, enabled=False)
                for statement in _DEAL_STAMP_SQL:
                    conn.execute(statement, params)
            finally:
                _restore_triggers(conn, triggers, announce=_silent)
        # Очередь — ПОСЛЕ меток и в той же транзакции владельца, с триггерами на
        # месте: у `app.outbox` триггера аудита нет, гасить нечего.
        conn.execute(_DEAL_OUTBOX_SQL, (tenant_id,))
        conn.commit()

    if not ids:
        return 0
    announce(
        f"seed: метки времени {len(ids)} сделок приведены к опорному «сейчас» "
        f"(гасились триггеры: {', '.join(f'{table}.{name}' for table, name in triggers)})"
    )
    log.info("seed.deals.stamped", tenant_id=str(tenant_id), deals=len(ids))
    return len(ids)


def wipe_tenant(
    database_url: str,
    *,
    tenant_id: Any,
    announce: Callable[[str], None] = _silent,
) -> int:
    """Убрать контур ОДНОГО тенанта по идентификатору. Возвращает число удалённых строк.

    **Зачем отдельно от** :func:`load`. Уборка внутри загрузки привязана к тенанту
    ЗАГРУЖАЕМОГО набора, поэтому смена профиля с объявляющего соседа на не
    объявляющего оставляла соседний контур жить целиком — вместе с работающими
    синтетическими учётками, — а команда печатала один тенант, один дайджест и
    писала ``seed.done``. То есть модель оператора и база расходились, и об этом
    не было сказано нигде (``WR-05``). Снять соседа изнутри ``load`` нельзя: она
    грузит НАБОР, а тут набора нет по условию — профиль его не объявляет.

    **Возвращается ЧИСЛО, а не** ``None``: без него вызывающий не может отличить
    «убрали» от «убирать было нечего», и печать о снятом соседе появлялась бы на
    профилях, где соседа никогда не было. Считаются все удалённые строки, включая
    саму строку ``app.tenant``, поэтому ноль означает «такого тенанта в базе нет».

    Список таблиц — продуктовый :data:`WIPE_ORDER`, второй копии здесь не
    заводится: копия расходится молча, и это уже стоило семи красных узлов разом
    (разбор — в докстроке почти-двойника
    ``tests/seed/test_seed_cli.py::_wipe_seed_tenant``). **Свести двойника с этой
    функцией — ОСТАТОК с адресатом, а не забытая уборка:** файл тестов сида
    принадлежит плану ``02-64`` (волна 33), и правка его из волны 34 снесла бы
    чужую работу; запись об остатке — в SUMMARY плана ``02-65``.

    Одна транзакция на всю уборку: половина снятого контура хуже целого, потому
    что выглядит рабочей. Триггеры возвращаются в ``finally`` и, независимо от
    него, откатом транзакции — те же два механизма и по той же причине, что в
    :func:`load` (``T-01-10-03``).

    **Умолчание** ``announce`` **— МОЛЧАНИЕ, в отличие от** :func:`load`. Уборка
    зовётся на КАЖДОМ прогоне профиля без соседа (``small``, ``large``), а их
    вывод неподвижен по требованию и стережётся узлом (``02-58``): печать
    «триггеры включены обратно» на каждом таком прогоне сдвинула бы его. Что
    сказать — решает вызывающий, и решает по возвращённому числу. Журнал
    ``structlog`` при этом пишется всегда, поэтому молчание печати не означает
    молчания следа.
    """
    deleted = 0
    triggers: tuple[tuple[str, str], ...] = ()
    with psycopg.connect(psycopg_dsn(database_url), autocommit=False) as conn:
        triggers = audit_triggers_of(conn)
        try:
            set_triggers(conn, triggers, enabled=False)
            for table in WIPE_ORDER:
                rows = conn.execute(wipe_statement(table), (tenant_id,)).rowcount
                if rows:
                    log.info("seed.tenant_wiped", table=table, rows=rows)
                deleted += max(rows, 0)
            tenant_rows = conn.execute(
                "delete from app.tenant where id = %s", (tenant_id,)
            ).rowcount
            deleted += max(tenant_rows, 0)
        finally:
            _restore_triggers(conn, triggers, announce=announce)
        conn.commit()

    log.info("seed.tenant_wipe.done", tenant_id=str(tenant_id), rows=deleted)
    return deleted


def _restore_triggers(
    conn: psycopg.Connection[TupleRow],
    triggers: tuple[tuple[str, str], ...],
    *,
    announce: Callable[[str], None],
) -> None:
    """Вернуть триггеры на место, чем бы ни кончилась загрузка (``T-01-10-03``).

    **``ALTER TABLE`` в аварийной транзакции выполнять нельзя.** Если загрузка
    упала ошибкой БД (нарушение уникальности, например), транзакция уже в
    состоянии ``INERROR``, и любой следующий запрос в ней даёт
    ``InFailedSqlTransaction`` — то есть ``finally`` подменил бы настоящую
    причину отказа своей собственной. Восстановление в этом случае делает откат
    транзакции: погашение триггеров транзакционно и откатывается вместе со всем
    остальным. Второй механизм остаётся вторым механизмом, а не превращается в
    маскировщик первого.
    """
    if conn.info.transaction_status == TransactionStatus.INERROR:
        announce("seed: загрузка прервана, триггеры вернёт откат транзакции")
        log.warning("seed.triggers.restore_by_rollback")
        return
    set_triggers(conn, triggers, enabled=True)
    announce("seed: триггеры включены обратно")
    log.info("seed.triggers.enable", triggers=[f"{t}.{n}" for t, n in triggers])
