"""Манифест хранилищ контура: что снимает бэкап, что объявлено отсутствующим (``OPS-03``).

План ``11-19``. Модуль — ДАННЫЕ и чистые функции над ними: список предметов снятия
читают и узел (``tests/integration/test_backup_restore.py``), и подкоманды
``corecrm backup`` / ``corecrm restore``, и оба обязаны видеть одно и то же. Кода
снятия здесь нет: соединение с базой и файловая система живут в точке входа
(``cli.py``), а слою ``app`` они недоступны по контракту слоёв.

**Хранилищ в контуре ТРИ, а не четыре, и это замер, а не мнение** (решение 6
владельца, ``11-PATTERNS § 2.7``). Критерий 5 называет четыре:

======================  ==============================================================
«Хранилище» критерия    Что на самом деле
======================  ==============================================================
БД                      Есть: кластер сервиса ``db``, том ``pgdata``. Векторы лежат в
                        ней же (``app.embed_cache``, ревизия ``0010``) — снимаются
                        вместе с базой.
файлы                   Есть: том ``documents``, корень ``/var/lib/corecrm/documents``,
                        один у ``api``, ``worker``, ``ari`` и ``importparse``.
записи звонков          Есть с плана ``12.1-14``: процесс ``ari`` забирает их с АТС и
                        кладёт в тот же том байтов (адрес — ``path_for(тенант, хэш)``),
                        обе дорожки разговора. Снимаются предметом ``documents`` без
                        правки манифеста; число записей снимок называет ОТДЕЛЬНОЙ
                        строкой, вне сверки «чужой том» (сидовый звонок несёт адрес без
                        байтов, план ``12.1-07``).
индекс                  НЕ хранилище: LRU в памяти воркера, пересобираемый из базы.
                        Бэкап индекса ЕСТЬ бэкап базы.
======================  ==============================================================

Снять три и заявить четыре — заявление без предмета. Поэтому то, чего в снимке нет,
объявлено списком :data:`DECLARED_ABSENT` с причиной у каждой записи, и список
НЕПУСТ по построению.

**Почему не ``pg_dump``.** Его нет в образе бэкенда, а поставить его туда нечем без
новой цепочки доверия: клиент Debian ``trixie`` — 17-й, и ``pg_dump`` отказывается
снимать сервер новее себя (кластер — ``postgres:18.4``); репозиторий PGDG — второй
источник пакетов в поставке (``T-01-SC``); бинарь из ``postgres:18.4-alpine``
собран под musl и в ``python:3.13-slim`` не запускается. Поэтому снимок — ДАННЫЕ
каждой таблицы ``COPY … TO STDOUT`` в одной транзакции ``REPEATABLE READ``, а схема
— миграции образа той же ревизии. Отсюда и главное правило восстановления: ревизия
снимка обязана совпасть с головой образа, иначе данные лягут в чужую схему. Это не
ограничение, которое терпят, а проверка, которую ``pg_dump`` не дал бы: снимок
одной ревизии нельзя молча залить в базу другой.

**Асимметрия с уборкой, о которую споткнулся бы первый же план** (``11-PATTERNS §
4.3``). ``loader.WIPE_ORDER`` устроен «что удалить, чтобы тенант ушёл», а бэкапу
нужно «что снять, чтобы тенант вернулся». Это РАЗНЫЕ множества ровно на журналы:
``app.action_log`` и ``audit.change_log`` в уборку не входят намеренно («журнал
переживает запись, которую описывает», ``D-15``), а в бэкап входят обязательно.
``WIPE_ORDER`` здесь не импортируется вовсе: он манифест шага «стереть» в круге,
но не манифест снятия.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, LiteralString

__all__ = [
    "ALL_TABLES_QUERY",
    "COLUMNS_QUERY",
    "DATABASE",
    "DATABASE_DIR",
    "DECLARED_ABSENT",
    "DOCUMENTS",
    "DOCUMENTS_DIR",
    "INVENTORY_FORMAT",
    "INVENTORY_FORMAT_BEFORE_QUEUES",
    "INVENTORY_NAME",
    "JOURNALS",
    "MANIFEST",
    "REVISION_TABLE",
    "SCHEMAS_QUERY",
    "SEQUENCES_QUERY",
    "SNAPSHOT_MOUNT",
    "TENANT_REFERENCES_QUERY",
    "BackupSubject",
    "CatalogGap",
    "ContourQueues",
    "DeclaredAbsent",
    "Inventory",
    "InventoryError",
    "SequenceValue",
    "StoredFile",
    "TableCopy",
    "carried_tables",
    "catalog_gap",
    "document_file",
    "revision_refusal",
    "table_file",
    "tenant_return_set",
]

SubjectKind = Literal["postgres", "volume"]


@dataclass(frozen=True, slots=True)
class BackupSubject:
    """Предмет снятия: имя, вид, адрес, том поставки и письменный довод."""

    name: str
    kind: SubjectKind
    address: str
    volume: str | None
    reason: str
    #: Схемы базы, которые снимаются целиком. Только у предмета вида ``postgres``.
    schemas: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DeclaredAbsent:
    """Чего в снимке НЕТ: что это в контуре на самом деле и почему не снимается."""

    name: str
    what: str
    volume: str | None
    reason: str


#: База контура. Снимаются ВСЕ таблицы трёх схем продукта, а не список таблиц, и
#: это решение: закрытый список таблиц молча потерял бы глобальную таблицу, которую
#: заведёт следующая ревизия, — у неё нет ссылки на тенант, и сверка с каталогом её
#: бы не потребовала. Схема целиком такую таблицу берёт сама.
DATABASE: Final = BackupSubject(
    name="database",
    kind="postgres",
    address="база corecrm кластера сервиса db: данные всех таблиц схем app, audit, public",
    volume="pgdata",
    reason=(
        "домен, журналы действий и аудита, реестр контуров, учётки и векторы "
        "app.embed_cache — всё, кроме байтов, живёт здесь. Снимаются ДАННЫЕ одной "
        "транзакцией REPEATABLE READ; схему восстанавливают миграции образа той же "
        "ревизии, и ревизия едет описью, а не строкой alembic_version"
    ),
    schemas=("app", "audit", "public"),
)

#: Байты документов. Том берётся ЦЕЛИКОМ, вместе с ``_staging``: предпросмотр
#: импорта держит файл в стейджинге api (план ``10-16``), и строка
#: ``app.import_batch`` без своего файла после восстановления была бы ссылкой в
#: пустоту.
DOCUMENTS: Final = BackupSubject(
    name="documents",
    kind="volume",
    address="/var/lib/corecrm/documents",
    volume="documents",
    reason=(
        "байты документов по адресу из sha256 (D-08): в Postgres только метаданные, "
        "и снимок базы без этого тома восстанавливает карточки без документов. "
        "Обещание поставки (compose.yaml, том documents: «резервируется тем же "
        "способом, что и всё остальное») исполняется этим предметом"
    ),
)

#: Закрытый список предметов снятия. Порядок — порядок снятия: база ПЕРВОЙ, байты
#: вторыми. Байты пишутся ДО строки, которая на них ссылается (стейджинг, затем
#: ``document.attach``), поэтому каждая строка снимка базы находит свои байты в
#: томе, снятом позже. Обратный порядок дал бы строку без байтов.
MANIFEST: Final[tuple[BackupSubject, ...]] = (DATABASE, DOCUMENTS)

#: Журналы: в бэкап входят ОБЯЗАТЕЛЬНО, в уборку контура не входят НАМЕРЕННО. Ссылки
#: на ``app.tenant`` у них нет (журнал переживает запись, ``D-15``), поэтому запрос
#: :data:`TENANT_REFERENCES_QUERY` их не находит по построению — и сверка требует
#: их отдельно.
JOURNALS: Final[tuple[str, ...]] = ("app.action_log", "audit.change_log")

#: Таблица ревизии схемы. Не заливается и не сбрасывается: ревизия едет описью и
#: СВЕРЯЕТСЯ с головой образа до первой строки. Залитая, она перестала бы отличать
#: «снимок этой схемы» от «снимок чужой».
REVISION_TABLE: Final = "public.alembic_version"

#: Чего в снимке нет. Список НЕПУСТ, и это несущее свойство: бэкап, объявляющий
#: «все хранилища» и снимающий три, врёт формой (``T-11-19-06``).
DECLARED_ABSENT: Final[tuple[DeclaredAbsent, ...]] = (
    DeclaredAbsent(
        name="index",
        what="LRU клиентских store'ов в памяти процесса воркера",
        volume=None,
        reason=(
            "пересобирается из базы, и это цитата, а не допущение: «LRU живёт в "
            "памяти процесса, но вектора — в Postgres (ENGINE-04), поэтому пересборка "
            "после рестарта это BM25-индекс и чтение векторов, а не переэмбеддинг» "
            "(worker/src/corecrm_worker/stores.py). Векторы app.embed_cache и корпус "
            "public.content_span едут снимком базы, значит бэкап индекса ЕСТЬ бэкап базы"
        ),
    ),
    DeclaredAbsent(
        name="queue",
        what="поток JetStream брокера nats (том natsdata)",
        volume="natsdata",
        reason=(
            "РЕШЕНИЕ: не входит. Сообщение о записи, которой после восстановления нет, "
            "недоставляемо по построению, а снимок двух хранилищ не атомарен: поток из "
            "другого момента, чем база, перевыдал бы at-least-once то, чей эффект уже "
            "в базе, — двойной эффект у потребителя. Цена НЕвключения: строки "
            "app.outbox без published_at relay опубликует заново (outbox В снимке "
            "есть), но сообщение, уже опубликованное и ещё не обработанное "
            "потребителем к моменту снятия, после восстановления не доставляется — "
            "его строка помечена published_at. Поэтому опись называет числом, сколько "
            "работы ждало в очередях каждого контура на момент снятия (критерий 11, "
            "D-11-44): потеря принята и названа, а не угадывается. Цена включения была "
            "бы хуже: очередь из прошлой жизни у заказчика"
        ),
    ),
    DeclaredAbsent(
        name="mailbox",
        what="ящик-источник канала email (Dovecot, том vmail)",
        volume="vmail",
        reason=(
            "сторона канала, а не хранилище контура: принятые ingest письма уже лежат "
            "в базе (app.mail_message, public.interaction) и едут её снимком; у "
            "заказчика ящик — его почтовый сервер со своим бэкапом. Цена: письмо, не "
            "принятое к моменту снятия, из снимка не вернётся. Курсор app.mail_cursor "
            "в снимке есть, и на пустом ящике с другим UIDVALIDITY ingest сбрасывает "
            "его и читает ящик заново (cli._ingest_folder, «uidvalidity-changed»)"
        ),
    ),
)

#: Путь каталога снимка ВНУТРИ контейнера обёртки (``bin/corecrm backup|restore``).
#: Ни один сервис ``compose.yaml`` его не монтирует, и это держит узел чтением
#: поставки: «вне досягаемости агента» исполняется механически, а не обещанием.
SNAPSHOT_MOUNT: Final = "/var/backups/corecrm"

#: Опись лежит В КАТАЛОГЕ снимка, а не в базе: восстановление на пустой машине не
#: может требовать той самой базы, которую восстанавливают. Пишется ПОСЛЕДНЕЙ —
#: снимок без описи есть прерванный снимок, и восстановление его отвергает.
INVENTORY_NAME: Final = "inventory.json"

#: Версия формы описи, которую пишет снимок на голове образа. Вторая форма (план ``12.1-18``,
#: критерий 11 § Phase 12.1) несёт числа очередей каждого живого контура на момент снимка —
#: ``queues`` ``{тенант: {адрес очереди: ожидающих}}`` — и их машинные имена ``contours``
#: ``{тенант: имя}``. Чужая форма отвергается до первого чтения данных.
INVENTORY_FORMAT: Final = "corecrm-backup/2"

#: Форма описи до плана ``12.1-18`` — без чисел очередей. Её пишет выпуск 0.6.0 и раньше, и её
#: же пишет этот образ, когда база стоит НЕ на его голове: определения очередей образа написаны
#: для схемы его головы, считать ими чужую схему нельзя, а восстановит такой снимок только образ
#: той ревизии, то есть прежний, — он читает эту форму. Восстановление читает обе.
INVENTORY_FORMAT_BEFORE_QUEUES: Final = "corecrm-backup/1"

DATABASE_DIR: Final = "database"
DOCUMENTS_DIR: Final = "documents"

# ------------------------------------------------------------ запросы каталога --

#: Все пользовательские таблицы базы, полными именами. Без фильтра по схемам НАМЕРЕННО:
#: таблица в схеме, которой манифест не знает, обязана покраснеть сверкой, а не
#: выпасть из снимка молча.
ALL_TABLES_QUERY: Final[LiteralString] = """
select n.nspname || '.' || c.relname
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
 where c.relkind in ('r', 'p')
   and n.nspname <> 'information_schema'
   and n.nspname !~ '^pg_'
 order by 1
