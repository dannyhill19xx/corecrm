"""152-ФЗ: удаление записи звонка по сроку — ОДНОЙ операцией в ЧЕТЫРЕ места.

Запись, снятая из хранилища, но оставшаяся в индексе, — это те же персональные
данные, только найденные поиском. Поэтому удаление здесь не «снять файл», а
операция домена, которая обязана дойти до ЧЕТЫРЁХ мест:

============  ====================================================================
1. байты      файла нет по адресу от хэша (порт :meth:`DocumentStore.remove`)
2. транскрипт строк ``app.call_transcript`` и ``app.call_reply`` нет
3. индекс     спаны ``public.content_span`` удалены **и** ``app.index_state.epoch``
              поднят
4. кэш        строки ``app.embed_cache`` по ``text_sha256`` текста удалённых реплик
============  ====================================================================

**ЧЕТВЁРТОЕ МЕСТО — ИМЕННО КЭШ ЭМБЕДДИНГОВ, А НЕ КЭШ ОТВЕТОВ**, и записать это
надо здесь, иначе следующий читатель потратит день на поиск несуществующего.
Семантического кэша ОТВЕТОВ в продукте нет и быть не может: ключа конфигурации
под него не существует, а узел ``worker/tests/test_config.py::
test_answer_cache_is_off`` проверяет ОТСУТСТВИЕ этого ключа — потому что кэш
ответов был бы оракулом «кто-то уже спрашивал такое про этого клиента»
(``CWE-524``, ``TENANT-03``). Кэш эмбеддингов, наоборот, существует, ключуется
хэшем ТЕКСТА и после удаления реплик становится производным от разговора,
пережившим сам разговор.

ПОЧЕМУ ОДНА ФУНКЦИЯ, А НЕ ЧЕТЫРЕ ВЫЗОВА ИЗ ЧЕТЫРЁХ МЕСТ
--------------------------------------------------------

Четыре вызова — это четыре места, где надо помнить про четвёртое, и одно из них
обязательно забудут. Поднятие ``epoch`` по той же причине сделано ЧАСТЬЮ этой
операции, а не «потом переиндексируем»: без него у клиента может жить уже
собранный store, и удалённая запись продолжит находиться поиском — ровно тот
случай, против которого закон и заводился.

ПОРЯДОК ВНУТРИ ОПЕРАЦИИ НЕСУЩИЙ
--------------------------------

Кэш чистится ПЕРВЫМ, до удаления спанов: его строки адресуются хэшем ТЕКСТА
спана, и после ``delete`` со спанов адресовать их станет нечем. Байты снимаются
ПОСЛЕДНИМИ, после всех доменных строк: файловая система транзакций не знает, и
порядок выбран так, чтобы отказ на любом шаге оставлял контур В СОСТОЯНИИ,
КОТОРОЕ СЛЕДУЮЩИЙ ПРОХОД ДОДЕЛАЕТ, а не в состоянии, где адрес байтов потерян.

**Адрес звонка и строки дорожек снимаются В ТОЙ ЖЕ транзакции, до байтов** (план
``12.1-13``). Прежде ``recording_sha256`` не обнулялся — он был адресом, по которому
повторный проход доснимал байты. Нужды в этом нет: байты снимаются ДО commit, и отказ
файловой системы откатывает транзакцию целиком — строки звонка, дорожек и адрес остаются
на месте, и следующий проход берёт тот же звонок заново. Удачное снятие и потерянный commit
дают тот же исход: повтор найдёт звонок, а снятие уже снятого файла — законный ноль. Зато
погашенный адрес держит инвариант «хэш звонка есть среди его дорожек» и у удалённой записи,
а бэкап и перенос раскладки перестают видеть ссылки на байты, которых нет. Звонки, удалённые
прежней редакцией (адрес остался), доснимаются по нему же — ветка повтора.

ХРАНИЛИЩЕ АДРЕСУЕТСЯ СОДЕРЖИМЫМ, ЗНАЧИТ ФАЙЛ МОЖЕТ БЫТЬ ОБЩИМ — ВНУТРИ ТЕНАНТА
-------------------------------------------------------------------------------

``path_for`` считает путь из тенанта и sha256 — два звонка ОДНОГО тенанта с
побайтово одинаковой записью делят ОДИН файл. Снять его по сроку первого значило
бы удалить запись второго, чей срок ещё не вышел. Поэтому перед снятием байтов
считаются ЖИВЫЕ ссылки на тот же хэш (другие звонки — адресом или любой дорожкой — и
документы того же тенанта), и исход называет их число, а не молчит: «байты не удалены» без
причины неотличимо от «удаление не сработало».

**Граница между тенантами закрыта раскладкой, а не этой проверкой** (план
``12.1-07``, ``D-09-20``). Прежде корень хранилища у контура был один, RLS
показывал проверке только свой тенант, и байты, совпавшие у ДВУХ ТЕНАНТОВ, она
увидеть не могла. Теперь каталог тенанта — первая ступень пути: у соседа с тем
же хэшем свой файл, и снятие здесь его не трогает. Тенант байтов берётся из
СТРОКИ звонка (:data:`_CALL_SQL`), а не у вызывающего: адрес, по которому байты
лежат, принадлежит строке, и второго источника тенанта, способного разойтись с
ней, у операции нет.

ЧЕГО ЭТА ОПЕРАЦИЯ НЕ ДЕЛАЕТ
----------------------------

**Строку ленты не трогает.** Лента append-only, и стереть строку нельзя и не
нужно: звонок БЫЛ. Состояние становится :data:`~corecrm.app.telephony.recording.
STATE_AFTER_DELETION`, и это видимое лицо удаления. Молчаливое превращение
«расшифрован» в «текста нет» сделало бы удаление неотличимым от «не записан», то
есть от того, что запись не велась вовсе.

ВТОРОЕ ПЛЕЧО — СТРОКА ``app.call_track``, И УДАЛЕНИЕ ЕГО ДОСТАЁТ (``D-09-14`` закрыт)
----------------------------------------------------------------------------------------

Дорожки записи — строки ``app.call_track`` (ревизия ``0049``, план ``12.1-13``): адрес звонка
несёт первую, скачиваемую дорожку, таблица — все. Удаление снимает файлы ВСЕХ адресов звонка
(адрес строки плюс дорожки, без повторов), строки дорожек и сам адрес. Узлы —
``test_call_tracks.py::test_retention_takes_both_legs_off_the_volume_and_the_rows`` и
``test_recording_retention.py::test_retention_reaches_every_track_of_the_call_and_not_only_its_address``.

**Вызывающий — процесс ``sweep``** (план ``12.1-13``, ``D-09-28``): проход по контурам двери
``app.telephony_sweep_tenants`` — у контура без поднятого приёмника АТС сроки сметаются так
же, как у контура с ним. Прежний дом — процесс ``ari`` — знал только контуры с настроенной АТС.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final, LiteralString
from uuid import UUID

from corecrm.app.documents.storage import DocumentStore
from corecrm.app.ports import UnitOfWork
from corecrm.app.telephony.recording import STATE_AFTER_DELETION
from corecrm.logging import get_logger

__all__ = [
    "RETENTION_INDEX_AUDIENCE",
    "RETENTION_INDEX_SCOPE",
    "ErasedRecording",
    "erase_expired_recordings",
    "erase_recording",
    "expired_recordings",
]

log = get_logger("corecrm.telephony.retention")

#: Скоуп строки состояния индекса, у которой поднимается ``epoch``.
#:
#: Значения ТЕ ЖЕ, что пишет воркер (``corecrm_worker.indexer.CLIENT_SCOPE`` и
#: ``USER_AUDIENCE``) и тот же, которым бампит загрузчик сида. Разойдись они —
#: бамп попадал бы в строки, которых воркер не читает: удаление «инвалидировало»
#: бы индекс, а тот оставался бы свежим. Импортом их не свести (``D-16``: воркер
#: живёт в другом дереве), поэтому согласие держит узел, а не тип.
RETENTION_INDEX_SCOPE: Final = "client"
RETENTION_INDEX_AUDIENCE: Final = "user"

#: Вид источника фрагментов звонка. Литерал, тот же, что у писателя
#: (``transcript._INSERT_SPAN_SQL``) и у гейта ``test_span_source_kind``.
_CALL_SPAN_KIND: Final = "call"

#: Звонки, чья запись вышла за срок хранения СВОЕГО тенанта.
#:
#: ``join`` на конфиг, а не ``left join`` с умолчанием: тенант БЕЗ строки
#: конфига телефонии не теряет ничего, и это явное поведение. Умолчание сроком
#: было бы решением за заказчика, принятым молча, — продукт удалил бы записи
#: тому, кто срока не назначал.
#:
#: **Отсчёт от ``started_at``**, а не от конца разговора: ``started_at`` есть
#: ВСЕГДА, а ``duration_ms`` бывает ``null`` (конец неизвестен). Правило,
#: опирающееся на конец, для такого звонка не сработало бы НИКОГДА — то есть
#: запись жила бы вечно у ровно тех звонков, про которые известно меньше всего.
#:
#: Предиката по тенанту нет — его делает RLS (политики ревизии ``0031``, роль
#: приложения не владелец). Дублировать значило бы завести второе место, где
#: изоляция может разойтись с первым.
_EXPIRED_SQL: Final[LiteralString] = (
    "select v.id from app.call v"
    "  join app.telephony_config c on c.tenant_id = v.tenant_id"
    " where v.recording_sha256 is not null"
    "   and v.transcript_state <> %s"
    "   and v.started_at < coalesce(%s, now()) - make_interval(days => c.retention_days)"
    " order by v.started_at, v.id"
)

#: Строка звонка под удаление, взятая ПОД БЛОКИРОВКУ.
#:
#: ``for update`` не украшение: два прохода сметания (ручной и по расписанию)
#: разошлись бы на одном звонке в гонку, где второй увидел бы состояние до
#: первого и снял бы байты повторно — уже после того, как первый решил их
#: сохранить ради живой ссылки.
#:
#: ``tenant_id`` строки — первая ступень адреса байтов (план ``12.1-07``):
#: файл лежит в каталоге тенанта строки, кто бы ни звал операцию — процесс
#: приёмника под RLS своего тенанта или загрузчик сида владельцем.
_CALL_SQL: Final[LiteralString] = (
    "select v.client_id, v.interaction_id, v.recording_sha256, v.transcript_state,"
    "       v.tenant_id"
    "  from app.call v where v.id = %s for update"
)

#: **Кэш — ПЕРВЫМ, и это порядок, а не вкус.** Строки адресуются хэшем текста
#: спана; после удаления спанов адресовать их станет нечем, и четвёртое место
#: осталось бы непройденным молча.
#:
#: ``sha256(convert_to(s.text, 'UTF8'))`` — ТА ЖЕ формула, которой ключ считает
#: писатель (``corecrm_worker.embed_cache.text_digest``: ``hashlib.sha256(text.
#: encode("utf-8")).digest()``). Согласие двух домов держит узел, а не тип.
#:
#: **Строка кэша, которую делит живой спан, удаляется ТОЖЕ, и цена названа:**
#: один промах кэша на следующей сборке store, то есть один вызов эмбеддера.
#: Цена обратной ошибки — персональные данные, пережившие своё удаление. Размен
#: явный и в одну сторону.
_CACHE_SQL: Final[LiteralString] = (
    "delete from app.embed_cache c"
    " using public.content_span s"
    " where s.source_kind = %s and s.source_id = %s"
    "   and c.text_sha256 = sha256(convert_to(s.text, 'UTF8'))"
)

#: Фрагменты звонка — ВСЕ, а не только текущей версии.
#:
#: Перепрогон кладёт версии рядом (``09-08``), и спаны прежних версий остаются в
#: таблице по построению. Срок хранения относится к ЗАПИСИ, а не к её последней
#: расшифровке: оставить спаны прежней версии значило бы оставить тот же
#: разговор в индексе под другим диапазоном ``ord``.
_SPANS_SQL: Final[LiteralString] = (
    "delete from public.content_span where source_kind = %s and source_id = %s"
)

#: Реплики — ЯВНО, а не каскадом внешнего ключа.
#:
#: Каскад сработал бы (``call_reply_transcript_same_tenant_fk`` объявлен
#: ``on delete cascade``), но исполняется он привилегиями владельца таблицы и
#: числа удалённых строк вызывающему не отдаёт. Отчёт сметания обязан называть
#: ЧЕТЫРЕ числа: «удалено» без чисел отвечает «сработало» там, где
#: расследованию нужно «что именно осталось».
_REPLIES_SQL: Final[LiteralString] = (
    "delete from app.call_reply r using app.call_transcript t"
    " where t.id = r.transcript_id and t.call_uuid = %s"
)

_VERSIONS_SQL: Final[LiteralString] = "delete from app.call_transcript where call_uuid = %s"

#: Поднятие ``epoch`` — вторая половина третьего места.
#:
#: Форма — ``seed.loader._BUMP_INDEX_EPOCHS`` дословно: прямая правка того же
#: столбца, в который смотрит индексатор. Подделать событие ``app.outbox``
#: (первую половину механизма) здесь нельзя: подделанное событие неотличимо от
#: настоящего в журнале, который существует ради достоверности.
#:
#: Ноль затронутых строк — законный исход: у клиента, чей store ещё ни разу не
#: собирался, строки состояния нет, и устаревать нечему.
_EPOCH_SQL: Final[LiteralString] = (
    "update app.index_state set epoch = epoch + 1"
    " where scope_kind = %s and scope_id = %s and audience = %s"
)

#: Дорожки звонка — адреса ВСЕХ плеч (ревизия ``0049``, план ``12.1-13``). Первая совпадает
#: с адресом строки звонка; объединение без повторов собирает :func:`_addresses_of`.
_TRACKS_SQL: Final[LiteralString] = (
    "select content_hash from app.call_track where call_uuid = %s order by side"
)

#: Строки дорожек — ЯВНО, а не каскадом, по доводу :data:`_REPLIES_SQL`: отчёт называет
#: число снятых строк, а каскад его не отдаёт.
_DROP_TRACKS_SQL: Final[LiteralString] = "delete from app.call_track where call_uuid = %s"

#: Состояние строки звонка после удаления. Адрес скачиваемой дорожки ГАСИТСЯ той же правкой —
#: довод в заголовке модуля (план ``12.1-13``): байты снимаются до commit, и адрес после
#: commit больше ни для чего не нужен, а погашенный держит инвариант «хэш звонка есть среди
#: его дорожек» и у удалённой записи.
_MARK_SQL: Final[LiteralString] = (
    "update app.call set transcript_state = %s, recording_deleted_at = coalesce(%s, now()),"
    "       recording_path = null, recording_sha256 = null"
    " where id = %s"
)

#: Сколько ЖИВЫХ ссылок на те же байты осталось у тенанта.
#:
#: Три источника, и все настоящие: другой звонок — адресом скачиваемой дорожки
#: ИЛИ любой своей дорожкой (одинаковая запись — редкость, но не невозможность), и
#: документ с тем же содержимым (``app.document.content_hash``). Звонок считается один раз,
#: сколько бы его дорожек ни совпало. Ссылка любого вида делает файл чужим тоже.
#:
#: **Тенант назван ЯВНО** (план ``12.1-13``), хотя под RLS он лишний: ссылка ведёт на ФАЙЛ
#: ``<тенант>/ab/cd/<хэш>`` (``path_for``), и строка другого тенанта на него не указывает
#: вовсе — у соседа свой файл. Под ролью-владельцем (сид) RLS не сужает выборку, и без
#: предиката чужой звонок того же хэша сохранил бы файл этого тенанта по чужому сроку.
_REFERENCES_SQL: Final[LiteralString] = (
    "select (select count(*) from app.call v"
    "          where v.tenant_id = %(tenant)s and v.id <> %(call)s"
    "            and v.recording_deleted_at is null"
    "            and (v.recording_sha256 = %(hash)s"
    "                 or exists (select 1 from app.call_track t"
    "                             where t.tenant_id = v.tenant_id and t.call_uuid = v.id"
    "                               and t.content_hash = %(hash)s)))"
    "     + (select count(*) from app.document d"
    "          where d.tenant_id = %(tenant)s and d.content_hash = %(hash)s)"
)


@dataclass(frozen=True, slots=True)
class ErasedRecording:
    """Отчёт об удалении ОДНОЙ записи — по числу на каждое место.

    Одно число («удалено») отвечает «сработало» там, где расследованию нужно
    «что именно осталось». Поэтому чисел здесь восемь, и каждое принадлежит
    своему месту: три первых закрывают транскрипт и индекс, ``epochs_bumped`` —
    вторую половину индекса, ``cache_rows_removed`` — кэш, ``files_removed`` и
    ``bytes_removed`` — хранилище, ``tracks_removed`` — строки дорожек (план ``12.1-13``).
    """

    call_uuid: UUID

    #: Адрес скачиваемой дорожки ДО удаления — тот, что нёс звонок. После удаления строка
    #: его не несёт (заголовок модуля); отчёт называет, что было снято.
    content_hash: str | None

    #: Байты ВСЕХ адресов звонка сняты этим проходом. ``False`` означает одно из трёх:
    #: хоть одного файла уже не было, его держит живая ссылка (см. :attr:`bytes_kept_for`),
    #: адресов не было вовсе.
    bytes_removed: bool

    #: Сколько ЖИВЫХ ссылок на те же байты осталось у тенанта — по всем адресам звонка.
    #: ``> 0`` — файл сохранён НАМЕРЕННО, и это причина, а не отказ.
    bytes_kept_for: int

    #: Сколько файлов снято этим проходом — по одному на адрес звонка (дорожки без повторов).
    #: Звонок двух плеч, у которого снят один файл, — это второе плечо, пережившее срок.
    files_removed: int

    #: Сколько строк ``app.call_track`` снято.
    tracks_removed: int

    versions_removed: int
    replies_removed: int
    spans_removed: int
    cache_rows_removed: int
    epochs_bumped: int

    #: Запись уже была удалена ранее. Повтор законен и ничего не меняет — кроме
    #: попытки доснять байты, которая и есть механизм доводки после отказа.
    already_deleted: bool


async def expired_recordings(uow: UnitOfWork, *, now: datetime | None = None) -> tuple[UUID, ...]:
    """Звонки тенанта, чья запись вышла за срок хранения. АДРЕСА, а не число.

    ``now`` пуст — берётся ``now()`` базы. Параметр существует ради узлов и ради
    одного продуктового свойства: у длинного прохода все звонки обязаны мериться
    ОДНИМ моментом, иначе граница срока едет вместе с часами.

    Тенант без строки ``app.telephony_config`` не отдаёт ни одного звонка, и это
    ЯВНОЕ поведение: срока он не назначал.
    """
    cursor = await uow.execute(_EXPIRED_SQL, (STATE_AFTER_DELETION, now))
    return tuple(UUID(str(row[0])) for row in await cursor.fetchall())


async def erase_recording(
    uow: UnitOfWork,
    store: DocumentStore,
    *,
    call_uuid: UUID,
    now: datetime | None = None,
) -> ErasedRecording | None:
    """Удалить запись звонка из ЧЕТЫРЁХ мест — со ВСЕМИ дорожками. ``None`` — звонка нет.

    Commit делает вызывающий: разбиение на две транзакции запрещено — между ними
    лежит ровно то половинное состояние (текст удалён, индекс жив), ради
    отсутствия которого всё это написано.

    **Байты снимаются последними, но ДО commit.** Файловая система транзакций не знает:
    отказ снятия — исключение, которое откатывает транзакцию вызывающего целиком, и
    звонок со своими дорожками и адресом остаётся для следующего прохода. Снятие удалось, а
    commit потерян — повтор найдёт тот же звонок, и снятие уже снятого файла вернёт ноль.

    **Адреса — все адреса звонка** (план ``12.1-13``): адрес скачиваемой дорожки из строки
    звонка и дорожки ``app.call_track``, без повторов. Строки дорожек снимаются, адрес звонка
    гасится той же правкой, что ставит ``recording_deleted``.
    """
    cursor = await uow.execute(_CALL_SQL, (str(call_uuid),))
    row = await cursor.fetchone()
    if row is None:
        return None
    client_id, interaction_id, recording_sha256, transcript_state, row_tenant = row
    content_hash = None if recording_sha256 is None else str(recording_sha256)
    tenant_id = UUID(str(row_tenant))
    addresses = await _addresses_of(uow, call_uuid=call_uuid, content_hash=content_hash)

    if str(transcript_state) == STATE_AFTER_DELETION:
        # Повтор. Доменные строки уже пусты, и ВТОРОГО ``update`` не делается —
        # он написал бы вторую строку в бессрочный журнал аудита на каждый
        # проход сметания. Байты при этом доснимаются по адресу, если он у строки
        # остался: так удаляла прежняя редакция (до плана 12.1-13), и это механизм
        # доводки её записей.
        kept, removed = await _drop_all(
            uow, tenant_id=tenant_id, call_uuid=call_uuid, addresses=addresses, store=store
        )
        return ErasedRecording(
            call_uuid=call_uuid,
            content_hash=content_hash,
            bytes_removed=bool(addresses) and removed == len(addresses),
            bytes_kept_for=kept,
            files_removed=removed,
            tracks_removed=0,
            versions_removed=0,
            replies_removed=0,
            spans_removed=0,
            cache_rows_removed=0,
            epochs_bumped=0,
            already_deleted=True,
        )

    cache_rows = spans = 0
    if interaction_id is not None:
        # Порядок: кэш ПЕРЕД спанами — после их удаления адресовать строки кэша
        # станет нечем.
        cursor = await uow.execute(_CACHE_SQL, (_CALL_SPAN_KIND, str(interaction_id)))
        cache_rows = int(cursor.rowcount)
        cursor = await uow.execute(_SPANS_SQL, (_CALL_SPAN_KIND, str(interaction_id)))
        spans = int(cursor.rowcount)

    cursor = await uow.execute(_REPLIES_SQL, (str(call_uuid),))
    replies = int(cursor.rowcount)
    cursor = await uow.execute(_VERSIONS_SQL, (str(call_uuid),))
    versions = int(cursor.rowcount)

    epochs = 0
    if client_id is not None:
        cursor = await uow.execute(
            _EPOCH_SQL, (RETENTION_INDEX_SCOPE, str(client_id), RETENTION_INDEX_AUDIENCE)
        )
        epochs = int(cursor.rowcount)

    cursor = await uow.execute(_DROP_TRACKS_SQL, (str(call_uuid),))
    tracks = int(cursor.rowcount)
    await uow.execute(_MARK_SQL, (STATE_AFTER_DELETION, now, str(call_uuid)))

    kept, removed = await _drop_all(
        uow, tenant_id=tenant_id, call_uuid=call_uuid, addresses=addresses, store=store
    )

    log.info(
        "telephony.retention.erased",
        call_uuid=str(call_uuid),
        files_removed=removed,
        addresses=len(addresses),
        bytes_kept_for=kept,
        tracks_removed=tracks,
        versions_removed=versions,
        replies_removed=replies,
        spans_removed=spans,
        cache_rows_removed=cache_rows,
        epochs_bumped=epochs,
    )
    return ErasedRecording(
        call_uuid=call_uuid,
        content_hash=content_hash,
        bytes_removed=bool(addresses) and removed == len(addresses),
        bytes_kept_for=kept,
        files_removed=removed,
        tracks_removed=tracks,
        versions_removed=versions,
        replies_removed=replies,
        spans_removed=spans,
        cache_rows_removed=cache_rows,
        epochs_bumped=epochs,
        already_deleted=False,
    )


async def erase_expired_recordings(
    uow: UnitOfWork,
    store: DocumentStore,
    *,
    now: datetime | None = None,
) -> tuple[ErasedRecording, ...]:
    """Смести все просроченные записи тенанта ОДНИМ проходом.

    Список берётся один раз и до первого удаления: звонки обязаны мериться одним
    моментом, а строка, ушедшая в ``recording_deleted`` по ходу прохода, не имеет
    права попасть в него вторично.

    Вызывающий — проход процесса ``sweep`` по контурам двери ``app.telephony_sweep_tenants``
    (план ``12.1-13``, ``D-09-28``), транзакцией контура на каждый контур.
    """
    erased: list[ErasedRecording] = []
    for call_uuid in await expired_recordings(uow, now=now):
        outcome = await erase_recording(uow, store, call_uuid=call_uuid, now=now)
        if outcome is not None:
            erased.append(outcome)
    return tuple(erased)


async def _addresses_of(
    uow: UnitOfWork, *, call_uuid: UUID, content_hash: str | None
) -> tuple[str, ...]:
    """Все адреса байтов звонка: адрес строки (скачиваемая дорожка) и дорожки, без повторов.

    Адрес строки — первым: он есть и у звонков, присоединённых до ревизии ``0049``, у которых
    дорожек нет. Порядок дорожек — по стороне, как их отдаёт :data:`_TRACKS_SQL`.
    """
    cursor = await uow.execute(_TRACKS_SQL, (str(call_uuid),))
    found = [] if content_hash is None else [content_hash]
    for (digest,) in await cursor.fetchall():
        if str(digest) not in found:
            found.append(str(digest))
    return tuple(found)


async def _drop_all(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    call_uuid: UUID,
    addresses: tuple[str, ...],
    store: DocumentStore,
) -> tuple[int, int]:
    """Снять байты каждого адреса звонка. Вернуть (живые ссылки всего, снято файлов)."""
    kept_total = removed_total = 0
    for digest in addresses:
        kept, removed = await _drop_bytes(
            uow, tenant_id=tenant_id, call_uuid=call_uuid, content_hash=digest, store=store
        )
        kept_total += kept
        removed_total += int(removed)
    return kept_total, removed_total


async def _drop_bytes(
    uow: UnitOfWork,
    *,
    tenant_id: UUID,
    call_uuid: UUID,
    content_hash: str | None,
    store: DocumentStore,
) -> tuple[int, bool]:
    """Снять байты, если на них не ссылается ничто ЖИВОЕ. Вернуть (ссылки, снято).

    Хранилище адресуется тенантом и содержимым, значит файл может быть общим у
    двух записей ОДНОГО тенанта — разбор в заголовке модуля. Число ссылок
    возвращается вызывающему, а не прячется в ``False``: «байты не удалены» без
    причины неотличимо от «удаление не сработало». Удаление — только по паре
    ``(тенант строки, хэш)`` (``T-12.1-13-01``).
    """
    if content_hash is None:
        return 0, False
    cursor = await uow.execute(
        _REFERENCES_SQL,
        {"tenant": str(tenant_id), "call": str(call_uuid), "hash": content_hash},
    )
    row = await cursor.fetchone()
    kept = 0 if row is None else int(row[0])
    if kept > 0:
        return kept, False
    return 0, store.remove(tenant_id, content_hash)