"""

#: Схемы базы — чтобы назвать имя манифеста, которого в каталоге нет.
SCHEMAS_QUERY: Final[LiteralString] = """
select nspname from pg_namespace order by 1
"""

#: Таблицы с внешним ключом на ``app.tenant`` — то, чем тенант ВЛАДЕЕТ по каталогу.
#: Тот же вопрос, что у уборки сида (``seed/loader.py::_TENANT_REFERENCES_QUERY``),
#: но имена здесь полные сразу; согласие ответов держит узел манифеста. Своя копия,
#: а не импорт: слою ``app`` модуль сида недоступен (он тянет ``psycopg``).
TENANT_REFERENCES_QUERY: Final[LiteralString] = """
select distinct n.nspname || '.' || c.relname
  from pg_constraint k
  join pg_class c on c.oid = k.conrelid
  join pg_namespace n on n.oid = c.relnamespace
 where k.contype = 'f' and k.confrelid = 'app.tenant'::regclass
 order by 1
"""

#: Колонки, которые снимаются: живые и НЕ вычисляемые. Вычисляемые (``fts``
#: переписки и заметок) пересчитывает сама база на заливке; поданное значение она
#: отвергла бы. Колонки идентичности (``generated always as identity``) снимаются:
#: ``COPY FROM`` пишет поданное значение, а последовательность ставит ``setval``.
COLUMNS_QUERY: Final[LiteralString] = """
select a.attname
  from pg_attribute a
 where a.attrelid = %s::regclass
   and a.attnum > 0 and not a.attisdropped and a.attgenerated = ''
 order by a.attnum
"""

#: Последовательности схем продукта. Их значение — не данные таблиц, и без него
#: первая же вставка после восстановления упала бы на ключе, который уже занят.
SEQUENCES_QUERY: Final[LiteralString] = """
select n.nspname || '.' || c.relname
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
 where c.relkind = 'S' and n.nspname = any(%s)
 order by 1
"""

# ------------------------------------------------------------- чистые правила --


def carried_tables(catalog_tables: Iterable[str], schemas: Sequence[str]) -> tuple[str, ...]:
    """Что берёт снимок: все таблицы схем манифеста, кроме таблицы ревизии."""
    return tuple(
        sorted(
            name
            for name in catalog_tables
            if name.split(".", 1)[0] in schemas and name != REVISION_TABLE
        )
    )


def tenant_return_set(tenant_references: Iterable[str]) -> tuple[str, ...]:
    """«Что снять, чтобы тенант вернулся»: ссылки на ``app.tenant`` ПЛЮС журналы."""
    return tuple(sorted({*tenant_references, *JOURNALS}))


@dataclass(frozen=True, slots=True)
class CatalogGap:
    """Разность манифеста и каталога в обе стороны — у каждой своя починка."""

    #: Тенант владеет (ссылка на ``app.tenant`` либо журнал), а снимок не берёт.
    missing: tuple[str, ...]
    #: Таблица базы без ссылки на тенант вне схем манифеста: глобальная строка,
    #: которую снимок потерял бы. Чинится той же правкой схем, сообщение — своё.
    outside: tuple[str, ...]
    #: Манифест называет, а в каталоге нет: чинится правкой имени в манифесте.
    unknown: tuple[str, ...]

    def __bool__(self) -> bool:
        return bool(self.missing or self.outside or self.unknown)

    def message(self) -> str:
        parts: list[str] = []
        if self.missing:
            parts.append(
                "в манифесте нет таблицы, которой владеет тенант (снимок её не взял бы): "
                + ", ".join(self.missing)
            )
        if self.outside:
            parts.append("таблица базы вне схем манифеста: " + ", ".join(self.outside))
        if self.unknown:
            parts.append(
                "в манифесте есть имя, которого в каталоге нет: " + ", ".join(self.unknown)
            )
        return "; ".join(parts)


def catalog_gap(
    *,
    schemas: Sequence[str],
    catalog_tables: Iterable[str],
    catalog_schemas: Iterable[str],
    tenant_references: Iterable[str],
) -> CatalogGap:
    """Сверить состав снимка с каталогом РАЗНОСТЯМИ, а не равенством.

    Ожидается: всё, чем тенант владеет по каталогу (ссылки на ``app.tenant``), и
    журналы лежат в схемах манифеста; остальные таблицы базы (кроме таблицы ревизии)
    — тоже. Обратно: каждая схема манифеста, каждый журнал и таблица ревизии
    существуют в каталоге. Журнал, которого в каталоге нет, назван только как
    неизвестное имя: «не взят» о несуществующей таблице было бы второй ложью.
    """
    tables = set(catalog_tables)
    carried = set(carried_tables(tables, schemas))
    owned = set(tenant_return_set(tenant_references)) & tables
    others = tables - owned - {REVISION_TABLE}
    known = set(catalog_schemas)
    unknown = sorted(
        {schema for schema in schemas if schema not in known}
        | {name for name in (*JOURNALS, REVISION_TABLE) if name not in tables}
    )
    return CatalogGap(
        missing=tuple(sorted(owned - carried)),
        outside=tuple(sorted(others - carried)),
        unknown=tuple(unknown),
    )


def revision_refusal(snapshot_revision: str, head: str) -> str | None:
    """Человеческая строка отказа, если ревизия снимка не голова образа. ``None`` — можно."""
    if snapshot_revision == head:
        return None
    return (
        f"снимок снят на ревизии схемы {snapshot_revision}, а этот образ рассчитан на"
        f" {head}: данные легли бы в чужую схему. Восстанавливайте образом выпуска с"
        f" головой {snapshot_revision} (docs/RUNBOOK.md, «Снятие бэкапа и восстановление»)"
    )


def table_file(name: str) -> str:
    """Файл данных таблицы внутри снимка. Выводится из имени, а не читается из описи."""
    return f"{DATABASE_DIR}/{name}.copy.gz"


def document_file(relative: str) -> str:
    """Файл байтов внутри снимка: тот же относительный путь, что в томе."""
    return f"{DOCUMENTS_DIR}/{relative}"


# ------------------------------------------------------------------- опись --


class InventoryError(ValueError):
    """Опись не той формы. Восстановление по ней — угадывание, и оно отвергается."""


@dataclass(frozen=True, slots=True)
class TableCopy:
    name: str
    columns: tuple[str, ...]
    rows: int


@dataclass(frozen=True, slots=True)
class SequenceValue:
    name: str
    last_value: int
    is_called: bool


@dataclass(frozen=True, slots=True)
class StoredFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ContourQueues:
    """Очереди одного живого контура на момент снимка (критерий 11, ``D-11-44``).

    ``pending`` — пары ``(адрес очереди, ожидающих)`` в порядке реестра: адрес — тот, по
    которому раздел «Очереди» вкладки «Здоровье» читает работу (``app/queries/health.py``).
    Ненулевое число — работа, ждавшая на момент снятия; та её часть, чьё сообщение релей уже
    опубликовал, после восстановления сама не доставится (``D-11-28``).
    """

    tenant_id: str
    slug: str
    pending: tuple[tuple[str, int], ...]

    @property
    def waiting(self) -> int:
        """Сумма по очередям контура: одно событие ждёт и индексацию, и агента — два."""
        return sum(count for _address, count in self.pending)


@dataclass(frozen=True, slots=True)
class Inventory:
    """Опись снимка: что снято, что объявлено отсутствующим, ревизия, момент и очереди.

    ``documents is None`` — том байтов НЕ снят (манифест его не называл). Это
    отличимо от «снят пустым» (пустой кортеж), и восстановление говорит вслух, какой
    из двух случаев перед ним.

    ``queues is None`` — числа очередей НЕ записаны: опись прежней формы
    (:data:`INVENTORY_FORMAT_BEFORE_QUEUES`). Это отличимо от «ни один контур не ждал»
    (у каждого контура нули) и от «контуров нет» (пустой кортеж). Форма описи выводится
    из этого поля, а не хранится рядом: опись без чисел и есть прежняя форма.
    """

    taken_at: str
    schema_revision: str
    app_version: str
    schemas: tuple[str, ...]
    tables: tuple[TableCopy, ...]
    sequences: tuple[SequenceValue, ...]
    documents: tuple[StoredFile, ...] | None
    declared_absent: tuple[tuple[str, str], ...]
    queues: tuple[ContourQueues, ...] | None

    def to_json(self) -> str:
        form = INVENTORY_FORMAT_BEFORE_QUEUES if self.queues is None else INVENTORY_FORMAT
        body: dict[str, object] = {
            "format": form,
            "taken_at": self.taken_at,
            "schema_revision": self.schema_revision,
            "app_version": self.app_version,
            "subjects": [
                subject.name
                for subject in MANIFEST
                if subject.kind == "postgres" or self.documents is not None
            ],
            "declared_absent": [{"name": n, "reason": r} for n, r in self.declared_absent],
            "database": {
                "schemas": list(self.schemas),
                "tables": [
                    {"name": t.name, "columns": list(t.columns), "rows": t.rows}
                    for t in self.tables
                ],
                "sequences": [
                    {"name": s.name, "last_value": s.last_value, "is_called": s.is_called}
                    for s in self.sequences
                ],
            },
        }
        if self.documents is not None:
            body["documents"] = {
                "files": [
                    {"path": f.path, "bytes": f.size, "sha256": f.sha256} for f in self.documents
                ]
            }
        if self.queues is not None:
            body["queues"] = {c.tenant_id: dict(c.pending) for c in self.queues}
            body["contours"] = {c.tenant_id: c.slug for c in self.queues}
        return json.dumps(body, ensure_ascii=False, indent=1) + "\n"

    @classmethod
    def from_json(cls, text: str) -> Inventory:
        try:
            body = json.loads(text)
        except json.JSONDecodeError as bad:
            raise InventoryError("опись не читается как JSON") from bad
        if not isinstance(body, dict):
            raise InventoryError("опись не объект")
        form = body.get("format")
        if form not in (INVENTORY_FORMAT, INVENTORY_FORMAT_BEFORE_QUEUES):
            raise InventoryError(
                f"форма описи {form!r}, а этот образ читает {INVENTORY_FORMAT!r}"
                f" и {INVENTORY_FORMAT_BEFORE_QUEUES!r}"
            )
        try:
            database = body["database"]
            tables = tuple(
                TableCopy(
                    name=_name(item["name"]),
                    columns=tuple(_identifier(c) for c in item["columns"]),
                    rows=int(item["rows"]),
                )
                for item in database["tables"]
            )
            sequences = tuple(
                SequenceValue(
                    name=_name(item["name"]),
                    last_value=int(item["last_value"]),
                    is_called=bool(item["is_called"]),
                )
                for item in database["sequences"]
            )
            documents: tuple[StoredFile, ...] | None = None
            if "documents" in body:
                documents = tuple(
                    StoredFile(
                        path=_relative(item["path"]),
                        size=int(item["bytes"]),
                        sha256=_hex(item["sha256"]),
                    )
                    for item in body["documents"]["files"]
                )
            return cls(
                taken_at=str(body["taken_at"]),
                schema_revision=_identifier(body["schema_revision"]),
                app_version=str(body["app_version"]),
                schemas=tuple(_identifier(s) for s in database["schemas"]),
                tables=tables,
                sequences=sequences,
                documents=documents,
                declared_absent=tuple(
                    (str(item["name"]), str(item["reason"])) for item in body["declared_absent"]
                ),
                queues=None if form == INVENTORY_FORMAT_BEFORE_QUEUES else _queues(body),
            )
        except InventoryError as bad:
            # Строка проверки ПРОДУКТА (путь за корень тома, не sha256, не адрес очереди) —
            # человеку как есть: она называет значение из описи (`D-12.1-04`).
            raise InventoryError(f"опись неполна или не той формы: {bad}") from bad
        except (KeyError, TypeError, ValueError) as bad:
            # Текст библиотеки (`KeyError`, `int()`) — только причиной, в журнал запуска.
            raise InventoryError("опись неполна или не той формы") from bad


_IDENTIFIER_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_HEX: Final = frozenset("0123456789abcdef")
_SLUG_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")

#: Позиции дефисов в каноническом тексте uuid (``8-4-4-4-12``).
_UUID_DASHES: Final = frozenset({8, 13, 18, 23})


def _queues(body: dict[str, object]) -> tuple[ContourQueues, ...]:
    """Числа очередей описи второй формы: ``queues`` и ``contours`` об ОДНИХ контурах."""
    queues, contours = body["queues"], body["contours"]
    if not isinstance(queues, dict) or not isinstance(contours, dict):
        raise InventoryError("queues и contours описи — не объекты")
    if list(queues) != list(contours):
        raise InventoryError(
            f"очереди и имена названы у разных контуров: {list(queues)}, {list(contours)}"
        )
    counted: list[ContourQueues] = []
    for tenant, pending in queues.items():
        if not isinstance(pending, dict):
            raise InventoryError(f"очереди контура {tenant!r} — не объект")
        counted.append(
            ContourQueues(
                tenant_id=_tenant(tenant),
                slug=_slug(contours[tenant]),
                pending=tuple((_address(a), _count(n)) for a, n in pending.items()),
            )
        )
    return tuple(counted)


def _tenant(value: object) -> str:
    """Идентификатор контура — канонический текст uuid строчными."""
    text = str(value)
    dashes = {index for index, char in enumerate(text) if char == "-"}
    if len(text) != 36 or dashes != _UUID_DASHES or not set(text.replace("-", "")) <= _HEX:
        raise InventoryError(f"не идентификатор контура: {text!r}")
    return text


def _slug(value: object) -> str:
    """Машинное имя контура — правило ``tenant create``: строчная латиница и цифры через дефис."""
    text = str(value)
    words = text.split("-")
    if not set(text) <= _SLUG_CHARS or any(not word for word in words):
        raise InventoryError(f"не машинное имя контура: {text!r}")
    return text


def _address(value: object) -> str:
    """Адрес очереди — ``схема.таблица.колонка`` (адрес отметки работы реестра)."""
    parts = str(value).split(".")
    if len(parts) != 3:
        raise InventoryError(f"не адрес очереди: {value!r}")
    return ".".join(_identifier(part) for part in parts)


def _count(value: object) -> int:
    """Число ожидающих — целое не меньше нуля; ``true`` JSON числом не считается."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InventoryError(f"не число ожидающих: {value!r}")
    return value


def _identifier(value: object) -> str:
    text = str(value)
    if not text or not set(text) <= _IDENTIFIER_CHARS:
        raise InventoryError(f"не идентификатор: {text!r}")
    return text


def _name(value: object) -> str:
    schema, _, table = str(value).partition(".")
    return f"{_identifier(schema)}.{_identifier(table)}"


def _hex(value: object) -> str:
    text = str(value)
    if len(text) != 64 or not set(text) <= _HEX:
        raise InventoryError(f"не sha256: {text!r}")
    return text


def _relative(value: object) -> str:
    """Относительный путь без выхода наверх: опись — вход, и ей не верят на слово."""
    text = str(value)
    parts = text.split("/")
    if not text or text.startswith("/") or "\\" in text or ":" in text:
        raise InventoryError(f"путь не относительный: {text!r}")
    if any(part in {"", ".", ".."} for part in parts):
        raise InventoryError(f"путь выходит за корень тома: {text!r}")
    return text
