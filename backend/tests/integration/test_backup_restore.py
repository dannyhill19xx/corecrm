"""Бэкап и восстановление контура (``OPS-03``, план ``11-19``): манифест, подкоманды, КРУГ.

**Зачем модуль вообще.** До плана ``11-19`` бэкапа, восстановления и круга в дереве не
было ни в каком виде (``grep`` по ``cli.py`` на ``backup|restore|pg_dump`` — ноль), и
гейта, который поймал бы их отсутствие, не было тоже. Обещание поставки при этом было
записано давно — у тома ``documents`` в ``compose.yaml``: «резервируется тем же
способом, что и всё остальное в поставке». Модуль приезжает ТЕМ ЖЕ планом, что и
механизм (урок ``D-09-28``: функция без вызывающего и без узла — долг с ценой).

**Три части.**

1. **Манифест** (задача 1): состав бэкапа сверяется с КАТАЛОГОМ (чем тенант владеет),
   а не со списком в прозе; то, чего в бэкапе нет, объявлено с причиной; ``WIPE_ORDER``
   — манифест шага «стереть», но НЕ манифест бэкапа, и разность равна журналам.
2. **Подкоманды и поставка** (задача 2): ``corecrm backup`` / ``corecrm restore``,
   обёртки ``bin/corecrm``, каталог снимка вне досягаемости ``api``/``agent``/``worker``,
   раздел ``docs/RUNBOOK.md``.
3. **Круг** (задача 3): снять → стереть → восстановить → ответ ASK тот же, включая
   набор ``span_id``; байты документов и журналы вернулись точными числами, сосед не
   тронут. Круг идёт в СОБСТВЕННОЙ одноразовой базе, которую модуль заводит и сносит
   сам: шаг «стереть» физически не может дотянуться до базы, на которую смотрит
   ``TEST_DATABASE_URL``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql as pgsql
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app import backup
from corecrm.app.ask import store as ask_store
from corecrm.app.bus import CommandBus
from corecrm.app.commands.document_attach import AttachDocument
from corecrm.app.defaults import capabilities_of
from corecrm.app.documents.storage import path_for
from corecrm.app.queries.health import QUEUE_SOURCES, ContourHealthView
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.seed import loader
from corecrm.settings import Settings, get_settings
from tests.boundary.test_delivery_contract import (
    TOP_LEVEL_SECTION,
    declared_services,
    service_block,
    without_comments,
)
from tests.conftest import APP_ROLE, set_role_password
from tests.integration.test_auth import with_credentials
from tests.integration.test_noisy_neighbour import _runbook_section

# Ответ без модели, вопрос с историей и контрольные числа берутся у плана ``11-16``
# ИМПОРТОМ: «ответ ASK тот же» здесь и «ответы разные» там — одно и то же
# определение ответа (⌘K по тексту вопроса плюс корпус ASK под адрес карточки),
# и второе определение разошлось бы с первым молча.
from tests.integration.test_tenant_isolation_seed import (
    Answer,
    Tenants,
    Viewer,
    _answer,
    _count,
    _seed_command,
    _shared_wording,
    _viewer,
)
from tests.seed_identity_support import TEST_NEIGHBOUR_TENANT_ID, TEST_TENANT_ID, laid_tenant

REPO: Final = Path(__file__).resolve().parents[3]
BACKEND_SRC: Final = REPO / "backend" / "src" / "corecrm"
COMPOSE_FILE: Final = REPO / "compose.yaml"
FRONTEND_SRC: Final = REPO / "frontend" / "src"

#: Предметы снятия, которые манифест обязан назвать. Закрытый список узла, а не
#: копия манифеста: появление третьего предмета — решение, а не побочный эффект.
EXPECTED_SUBJECTS: Final = {"database": "postgres", "documents": "volume"}

#: Объявленные отсутствующими. Четыре, а не три из критерия: ``vmail`` — четвёртый
#: том поставки, и бэкап, промолчавший о нём, объявлял бы «всё» по форме.
#: Записи звонков из списка ушли планом ``12.1-14``: процесс ``ari`` кладёт их в том
#: ``documents``, и снимок берёт их этим предметом (строка записей — отдельная).
EXPECTED_ABSENT: Final = {"index", "queue", "mailbox"}


# ``compose.yaml`` читается КАК ТЕКСТ, тем же разбором, что у гейта поставки
# (WR-73 ревью фазы 11). PyYAML не объявлен ни в ``[project] dependencies``, ни в
# группе ``dev`` — он приезжает транзитивно экстрой ``uvicorn[standard]``, — и
# ``tests/boundary/test_delivery_contract.py`` прямо запрещает на это опираться.
# Второй довод — один парсер на один файл: текстовый гейт поставки и YAML-гейт
# бэкапа могли бы разойтись в ответе о составе поставки, и сверять их было бы
# нечем. Блок сервиса вырезает ``service_block`` (по отступу), комментарии
# снимает ``without_comments``.

#: Ключ секции ``volumes:`` верхнего уровня — с ЛЮБЫМ значением (``documents: {}``).
_VOLUME_KEY: Final = re.compile(r"^ {2}([a-z][a-z0-9_-]*):")

#: Ключ сервиса (четыре пробела) — конец списка ``volumes:`` внутри блока.
_SERVICE_KEY: Final = re.compile(r"^ {4}[a-z_]+:")

#: Элемент списка монтирований — шесть пробелов и дефис.
_LIST_ITEM: Final = re.compile(r"^ {6}- ")

#: Короткая форма монтирования: ``- "источник:цель[:режим]"`` (кавычки необязательны).
_SHORT_MOUNT: Final = re.compile(r'^ {6}- "?([^"\s]+)"?\s*$')


def _compose_text() -> str:
    return COMPOSE_FILE.read_text(encoding="utf-8")


def _declared_volumes(compose: str) -> set[str]:
    """Имена томов из секции ``volumes:`` верхнего уровня."""
    names: set[str] = set()
    section: str | None = None
    for line in without_comments(compose.splitlines()):
        top = TOP_LEVEL_SECTION.match(line)
        if top is not None:
            section = top.group(1)
            continue
        found = _VOLUME_KEY.match(line) if section == "volumes" else None
        if found is not None:
            names.add(found.group(1))
    return names


def _service_volumes(compose: str, service: str) -> list[tuple[str, str]]:
    """Пары «источник, цель» у монтирований сервиса — короткой формы.

    Длинную форму (``- type: bind`` с ``source``/``target``) поставка не
    использует, и разбор её не знает: такой элемент — громкий отказ узла, а не
    тихий пропуск монтирования.
    """
    pairs: list[tuple[str, str]] = []
    inside = False
    for line in without_comments(service_block(compose, service)):
        if line.startswith("    volumes:"):
            inside = True
            continue
        if not inside:
            continue
        if _SERVICE_KEY.match(line):
            break
        if not _LIST_ITEM.match(line):
            continue
        short = _SHORT_MOUNT.match(line)
        assert short is not None, (
            f"монтирование сервиса {service} не короткой формы: {line.strip()!r} — разбор "
            "длинной формы не заведён, и узел краснеет, а не пропускает его"
        )
        parts = short.group(1).split(":")
        pairs.append((parts[0], parts[1]) if len(parts) > 1 else ("", parts[0]))
    return pairs


# ---------------------------------------------------------------------------
# Задача 1: манифест
# ---------------------------------------------------------------------------


def test_the_manifest_names_its_subjects_with_kind_address_and_reason() -> None:
    """``MANIFEST`` — закрытый список предметов: имя, вид, адрес, письменный довод."""
    found = {subject.name: subject.kind for subject in backup.MANIFEST}
    assert found == EXPECTED_SUBJECTS, (
        f"манифест снимает {found}, узел ждёт {EXPECTED_SUBJECTS}: предмет появился или"
        " пропал молча"
    )
    for subject in backup.MANIFEST:
        assert subject.address.strip(), f"у предмета {subject.name} нет адреса"
        assert len(subject.reason.strip()) >= 80, (
            f"у предмета {subject.name} довод короче строки: «{subject.reason}» — это"
            " название, а не довод"
        )
    assert backup.DATABASE.schemas == ("app", "audit", "public"), backup.DATABASE.schemas


def test_the_declared_absent_list_is_not_empty_and_every_entry_names_its_reason() -> None:
    """``DECLARED_ABSENT`` непуст — и это несущее свойство, а не украшение.

    Бэкап, объявляющий «все хранилища» и снимающий три, врёт формой. Поэтому у каждой
    записи — что это в контуре на самом деле и почему этого в снимке нет.
    """
    assert backup.DECLARED_ABSENT, "список отсутствующего пуст: бэкап объявляет «всё»"
    names = {entry.name for entry in backup.DECLARED_ABSENT}
    assert names == EXPECTED_ABSENT, f"объявлены отсутствующими {names}, ждали {EXPECTED_ABSENT}"
    for entry in backup.DECLARED_ABSENT:
        assert entry.what.strip(), f"у {entry.name} не сказано, что это в контуре"
        assert len(entry.reason.strip()) >= 80, f"у {entry.name} довод короче строки"

    queue = next(entry for entry in backup.DECLARED_ABSENT if entry.name == "queue")
    assert queue.volume == "natsdata", queue.volume
    for price in ("app.outbox", "relay", "двойн", "опубликован"):
        assert price in queue.reason, (
            f"решение по очереди не называет «{price}»: цена обоих исходов обязана быть"
            " записана, иначе заказчик узнает о ней первым"
        )

    index = next(entry for entry in backup.DECLARED_ABSENT if entry.name == "index")
    assert "вектора — в Postgres" in index.reason, (
        "довод про индекс не цитирует stores.py: «индекс пересобирается из базы» без"
        " источника — мнение, а не замер"
    )


def test_every_volume_of_the_delivery_is_either_taken_or_declared_absent() -> None:
    """Перепись томов ``compose.yaml``: каждый — предмет снятия ЛИБО объявленное отсутствие.

    Красна в обе стороны: том, о котором манифест молчит (заведённый следующим планом),
    и том, который манифест называет, а поставки его нет.
    """
    declared = _declared_volumes(_compose_text())
    assert declared, "в compose.yaml не найдено ни одного тома — сломан разбор, а не поставка"
    taken = {subject.volume for subject in backup.MANIFEST if subject.volume}
    absent = {entry.volume for entry in backup.DECLARED_ABSENT if entry.volume}
    assert not taken & absent, f"том и снят, и объявлен отсутствующим: {taken & absent}"
    silent = sorted(declared - taken - absent)
    assert not silent, f"тома поставки, о которых манифест молчит: {silent}"
    phantom = sorted((taken | absent) - declared)
    assert not phantom, f"манифест называет тома, которых в поставке нет: {phantom}"


def test_the_manifest_documents_subject_is_the_root_mounted_by_api_and_worker() -> None:
    """Адрес тома байтов — один на манифест, настройку процесса и монтирование сервисов."""
    default = Settings.model_fields["document_store_root"].default
    assert backup.DOCUMENTS.address == default.as_posix(), (backup.DOCUMENTS.address, default)
    compose = _compose_text()
    for name in ("api", "worker"):
        mounts = dict(_service_volumes(compose, name))
        assert mounts.get("documents") == backup.DOCUMENTS.address, (
            f"{name} монтирует том documents в {mounts.get('documents')!r}, а манифест"
            f" снимает {backup.DOCUMENTS.address!r}: снимок взял бы не тот каталог"
        )


def test_the_catalog_gap_names_the_difference_in_both_directions() -> None:
    """Сверка с каталогом краснеет в ОБЕ стороны и называет разность, а не факт.

    Синтетический каталог: «в манифесте нет таблицы, которой владеет тенант» и «в
    манифесте есть имя, которого в каталоге нет» чинятся по-разному, и сообщения у них
    разные.
    """
    catalog = (
        "app.action_log",
        "app.tenant",
        "audit.change_log",
        "public.alembic_version",
        "public.client",
    )
    gap = backup.catalog_gap(
        schemas=("app", "audit"),
        catalog_tables=catalog,
        catalog_schemas=("app", "audit", "public"),
        tenant_references=("public.client",),
    )
    assert gap.missing == ("public.client",), gap
    assert not gap.unknown and not gap.outside, gap
    assert "public.client" in gap.message() and "нет таблицы" in gap.message()

    gap = backup.catalog_gap(
        schemas=("app", "audit", "public"),
        catalog_tables=(*catalog, "crm.registry"),
        catalog_schemas=("app", "audit", "crm", "public"),
        tenant_references=("public.client",),
    )
    assert gap.outside == ("crm.registry",) and not gap.missing and not gap.unknown, gap
    assert "вне схем манифеста: crm.registry" in gap.message()

    gap = backup.catalog_gap(
        schemas=("app", "audit", "public", "crm"),
        catalog_tables=catalog,
        catalog_schemas=("app", "audit", "public"),
        tenant_references=("public.client",),
    )
    assert gap.unknown == ("crm",), gap
    assert not gap.missing and not gap.outside, gap
    assert "crm" in gap.message() and "которого в каталоге нет" in gap.message()

    gap = backup.catalog_gap(
        schemas=("app", "audit", "public"),
        catalog_tables=("app.tenant", "public.alembic_version", "public.client"),
        catalog_schemas=("app", "audit", "public"),
        tenant_references=("public.client",),
    )
    assert gap.unknown == backup.JOURNALS and not gap.missing, (
        "журнал, которого нет в каталоге, сверка обязана назвать: иначе переименованный"
        " журнал выпал бы из снимка молча"
    )


def _catalog(conn: psycopg.Connection[TupleRow]) -> dict[str, tuple[str, ...]]:
    def column(sql: Any) -> tuple[str, ...]:
        return tuple(str(row[0]) for row in conn.execute(sql).fetchall())

    return {
        "tables": column(backup.ALL_TABLES_QUERY),
        "schemas": column(backup.SCHEMAS_QUERY),
        "references": column(backup.TENANT_REFERENCES_QUERY),
    }


@pytest.mark.db
def test_the_manifest_covers_every_table_the_tenant_owns_by_the_catalog(migrated_db: str) -> None:
    """Состав снимка покрывает каталог: ссылки на ``app.tenant`` ПЛЮС журналы.

    Журналов в запросе ссылок нет ПО ПОСТРОЕНИЮ: у них нет внешнего ключа на тенант,
    потому что журнал переживает запись, которую описывает (``D-15``). Поэтому они
    названы манифестом отдельно, и сверка требует их тоже.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        catalog = _catalog(conn)
        seed_view = loader.tables_referencing_tenant(conn)
    assert sorted(catalog["references"]) == sorted(seed_view), (
        "запрос ссылок на тенант у манифеста бэкапа и у уборки сида отвечают по-разному:"
        f" {sorted(set(catalog['references']) ^ set(seed_view))}"
    )
    assert len(catalog["references"]) >= 40, catalog["references"]
    gap = backup.catalog_gap(
        schemas=backup.DATABASE.schemas,
        catalog_tables=catalog["tables"],
        catalog_schemas=catalog["schemas"],
        tenant_references=catalog["references"],
    )
    assert not gap, gap.message()
    carried = set(backup.carried_tables(catalog["tables"], backup.DATABASE.schemas))
    assert set(backup.JOURNALS) <= carried, sorted(set(backup.JOURNALS) - carried)
    assert backup.REVISION_TABLE not in carried, (
        "ревизия схемы заливается вместе с данными: восстановление на чужую ревизию"
        " перестало бы отказывать до первой строки"
    )


@pytest.mark.db
def test_wipe_order_is_not_the_backup_manifest_and_differs_by_exactly_the_journals(
    migrated_db: str,
) -> None:
    """``WIPE_ORDER`` — «что удалить, чтобы тенант ушёл», бэкапу нужно «что снять, чтобы вернулся».

    Множества различаются РОВНО на журналы, и узел утверждает это РАВЕНСТВОМ разности,
    а не неравенством множеств: неравенство зелено при любом расхождении, в том числе
    при потерянной таблице.
    """
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        references = _catalog(conn)["references"]
    to_return = set(backup.tenant_return_set(references))
    difference = to_return - set(loader.WIPE_ORDER)
    assert difference == set(backup.JOURNALS), (
        f"«что снять, чтобы тенант вернулся» минус «что удалить, чтобы ушёл» = "
        f"{sorted(difference)}, а должно быть ровно журналы {list(backup.JOURNALS)}"
    )


# ---------------------------------------------------------------------------
# Бэкап вне досягаемости приложения: ни чтения, ни строки на экране
# ---------------------------------------------------------------------------

#: Что модуль манифеста может импортировать: данные и чистые функции, без ввода-вывода.
_MANIFEST_IMPORTS: Final = {"__future__", "dataclasses", "json", "typing", "collections.abc"}

#: Вызовы, означающие чтение или запись файловой системы.
_IO_CALLS: Final = {
    "open",
    "read_bytes",
    "read_text",
    "iterdir",
    "glob",
    "rglob",
    "scandir",
    "walk",
    "listdir",
    "copytree",
    "copy2",
}

_BACKUP_WORDS: Final = re.compile(r"бэкап|backup|резервн\w* коп", re.IGNORECASE)


def test_the_backup_manifest_is_out_of_reach_of_the_application_and_absent_from_the_screen() -> (
    None
):
    """Приложение бэкап-хранилище не читает и утверждений о бэкапе не печатает (§ 0.1).

    Строка «последний бэкап {дата}» была бы либо чтением хранилища приложением — ровно
    той досягаемостью, которую убирает плановая заметка роадмапа, — либо утверждением о
    вещи, которую приложение проверить не может.
    """
    tree = ast.parse((BACKEND_SRC / "app" / "backup.py").read_text(encoding="utf-8"))
    imported = {
        alias.name if isinstance(node, ast.Import) else str(node.module)
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert imported <= _MANIFEST_IMPORTS, f"манифест импортирует {imported - _MANIFEST_IMPORTS}"
    calls = sorted(
        {
            node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name | ast.Attribute)
        }
        & _IO_CALLS
    )
    assert not calls, f"модуль манифеста трогает файловую систему: {calls}"

    readers = sorted(
        str(path.relative_to(BACKEND_SRC))
        for path in (BACKEND_SRC / "api").rglob("*.py")
        if "corecrm.app.backup" in path.read_text(encoding="utf-8")
        or backup.SNAPSHOT_MOUNT in path.read_text(encoding="utf-8")
    )
    assert not readers, f"ручки api дотягиваются до бэкапа: {readers}"

    screen = sorted(
        str(path.relative_to(FRONTEND_SRC))
        for path in FRONTEND_SRC.rglob("*")
        if path.suffix in {".ts", ".tsx"}
        and ".test." not in path.name
        and _BACKUP_WORDS.search(path.read_text(encoding="utf-8"))
    )
    assert not screen, f"на экране есть строки про бэкап: {screen}"

    def fields(model: Any) -> set[str]:
        names = set(model.model_fields)
        for info in model.model_fields.values():
            for arg in getattr(info.annotation, "__args__", (info.annotation,)):
                if hasattr(arg, "model_fields"):
                    names |= fields(arg)
        return names

    leaked = sorted(name for name in fields(ContourHealthView) if _BACKUP_WORDS.search(name))
    assert not leaked, f"ответ вкладки «Здоровье» несёт поля про бэкап: {leaked}"


# ---------------------------------------------------------------------------
# Задача 2: подкоманды, обёртка поставки, досягаемость, раздел RUNBOOK
# ---------------------------------------------------------------------------

WRAPPER: Final = REPO / "bin" / "corecrm"
RUNBOOK_SECTION: Final = "## Снятие бэкапа и восстановление"
RUNBOOK_SECTION_LOST: Final = "процедура снятия бэкапа и восстановления выпала из документа"
INSTRUMENT: Final = "tests/integration/test_backup_restore.py"

#: Код отказа конфигурации — тот же EX_CONFIG, что у остальных подкоманд.
EX_CONFIG: Final = 78

#: Сервисы, которым каталог снимка недоступен ПО ПОСТРОЕНИЮ: процесс, слушающий
#: сеть, процесс агента и воркер с моделью.
OUT_OF_REACH: Final = ("api", "agent", "worker")


def _inventory(revision: str, **changes: Any) -> str:
    inventory = backup.Inventory(
        taken_at="2026-11-04T00:00:00+00:00",
        schema_revision=revision,
        app_version="0.0.0",
        schemas=backup.DATABASE.schemas,
        tables=(),
        sequences=(),
        documents=(),
        declared_absent=tuple((a.name, a.reason) for a in backup.DECLARED_ABSENT),
        queues=(),
    )
    if changes:
        inventory = dataclasses.replace(inventory, **changes)
    return inventory.to_json()


def test_the_parser_takes_backup_and_restore_with_their_one_argument() -> None:
    """По одной операции: ``backup --out <каталог>`` и ``restore --from <каталог>``."""
    parser = cli.build_parser()
    taken = parser.parse_args(["backup", "--out", "/var/backups/corecrm"])
    assert taken.func is cli._cmd_backup and taken.out == "/var/backups/corecrm"
    restored = parser.parse_args(["restore", "--from", "/var/backups/corecrm"])
    assert restored.func is cli._cmd_restore and restored.from_dir == "/var/backups/corecrm"
    for argv in (["backup"], ["restore"]):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_the_cli_entry_docstring_names_backup_and_restore() -> None:
    """Докстрока точки входа называет обе подкоманды в перечне и объясняет, почему не ``tenant``."""
    doc = cli.__doc__ or ""
    listing, _, rest = doc.partition("\n\n")
    for name in ("backup", "restore"):
        assert f"| {name}" in listing, f"подкоманда {name} не названа в перечне точки входа"
    assert "``backup`` и ``restore``" in rest, (
        "докстрока не говорит, почему бэкап — глагол верхнего уровня, а не вложенный у"
        " `tenant`: прежняя редакция обещала его контуру"
    )


def test_cli_restore_refuses_a_snapshot_of_another_revision_with_the_declared_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Снимок другой ревизии — объявленный код и человеческая строка, а не исключение драйвера.

    Отказ стоит ДО первого обращения к базе: DSN не задан вовсе, и всё равно 78.
    """
    other = "0040_duplicate_dismissal"
    (tmp_path / backup.INVENTORY_NAME).write_text(_inventory(other), encoding="utf-8")
    assert cli.main(["restore", "--from", str(tmp_path)]) == EX_CONFIG
    err = capsys.readouterr().err
    assert other in err and cli.schema_head() in err, err
    assert "чужую схему" in err, err


def test_cli_restore_refuses_a_directory_without_an_inventory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Каталог без описи — прерванный снимок либо не тот каталог; восстановление не угадывает."""
    assert cli.main(["restore", "--from", str(tmp_path)]) == EX_CONFIG
    assert "описи нет" in capsys.readouterr().err

    (tmp_path / backup.INVENTORY_NAME).write_text('{"format": "other/9"}', encoding="utf-8")
    assert cli.main(["restore", "--from", str(tmp_path)]) == EX_CONFIG
    assert "other/9" in capsys.readouterr().err


def test_the_inventory_of_the_second_form_carries_the_queues_and_reads_the_first_form() -> None:
    """Опись ``corecrm-backup/2`` несёт очереди каждого контура; ``/1`` читается без чисел.

    Критерий 11 § Phase 12.1 (``D-11-44``, план ``12.1-18``): числа — ``{тенант: {адрес: число}}``
    и машинные имена ``{тенант: имя}``; круг ``to_json`` → ``from_json`` их не теряет. Опись
    прежней формы (снимок выпуска 0.6.0 и раньше) принимается: ``queues is None`` — «не
    записаны», а не «ноль». Опись — вход: число не той формы и имена не тех контуров отвергаются.
    """
    first, neighbour = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
    index, agent = "app.index_state.built_at", "app.agent_run.finished_at"
    counted = (
        backup.ContourQueues(tenant_id=first, slug="first", pending=((index, 0), (agent, 0))),
        backup.ContourQueues(
            tenant_id=neighbour, slug="next-door", pending=((index, 1), (agent, 1))
        ),
    )
    text = _inventory(cli.schema_head(), queues=counted)
    body = json.loads(text)
    assert body["format"] == backup.INVENTORY_FORMAT == "corecrm-backup/2"
    assert body["queues"] == {first: {index: 0, agent: 0}, neighbour: {index: 1, agent: 1}}
    assert body["contours"] == {first: "first", neighbour: "next-door"}
    assert backup.Inventory.from_json(text).queues == counted

    older = {k: v for k, v in body.items() if k not in {"queues", "contours"}}
    older["format"] = "corecrm-backup/1"
    assert backup.Inventory.from_json(json.dumps(older)).queues is None

    broken: list[dict[str, Any]] = [
        {**body, "queues": {first: {index: -1, agent: 0}, neighbour: {index: 1, agent: 1}}},
        {**body, "queues": {first: {index: True, agent: 0}, neighbour: {index: 1, agent: 1}}},
        {**body, "contours": {first: "first"}},
        {**body, "queues": {"not-a-tenant": {index: 0}}, "contours": {"not-a-tenant": "first"}},
        {**body, "contours": {first: "First Contour", neighbour: "next-door"}},
        {**body, "queues": {first: {"app.agent_run": 0}, neighbour: {index: 1}}},
        {k: v for k, v in body.items() if k != "queues"},
    ]
    for candidate in broken:
        with pytest.raises(backup.InventoryError):
            backup.Inventory.from_json(json.dumps(candidate))


def test_cli_restore_refuses_an_inventory_path_that_leaves_the_volume(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Опись — вход, и путь файла в ней не выходит за корень тома (``../``)."""
    escape = backup.StoredFile(path="../../etc/passwd", size=1, sha256="0" * 64)
    (tmp_path / backup.INVENTORY_NAME).write_text(
        _inventory(cli.schema_head(), documents=(escape,)), encoding="utf-8"
    )
    assert cli.main(["restore", "--from", str(tmp_path)]) == EX_CONFIG
    assert "выходит за корень" in capsys.readouterr().err


def test_cli_backup_refuses_a_directory_that_is_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Снимок кладётся в ПУСТОЙ каталог: поверх чужого снимка не пишется ни байта."""
    (tmp_path / "keep.txt").write_text("чужое", encoding="utf-8")
    assert cli.main(["backup", "--out", str(tmp_path)]) == EX_CONFIG
    assert "не пуст" in capsys.readouterr().err
    assert sorted(path.name for path in tmp_path.iterdir()) == ["keep.txt"]


def test_cli_backup_refuses_when_the_documents_root_is_absent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Недоступное хранилище — объявленный код: снимок базы без байтов был бы бэкапом базы."""
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(tmp_path / "no-such-volume"))
    get_settings.cache_clear()
    try:
        assert cli.main(["backup", "--out", str(tmp_path / "snapshot")]) == EX_CONFIG
    finally:
        get_settings.cache_clear()
    assert "том documents не смонтирован" in capsys.readouterr().err
    assert not (tmp_path / "snapshot").exists(), "отказ оставил каталог снимка"


def test_cli_backup_lays_the_snapshot_under_a_closed_umask_and_a_closed_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, migrated_db: str
) -> None:
    """WR-03: файлы снимка — почта всех контуров, хеши паролей, дайджесты токенов сессий.

    До правки ни подкоманда, ни обёртка права не ставили: файлы ложились с umask
    процесса (обычно 0644, каталоги 0755) на bind-mount хоста, читаемые любым
    локальным пользователем машины контура. Теперь до ПЕРВОГО файла снимка стоят
    ``umask 077`` и ``chmod 0700`` корня, а после команды umask процесса возвращён.

    Мерится порядком вызовов, а не битами режима: на Windows-боксе разработки
    ``os.umask`` хранит только биты владельца, и прочитанный обратно режим не
    отличил бы правку от её отсутствия. Снятие базы и тома подменено записью
    «первый файл»: предмет узла — что делает подкоманда ДО него.
    """
    events: list[tuple[Any, ...]] = []
    real_umask, real_chmod = os.umask, os.chmod

    def umask(mask: int) -> int:
        previous = real_umask(mask)
        events.append(("umask", mask, previous))
        return previous

    def chmod(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        events.append(("chmod", Path(path), mode))
        real_chmod(path, mode, *args, **kwargs)

    def first_file(_conn: Any, target: Path, _subject: Any) -> Any:
        events.append(("first-file",))
        (target / backup.DATABASE_DIR).mkdir(parents=True)
        return "0044_contour_journal", (), (), (), ()

    monkeypatch.setattr(os, "umask", umask)
    monkeypatch.setattr(os, "chmod", chmod)
    monkeypatch.setattr(cli, "_snapshot_database", first_file)
    monkeypatch.setattr(cli, "_snapshot_volume", lambda *_: ())
    root = tmp_path / "documents"
    root.mkdir()
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    out = tmp_path / "snapshot"
    try:
        code = cli.main(["--database-url", migrated_db, "backup", "--out", str(out)])
    finally:
        get_settings.cache_clear()

    assert code == 0
    before = events[: events.index(("first-file",))]
    masks = [event for event in events if event[0] == "umask"]
    assert [event[1] for event in before if event[0] == "umask"][:1] == [0o077], (
        f"до первого файла снимка umask 077 не поставлен: {before}"
    )
    assert ("chmod", out, 0o700) in before, f"корень снимка не закрыт до первого файла: {before}"
    assert masks[-1][1] == masks[0][2], f"umask процесса не возвращён после снимка: {masks}"


def _wrapper_function(name: str) -> str:
    text = WRAPPER.read_text(encoding="utf-8")
    found = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}", text, re.MULTILINE | re.DOTALL)
    assert found is not None, f"в обёртке нет функции {name}"
    return found.group(1)


def test_cli_wrapper_runs_backup_and_restore_in_migrate_with_explicit_mounts() -> None:
    """Обёртки — контейнером ``migrate`` (секрет владельца), каталог монтируется ЯВНО."""
    text = WRAPPER.read_text(encoding="utf-8")
    header = text.split("set -eu")[0]
    for name in ("backup", "restore"):
        assert f"bin/corecrm {name}" in header, f"команды {name} нет в справке обёртки"
        assert f"{name}) cmd_{name}" in text, f"обёртка не разбирает `{name}`"
    assert f'BACKUP_MOUNT="{backup.SNAPSHOT_MOUNT}"' in text, (
        "путь каталога снимка в обёртке разошёлся с манифестом"
    )
    documents = f"$volume:{backup.DOCUMENTS.address}"

    taken = without_comments(_wrapper_function("cmd_backup").splitlines())
    run = [line for line in taken if "dc run --rm" in line]
    assert len(run) == 1, run
    assert "migrate corecrm backup" in run[0], run
    assert f'"{documents}:ro"' in run[0], "том байтов не смонтирован или смонтирован на запись"
    assert ':$BACKUP_MOUNT"' in run[0], "каталог снимка не смонтирован явно"
    assert any("volume=$(project_volume documents)" in line for line in taken), (
        "имя тома не спрошено у поставки"
    )

    restored = without_comments(_wrapper_function("cmd_restore").splitlines())
    run = [line for line in restored if "dc run --rm" in line]
    assert len(run) == 1, run
    assert "migrate corecrm restore" in run[0], run
    assert f'"{documents}"' in run[0], "том байтов не смонтирован на запись"
    assert ':$BACKUP_MOUNT:ro"' in run[0], "снимок смонтирован на запись: restore его не правит"
    assert any("volume=$(project_volume documents)" in line for line in restored), (
        "имя тома не спрошено у поставки"
    )

    for body in (_wrapper_function("cmd_backup"), _wrapper_function("cmd_restore")):
        assert "api corecrm" not in body, "бэкап идёт контейнером api — секретом прикладной роли"

    shell = shutil.which("sh")
    if shell is not None:
        checked = subprocess.run(
            [shell, "-n", str(WRAPPER)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert checked.returncode == 0, checked.stderr


#: Выдача ``docker compose config`` в том виде, в каком её читает обёртка: CRLF
#: Windows и соседние ключи до и после искомого тома.
_CONFIG_SAMPLE: Final = (
    "name: corecrm\r\nservices:\r\n  documents:\r\n    image: x\r\n"
    "volumes:\r\n  documents:\r\n    name: corecrm_documents\r\n"
    "  natsdata:\r\n    name: corecrm_natsdata\r\nsecrets:\r\n  documents:\r\n"
    "    name: wrong_secret\r\n"
)


def test_cli_wrapper_mounts_the_project_volume_and_never_a_bare_volume_name() -> None:
    """Том байтов — ТОМ ПОСТАВКИ ``<проект>_documents``, а не глобальный том ``documents``.

    Найдено живым прогоном плана: ``docker compose run -v documents:…`` проектного
    префикса не добавляет и молча заводит новый пустой том с голым именем. Снимок
    контура разработки вышел с «файлов 0» при пяти файлах в томе контура, а
    восстановление легло бы в том, которого не видит ни один сервис. Узел исполняет
    НАСТОЯЩУЮ функцию обёртки на выдаче ``docker compose config``.
    """
    text = WRAPPER.read_text(encoding="utf-8")
    bare = [
        line.strip()
        for line in without_comments(text.splitlines())
        if re.search(r'-v "documents:', line)
    ]
    assert not bare, f"обёртка монтирует том голым именем: {bare}"

    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("нет sh — функцию обёртки исполнить нечем")
    function = "project_volume() {\n" + _wrapper_function("project_volume") + "}\n"
    script = (
        f"dc() {{ printf '%s' \"$SAMPLE\"; }}\n{function}"
        'printf "[%s]" "$(project_volume documents)" "$(project_volume natsdata)"'
        ' "$(project_volume pgdata)"\n'
    )
    found = subprocess.run(
        [shell, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "SAMPLE": _CONFIG_SAMPLE},
    )
    assert found.returncode == 0, found.stderr
    assert found.stdout == "[corecrm_documents][corecrm_natsdata][]", found.stdout


def test_the_backup_directory_is_out_of_reach_of_api_agent_and_worker() -> None:
    """Каталог снимка не смонтирован ни у одного сервиса поставки — чтением ``compose.yaml``.

    Узел стоит на ЧТЕНИИ поставки, а не на намерении: монтирование, добавленное
    следующим планом, краснеет здесь. Обёртка монтирует каталог только в одноразовый
    ``docker compose run --rm migrate``.
    """
    compose = _compose_text()
    services = declared_services(compose)
    for name in OUT_OF_REACH:
        assert name in services, f"сервиса {name} в поставке нет — узел проверял бы пустоту"
    reaching = sorted(
        f"{name}: {source}:{target}"
        for name in services
        for source, target in _service_volumes(compose, name)
        if target.rstrip("/") == backup.SNAPSHOT_MOUNT
        or target.startswith(backup.SNAPSHOT_MOUNT + "/")
        or "backup" in source.lower()
        or "backup" in target.lower()
    )
    assert not reaching, f"каталог бэкапа досягаем из сервисов поставки: {reaching}"
    assert backup.SNAPSHOT_MOUNT in WRAPPER.read_text(encoding="utf-8")


def test_the_runbook_has_the_backup_section() -> None:
    """(а) Раздел существует по заголовку, ровно один."""
    assert _runbook_section(RUNBOOK_SECTION, RUNBOOK_SECTION_LOST).strip()


def test_the_runbook_backup_section_names_both_commands() -> None:
    """(б) Раздел называет ТЕ команды, что исполняет поставка, а не их описание."""
    section = _runbook_section(RUNBOOK_SECTION, RUNBOOK_SECTION_LOST)
    for line in ("bin/corecrm backup --out", "bin/corecrm restore --from"):
        assert line in section, (
            f"раздел не называет «{line}»: процедура описана, а исполнить её нечем"
        )


def test_the_runbook_backup_section_names_the_instrument() -> None:
    """(в) Раздел называет прибор, которым проверен круг, и границу «что не входит»."""
    section = _runbook_section(RUNBOOK_SECTION, RUNBOOK_SECTION_LOST)
    assert INSTRUMENT in section, (
        f"раздел не называет прибор {INSTRUMENT}: процедура есть, а чем проверен круг — нет"
    )
    assert "natsdata" in section and "### Что НЕ входит" in section, (
        "раздел не называет решение по очереди: заказчик узнает о нём первым"
    )


#: Подписи компонентов на вкладке «Здоровье» — словарь экрана (``HEALTH_COMPONENTS`` в copy.ts).
_TAB_LABEL: Final = re.compile(r"^\s+([a-z]+): '([^']+)',$", re.MULTILINE)


def _tab_labels() -> dict[str, str]:
    copy = (FRONTEND_SRC / "lib" / "copy.ts").read_text(encoding="utf-8")
    block = copy.partition("export const HEALTH_COMPONENTS")[2].partition("\n}\n")[0]
    return dict(_TAB_LABEL.findall(block))


def test_the_runbook_backup_step_1_names_the_four_queues_and_the_numbers_of_the_inventory() -> None:
    """(г) Шаг 1 снятия: четыре очереди раздела «Очереди», и числа каждого контура пишет снимок.

    Критерий 11 § Phase 12.1 (``D-11-44``, план ``12.1-18``). До плана шаг называл только агента и
    индексатор и ставил «ноль на вкладке» условием, а вкладка тенантная: оператор установки на
    пять контуров видел ноль своего контура, снимок брал все. Теперь пустые очереди — пожелание;
    шаг называет все четыре строки раздела именами вкладки и ключами реестра, а раздел — строки
    ``backup``/``restore`` с числами, форму описи ``corecrm-backup/2``, строку описи ``/1`` и
    следствие ``D-11-28``.
    """
    section = _runbook_section(RUNBOOK_SECTION, RUNBOOK_SECTION_LOST)
    taking = "\n".join(_procedure(section, "### Процедура снятия"))
    step = taking.partition("**1.")[2].partition("**2.")[0]
    labels = _tab_labels()
    for key, _address in QUEUE_SOURCES:
        assert f"`{key}`" in step and f"«{labels[key]}»" in step, (
            f"шаг 1 снятия не называет очередь «{labels[key]}» (`{key}`)"
        )
    assert "ноль у агента и индексатора" not in step, (
        "шаг 1 по-прежнему ставит ноль вкладки условием: для установки из нескольких контуров"
        " он невыполним (D-11-44)"
    )
    for named in (
        "backup: очереди на момент снимка",
        "restore: очереди на момент снимка",
        "corecrm-backup/2",
        "очереди на момент снимка не записаны (опись corecrm-backup/1)",
        "D-11-28",
    ):
        assert named in section, f"раздел бэкапа не называет «{named}»"


# ---------------------------------------------------------------------------
# WR-207: владелец снимка — пользователь образа, и процедура вокруг этого
# ---------------------------------------------------------------------------

#: Как образ заводит своего пользователя — строка ``deploy/Dockerfile.backend``.
IMAGE_USER: Final = re.compile(r"useradd\b[^\n]*--uid\s+(\d+)[^\n]*\s(\w+)\s*\\?$", re.MULTILINE)


def _image_user() -> tuple[int, str]:
    found = IMAGE_USER.search((REPO / "deploy" / "Dockerfile.backend").read_text("utf-8"))
    assert found is not None, "образ не заводит пользователя useradd --uid — узлу не с чем сверять"
    return int(found.group(1)), found.group(2)


def test_the_image_user_named_by_the_cli_is_the_one_the_image_creates() -> None:
    """Число из строк отказа и процедуры — ТО, под которым работает образ, а не память о нём."""
    uid, _name = _image_user()
    assert getattr(cli, "_IMAGE_UID", None) == uid, (
        f"cli называет пользователя образа {getattr(cli, '_IMAGE_UID', None)}, а образ — {uid}"
    )


def _wrapper_functions() -> str:
    """Все функции обёртки и пути снимка и журнала — чтобы исполнить её глагол с подменённым ``dc``.

    С плана ``12.1-01`` глагол идёт префиксом ``with_run_journal`` (каталог журнала одноразовых
    команд), которому нужны ``RUN_JOURNAL_MOUNT`` и корень установки: корень — каталог
    сценария узла, то есть его временный каталог, а не дерево репозитория.
    """
    text = WRAPPER.read_text(encoding="utf-8")
    mounts = [
        re.search(rf"^{name}=.*$", text, re.MULTILINE)
        for name in ("BACKUP_MOUNT", "RUN_JOURNAL_MOUNT")
    ]
    assert all(mounts), "в обёртке нет BACKUP_MOUNT или RUN_JOURNAL_MOUNT"
    bodies = re.findall(r"^[a-z_]+\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL)
    assert len(bodies) > 10, f"разбор функций обёртки нашёл {len(bodies)}"
    root = 'ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\n'
    return root + "".join(f"{found.group(0)}\n" for found in mounts if found) + "".join(bodies)


def _snapshot_source(call: str) -> str:
    """Каталог хоста, смонтированный в каталог снимка, — по пути монтажа, а не по позиции ``-v``."""
    mounted = [part for part in call.split(" -v ")[1:] if f":{backup.SNAPSHOT_MOUNT}" in part]
    assert len(mounted) == 1, call
    return mounted[0].split(f":{backup.SNAPSHOT_MOUNT}")[0]


def test_cli_wrapper_gives_the_snapshot_directory_to_the_image_user_before_the_backup(
    tmp_path: Path,
) -> None:
    """WR-207: каталог снимка принадлежит пользователю образа ДО того, как в нём пишет снятие.

    До правки обёртка создавала каталог от имени оператора (``mkdir -p``, ``0755``) и
    монтировала его в ``migrate``, работающий под uid образа: на Linux снятие не могло
    ни писать в корень, ни сузить его права — «Permission denied», а требование
    ``chown`` стояло в процедуре ПОСЛЕ снятия. Узел исполняет НАСТОЯЩИЙ ``cmd_backup``
    с записывающим ``dc`` и сверяет последовательность вызовов: одноразовый контейнер
    от root отдаёт смонтированный каталог пользователю образа — и только потом снятие.
    """
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("нет sh — глагол обёртки исполнить нечем")
    log = tmp_path / "dc.log"
    out = tmp_path / "snapshot"
    # Файлом, а не `sh -c`: кириллица комментариев обёртки в аргументе командной строки
    # Windows доезжает до sh перекодированной, и разбор ломается не там, где правка.
    script = tmp_path / "backup.sh"
    script.write_text(
        "set -eu\n" + _wrapper_functions() + 'dc() { printf "%s\\n" "$*" >> "$LOG"; }\n'
        "require_docker() { :; }\nensure_secrets() { :; }\n"
        "project_volume() { echo corecrm_documents; }\n"
        'cmd_backup --out "$OUT"\n',
        encoding="utf-8",
        newline="\n",
    )
    ran = subprocess.run(
        [shell, script.as_posix()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "LOG": log.as_posix(), "OUT": out.as_posix()},
    )
    assert ran.returncode == 0, ran.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    taking = [index for index, call in enumerate(calls) if "corecrm backup --out" in call]
    assert len(taking) == 1, calls
    mount = f":{backup.SNAPSHOT_MOUNT} "
    _uid, name = _image_user()
    owning = [
        index
        for index, call in enumerate(calls[: taking[0]])
        if "--user root" in call and "chown" in call and mount in call and f"{name}:" in call
    ]
    assert owning, (
        f"до снятия каталог снимка пользователю образа ({name}) не отдан: {calls}. На Linux"
        " корень создан оператором, и снятие под uid образа в него не пишет"
    )
    source = _snapshot_source(calls[taking[0]])
    assert f" -v {source}{mount}" in calls[owning[-1]], (
        f"отдан не тот каталог, что смонтирован снятию: {calls}"
    )


def _run_wrapper_verb(
    place: Path, call: str, *, prelude: str = "", env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Исполнить глагол НАСТОЯЩЕЙ обёртки с записывающим ``dc``: исход и вызовы ``dc`` по порядку.

    Файлом, а не ``sh -c`` — довод у узла WR-207 выше. ``prelude`` — подмены поверх
    функций обёртки (например, ``cd``, который не входит в каталог снимка).
    """
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("нет sh — глагол обёртки исполнить нечем")
    place.mkdir(parents=True, exist_ok=True)
    log = place / "dc.log"
    log.write_text("", encoding="utf-8")
    script = place / "verb.sh"
    script.write_text(
        "set -eu\n" + _wrapper_functions() + 'dc() { printf "%s\\n" "$*" >> "$LOG"; }\n'
        "require_docker() { :; }\nensure_secrets() { :; }\n"
        "project_volume() { echo corecrm_documents; }\n" + prelude + call + "\n",
        encoding="utf-8",
        newline="\n",
    )
    ran = subprocess.run(
        [shell, script.as_posix()],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "LOG": log.as_posix(), **(env or {})},
    )
    return ran, log.read_text(encoding="utf-8").splitlines()


#: ``cd``, который не входит в САМ каталог снимка, — аналог корня ``0700`` uid образа для
#: оператора не root (CR-301). В родителя и куда угодно ещё — как обычно.
_NO_ENTRY: Final = 'cd() { [ "${2:-$1}" = "$SNAP" ] && return 1; command cd "$@"; }\n'


def test_cli_wrapper_takes_the_snapshot_path_without_entering_the_snapshot(
    tmp_path: Path,
) -> None:
    """CR-301: путь снимка для ``docker -v`` — без входа в сам снимок, у ``restore`` и ``backup``.

    После WR-207 корень снимка принадлежит uid образа с правами ``0700``, и оператор не
    root в него не входит. ``host_dir`` вычислял путь ``cd`` в САМ каталог, подстановка
    падала под ``set -e``, и ``bin/corecrm restore`` обрывался строкой оболочки ещё до
    docker — и со своим снимком, и с принесённым после лекарства RUNBOOK. То же ждало
    повтор ``backup`` в каталог прерванного снятия. Права Linux этот бокс не применяет:
    отказ во входе подменён функцией ``cd``. Узел исполняет НАСТОЯЩИЕ ``cmd_restore`` и
    ``cmd_backup`` и требует, чтобы обёртка дошла до команды контейнера с тем же
    каталогом. Каталога нет — отказ строкой глагола, а не ошибкой ``cd``.
    """
    for verb, flag in (("restore", "--from"), ("backup", "--out")):
        place = tmp_path / verb
        snapshot = place / "corecrm-2026-11-08"
        snapshot.mkdir(parents=True)
        ran, calls = _run_wrapper_verb(
            place,
            f'cmd_{verb} {flag} "$SNAP"',
            prelude=_NO_ENTRY,
            env={"SNAP": snapshot.as_posix()},
        )
        assert ran.returncode == 0, (
            f"{verb}: обёртка не дошла до контейнера, когда в корень снимка не войти (0700 uid"
            f" образа): код {ran.returncode}, stderr {ran.stderr!r}, вызовы dc {calls}"
        )
        command = [
            call
            for call in calls
            if f"migrate corecrm {verb} {flag} {backup.SNAPSHOT_MOUNT}" in call
        ]
        assert len(command) == 1, calls
        source = _snapshot_source(command[0])
        assert os.path.samefile(source, snapshot), f"{verb}: смонтирован не тот каталог: {source}"

    missing = tmp_path / "absent" / "corecrm-none"
    ran, calls = _run_wrapper_verb(
        tmp_path / "missing", 'cmd_restore --from "$SNAP"', env={"SNAP": missing.as_posix()}
    )
    assert ran.returncode != 0 and not calls, (ran.returncode, calls)
    assert "restore:" in ran.stderr and missing.name in ran.stderr, ran.stderr
    assert "cd:" not in ran.stderr, f"каталога нет — а отказ строкой оболочки: {ran.stderr!r}"


# ---------------------------------------------------------------------------
# tenant delete — операция владельца с томом байтов на запись (план 12.1-10)
# ---------------------------------------------------------------------------

#: Раздел RUNBOOK удаления контура. Его называет строка оператора ``deletion.REMNANTS``.
DELETION_SECTION: Final = "## Удаление контура"
DELETION_SECTION_LOST: Final = "процедура удаления контура выпала из документа"


def test_cli_wrapper_runs_tenant_delete_in_migrate_with_the_project_volume(tmp_path: Path) -> None:
    """``tenant delete`` — контейнером ``migrate`` и ПРОЕКТНЫМ томом ``documents`` на запись.

    Удаление — операция владельца базы (снимает строки всех таблиц контура, ставит надгробие,
    стирает журнал) и тома (снимает каталог контура), поэтому оно идёт там же, где
    ``restore``: секрет владельца у ``migrate``, том — от ``project_volume`` (голое имя завело бы
    пустой глобальный том, и удаление сняло бы ноль файлов). ``create`` и ``configure`` — по-
    прежнему ``api``: онбординг пишет шиной под RLS. Узел исполняет НАСТОЯЩИЙ ``cmd_tenant``
    с записывающим ``dc``.
    """
    header = WRAPPER.read_text(encoding="utf-8").split("set -eu")[0]
    assert "delete" in next(line for line in header.splitlines() if "bin/corecrm tenant" in line)

    ran, calls = _run_wrapper_verb(
        tmp_path / "delete", "cmd_tenant delete --slug acme-1 --confirm acme-1"
    )
    assert ran.returncode == 0, ran.stderr
    deleting = [call for call in calls if "corecrm tenant delete" in call]
    assert len(deleting) == 1, calls
    call = deleting[0]
    assert call.startswith("run --rm "), call
    assert call.endswith(" migrate corecrm tenant delete --slug acme-1 --confirm acme-1"), call
    assert f" -v corecrm_documents:{backup.DOCUMENTS.address} " in call, (
        f"том байтов не смонтирован проектным именем на запись: {call}"
    )
    assert "/var/log/corecrm/runs" in call, f"журнал одноразового глагола не смонтирован: {call}"

    ran, calls = _run_wrapper_verb(
        tmp_path / "create",
        "cmd_tenant create --slug acme-1 --name Акме --admin-email a@acme.test --admin-name А",
    )
    assert ran.returncode == 0, ran.stderr
    creating = [call for call in calls if "corecrm tenant create" in call]
    assert len(creating) == 1 and " api corecrm tenant create " in creating[0], calls
    assert "documents" not in creating[0], "онбордингу том байтов не нужен"

    body = without_comments(_wrapper_function("cmd_tenant_delete").splitlines())
    assert any("volume=$(project_volume documents)" in line for line in body), body


def test_the_runbook_names_the_contour_deletion_its_trace_and_what_stays_outside() -> None:
    """Раздел «Удаление контура»: команда, след, остатки вне базы и срок снимков — 30 дней.

    Ограничение поставки (решение владельца «Журналы удалённого контура»): снимок, снятый до
    удаления, вернёт удалённый контур при восстановлении. Срок называет и раздел бэкапа — его
    читает тот, кто настраивает ротацию снимков, а не тот, кто удаляет контур.
    """
    section = _runbook_section(DELETION_SECTION, DELETION_SECTION_LOST)
    for needle in (
        "bin/corecrm tenant delete --slug",
        "--confirm",
        "152-ФЗ",
        "tenant.delete",
        "natsdata",
        "VACUUM",
        "docker logs",
        "30 дней",
        "tests/integration/test_tenant_delete.py",
        "### Что НЕ входит",
    ):
        assert needle in section, f"раздел удаления контура не называет «{needle}»"
    assert "владелец" in section and "ст. 21" in section, (
        "открытый пункт для человека — юридическую формулировку подтверждает владелец — не назван"
    )
    assert "30 дней" in _runbook_section(RUNBOOK_SECTION, RUNBOOK_SECTION_LOST), (
        "срок хранения снимков не назван в разделе бэкапа"
    )
    from corecrm.app.tenants import deletion

    assert f"«{DELETION_SECTION[3:]}»" in deletion.REMNANTS, deletion.REMNANTS


def test_the_runbook_deletion_step_1_names_the_four_queues_of_the_deleted_contour() -> None:
    """Шаг 1 удаления: четыре очереди раздела «Очереди» и ноль — по УДАЛЯЕМОМУ контуру.

    ``D-12.1-38`` (план ``12.1-23``): шаг повторял дефект ``D-11-44`` — «ноль у агента и
    индексатора», две строки из четырёх. Форма — исправленный шаг 1 снятия (узел выше): все
    четыре строки именами вкладки и ключами реестра. Условие у удаления своё: ноль нужен по
    контуру, который удаляется (его необработанное сообщение после подъёма упёрлось бы в
    надгробие), а очереди соседей удалению не мешают.
    """
    section = _runbook_section(DELETION_SECTION, DELETION_SECTION_LOST)
    procedure = "\n".join(_procedure(section, "### Процедура"))
    step = procedure.partition("**1.")[2].partition("**2.")[0]
    labels = _tab_labels()
    for key, _address in QUEUE_SOURCES:
        assert f"`{key}`" in step and f"«{labels[key]}»" in step, (
            f"шаг 1 удаления не называет очередь «{labels[key]}» (`{key}`)"
        )
    assert "ноль у агента и индексатора" not in step, (
        "шаг 1 удаления называет две очереди из четырёх (D-12.1-38, повтор D-11-44)"
    )
    assert "удаляемого контура" in step, "шаг 1 не говорит, по какому контуру нужен ноль"


#: ``dc``, который записывает вызов и ИСПОЛНЯЕТ сценарий одноразового контейнера ``sh -c`` на
#: каталоге хоста (WR-303): ``chown``, ``id`` и ``stat`` — двойники из ``$FAKEBIN``, и
#: исполненный ``chown`` ложится в тот же журнал строкой ``chown …``. Сценарию, как в
#: контейнере, подаются каталог (``$0``) и последний аргумент вызова — режим отдачи (``$1``:
#: ``snapshot`` либо ``journal``, план ``12.1-01``); монтаж — любого из двух каталогов.
_EXECUTING_DC: Final = (
    'FAKEBIN=$(cd "$FAKEBIN" && pwd)\n'
    "dc() {\n"
    '    printf "%s\\n" "$*" >> "$LOG"\n'
    '    source="" script="" last=""\n'
    "    while [ $# -gt 0 ]; do\n"
    '        case "$1" in\n'
    '        -v) source="${2%:$BACKUP_MOUNT}"; source="${source%:$RUN_JOURNAL_MOUNT}"; shift ;;\n'
    '        -c) script="$2"; shift ;;\n'
    '        *) last="$1" ;;\n'
    "        esac\n"
    "        shift\n"
    "    done\n"
    '    [ -n "$script" ] || return 0\n'
    '    PATH="$FAKEBIN:$PATH" sh -c "$script" "$source" "$last"\n'
    "}\n"
)


def _fake_bin(place: Path, owner: int) -> Path:
    """Двойники ``chown`` (пишет в журнал), ``id`` (uid образа) и ``stat`` (владелец каталога)."""
    uid, _name = _image_user()
    folder = place / "fakebin"
    folder.mkdir(parents=True)
    for name, body in (
        ("chown", 'printf "chown %s\\n" "$*" >> "$LOG"'),
        ("id", f"echo {uid}"),
        ("stat", f"echo {owner}"),
    ):
        path = folder / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="\n")
        path.chmod(0o755)
    return folder


def test_cli_wrapper_never_gives_away_a_directory_that_is_not_empty(tmp_path: Path) -> None:
    """WR-303: владелец меняется только у ПУСТОГО каталога и только когда он другой.

    До правки обёртка отдавала uid образа ЛЮБОЙ существующий ``--out`` (``mkdir -p``
    принимает его молча) — и только потом снятие внутри контейнера отказывало «не
    пуст». Опечатка ``--out ~`` или ``--out .`` меняла владельца домашнего каталога (sshd
    со ``StrictModes`` отвергает вход по ключу) или корня репозитория, а вернуть его мог
    только root. Узел исполняет НАСТОЯЩИЙ ``cmd_backup``; сценарий контейнера отдачи
    исполняется на каталоге хоста с двойниками ``chown``/``id``/``stat``. Смена
    владельца — исполненный ``chown`` или прежняя форма ``--entrypoint chown``.

    1. Непустой каталог, который оператор читает, — отказ ДО docker, с путём.
    2. Непустой каталог, который оператор НЕ читает (корень прерванного снятия,
       ``10001:0700``), — отказ проверкой в контейнере от root, до ``chown``, с путём.
    3. Пустой каталог, уже принадлежащий uid образа, — ``chown`` не зовётся (NFS с
       ``root_squash`` дал бы на нём ``EPERM``), снятие идёт.
    4. Пустой каталог оператора — отдаётся и снимается (то, ради чего WR-207).
    """
    uid, _name = _image_user()

    def changed(calls: list[str]) -> list[str]:
        return [c for c in calls if c.startswith("chown ") or "--entrypoint chown" in c]

    def taken(calls: list[str]) -> bool:
        return any("migrate corecrm backup --out" in call for call in calls)

    cases = (
        ("readable", True, 1000, False),
        ("unreadable", True, 1000, True),
        ("owned", False, uid, False),
        ("operator", False, 1000, False),
    )
    for case, full, owner, hidden in cases:
        place = tmp_path / case
        out = place / "corecrm-2026-11-08"
        out.mkdir(parents=True)
        if full:
            (out / "notes.txt").write_text("чужой файл\n", encoding="utf-8")
        prelude = _EXECUTING_DC
        if hidden:
            prelude += 'operator_reads() { [ "$1" != "$SNAP" ]; }\n'
        ran, calls = _run_wrapper_verb(
            place,
            'cmd_backup --out "$SNAP"',
            prelude=prelude,
            env={"SNAP": out.as_posix(), "FAKEBIN": _fake_bin(place, owner).as_posix()},
        )
        if full:
            assert not changed(calls), (
                f"{case}: владелец НЕПУСТОГО каталога {out} сменён до отказа: {calls}"
            )
            assert ran.returncode != 0 and not taken(calls), (case, ran.returncode, calls)
            assert out.as_posix() in ran.stderr and "не пуст" in ran.stderr, (
                f"{case}: отказ не называет каталог: {ran.stderr!r}"
            )
        else:
            assert ran.returncode == 0 and taken(calls), (case, ran.returncode, ran.stderr, calls)
        if case == "unreadable":
            assert any("--user root" in call for call in calls), (
                f"каталог, который оператор не читает, отказан не проверкой в контейнере: {calls}"
            )
        if case == "owned":
            assert not changed(calls), f"каталог уже uid {uid}, а chown зовётся: {calls}"
        if case == "operator":
            done = [index for index, call in enumerate(calls) if call.startswith("chown ")]
            backup_at = next(i for i, call in enumerate(calls) if "corecrm backup --out" in call)
            assert done and done[0] < backup_at, f"пустой каталог оператора не отдан: {calls}"


#: Подраздел процедуры: строки от заголовка до следующего ``### ``.
def _procedure(section: str, heading: str) -> list[str]:
    lines = section.splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == heading]
    assert len(starts) == 1, f"подраздела «{heading}» нет в разделе бэкапа"
    body: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith("### "):
            break
        body.append(line)
    return body


def test_the_runbook_keeps_the_snapshot_owned_by_the_image_user_from_backup_to_restore() -> None:
    """WR-207: процедура вокруг прав снимка — до снятия, при переносе и перед восстановлением.

    Права ``0600``/``0700`` и владельца uid образа ставит команда; процедура обязана с
    ними уживаться. Три утверждения чтением раздела:

    1. в процедуре снятия ни одна строка ПОСЛЕ команды снятия не зовёт ``chown`` —
       владелец ставится до снятия (обёрткой), а не после;
    2. перенос снимка с машины сохраняет владельца и права числом (``--numeric-ids``):
       снимок читают только root и uid образа, и копия обычным пользователем
       невозможна по построению;
    3. в процедуре восстановления до команды восстановления стоит ``chown -R`` снимка
       на uid образа: копия, принесённая с другой машины, принадлежит не ему, корень
       ``0700`` его не пустит.

    Ни одна команда раздела не расширяет права (``chmod 777``, ``a+r``, ``o+r``).
    """
    section = _runbook_section(RUNBOOK_SECTION, RUNBOOK_SECTION_LOST)
    uid, _name = _image_user()

    taking = _procedure(section, "### Процедура снятия")
    backup_at = next(i for i, line in enumerate(taking) if "bin/corecrm backup --out" in line)
    late = [line.strip() for line in taking[backup_at + 1 :] if "chown" in line]
    assert not late, f"процедура снятия отдаёт каталог пользователю образа ПОСЛЕ снятия: {late}"
    assert any("--numeric-ids" in line for line in taking[backup_at + 1 :]), (
        "процедура не говорит, как унести снимок 0600/0700, сохранив владельца и права"
    )

    restoring = _procedure(section, "### Процедура восстановления")
    restore_at = next(i for i, line in enumerate(restoring) if "bin/corecrm restore --from" in line)
    owning = [
        line.strip()
        for line in restoring[:restore_at]
        if re.search(rf"chown -R {uid}\b", line) and "/srv/backups/corecrm-" in line
    ]
    assert owning, (
        f"восстановление не отдаёт принесённый снимок uid {uid} до команды: копия с другой"
        " машины принадлежит не ему, и корень 0700 его не пустит"
    )
    widening = [
        line.strip()
        for line in section.splitlines()
        if re.search(r"chmod\s+(-R\s+)?(777|a\+r|o\+r)", line) and "`chmod" not in line
    ]
    assert not widening, f"процедура расширяет права снимка: {widening}"


def test_cli_restore_names_the_image_user_when_the_snapshot_is_not_readable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """WR-207: снимок, который uid образа не читает, — отказ строкой с лекарством, а не догадка.

    До правки нечитаемый корень (копия с другой машины: ``0700``, другой владелец)
    читался как «описи нет … прерванный снимок либо не тот каталог» — то есть как
    испорченный снимок, — а нечитаемая опись давала трассу ``PermissionError``.
    Права Linux на этом боксе не воспроизвести: отказ ОС подменён в двух местах, где
    его встретит восстановление.

    IN-302 (итерация 3): лекарство — одноразовый контейнер от root, а не голый ``chown``
    на хосте. Тот требует root у оператора не root, а на rootless Docker кладёт uid хоста
    ``10001``, который в контейнере не ``10001`` (subuid), и отказ повторяется.
    """
    uid, _name = _image_user()

    def cured(text: str) -> bool:
        return f"uid {uid}" in text and f"chown -R {uid}" in text and "--user root" in text

    (tmp_path / backup.INVENTORY_NAME).write_text(_inventory(cli.schema_head()), encoding="utf-8")
    real_access = os.access

    def no_entry(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
        if Path(path) == tmp_path:
            return False
        return real_access(path, mode, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(os, "access", no_entry)
        code = cli.main(["restore", "--from", str(tmp_path)])
    err = capsys.readouterr().err
    assert code == EX_CONFIG, err
    assert cured(err), f"корень снимка: {err}"

    real_read = Path.read_text

    def denied(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == backup.INVENTORY_NAME:
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", denied)
        try:
            code = cli.main(["restore", "--from", str(tmp_path)])
        except PermissionError as raised:
            pytest.fail(f"нечитаемая опись подняла трассу, а не отказ строкой: {raised!r}")
    err = capsys.readouterr().err
    assert code == EX_CONFIG, err
    assert cured(err), f"опись: {err}"


# ---------------------------------------------------------------------------
# Задача 3: КРУГ — снять → стереть → восстановить → ответ ASK ТОТ ЖЕ
# ---------------------------------------------------------------------------

#: Содержимое документа круга. Кириллица и перевод строки — чтобы побайтовое
#: сравнение не совпало случайно на ASCII-обрезке.
CIRCLE_DOCUMENT: Final = (
    "Договор подряда № 11-19. Приёмка второго этапа — по акту, байты обязаны вернуться.\n"
).encode()


@dataclass(frozen=True, slots=True)
class Circle:
    """Всё, что круг увидел на шести шагах. Узлы ниже утверждают по одному предмету.

    Круг исполняется ОДИН раз на модуль: шесть шагов — одна история, и каждый узел
    читает свою её часть. Пробы срывом поэтому краснят РАЗНЫЕ узлы одного прогона.
    """

    tenants: Tenants
    question: str
    client: uuid.UUID
    # (1) вопрос до снятия
    before: Answer
    corpus_before: str
    # (2′) снятие с чужим томом — отказ
    foreign_exit: int
    foreign_out: str
    foreign_inventory: bool
    # (2) снятие
    backup_exit: int
    backup_out: str
    # (3) стирание
    wiped_rows: int
    bytes_removed: int
    # (4) убедиться, что стёрто
    rows_after_wipe: dict[str, int]
    after_wipe: Answer
    corpus_after_wipe: str
    document_after_wipe: bytes | None
    # (5) восстановление
    restore_exit: int
    restore_out: str
    # (6) тот же вопрос
    after: Answer
    corpus_after: str
    # предметы узлов
    document_hash: str
    document_before: bytes
    document_after: bytes | None
    journals_before: tuple[int, int]
    journals_after: tuple[int, int]
    rows_before: dict[str, int]
    rows_after: dict[str, int]
    neighbour_before: dict[str, int]
    neighbour_after: dict[str, int]
    #: Роль сеанса, которым сняты три ответа. Владелец — суперпользователь, и ответ
    #: под ним сравнивал бы обход RLS, а не контур.
    session_roles: tuple[str, str, str]


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, parts.fragment))


def _migrate(url: str) -> None:
    cfg = Config(str(REPO / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "backend" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


def _rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Строки контура по каждой таблице уборки плюс строка реестра — КОНТРОЛЬ владельцем."""
    counts = {
        table: _count(
            conn,
            str(
                pgsql.SQL("select count(*) from {} where tenant_id = %s")
                .format(pgsql.Identifier(*table.split(".", 1)))
                .as_string(conn)
            ),
            tenant_id,
        )
        for table in loader.WIPE_ORDER
    }
    counts["app.tenant"] = _count(conn, "select count(*) from app.tenant where id = %s", tenant_id)
    return counts


def _journals(conn: psycopg.Connection[TupleRow]) -> tuple[int, int]:
    return (
        _count(conn, "select count(*) from app.action_log"),
        _count(conn, "select count(*) from audit.change_log"),
    )


def _read_document(root: Path, tenant_id: uuid.UUID, content_hash: str) -> bytes | None:
    path = root / path_for(tenant_id, content_hash)
    return path.read_bytes() if path.is_file() else None


def _as_app_role(patch: pytest.MonkeyPatch, url: str) -> None:
    """Пул продукта — на роль ПРИЛОЖЕНИЯ, и ставится заново перед каждым пулом.

    Повтор не перестраховка, а замер этого плана: ``corecrm seed`` в процессе
    теста переписывает ``CORECRM_DATABASE_URL`` на DSN владельца
    (``cli._cmd_seed_deals``), и первая редакция круга снимала «ответ ASK»
    суперпользователем — то есть мимо RLS. Предпосылка шага (4) это и поймала:
    после стирания контура ответ «под ним» нёс две ссылки соседа.
    """
    patch.setenv("CORECRM_DATABASE_URL", url)
    get_settings.cache_clear()


async def _ask_once(viewer: Viewer, *, question: str, client: uuid.UUID) -> tuple[Answer, str, str]:
    """Ответ контура, состояние корпуса карточки и роль сеанса — одной сессией продукта."""
    db = Database(min_size=1, max_size=2)
    await db.open()
    try:
        answer = await _answer(db, viewer, question=question, addresses=(client,))
        async with db.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
            state = await ask_store.corpus_state(uow, ClientId(client))
            cursor = await uow.execute("select current_user")
            row = await cursor.fetchone()
    finally:
        await db.close()
    assert row is not None
    return answer, str(state), str(row[0])


def _ask(viewer: Viewer, *, question: str, client: uuid.UUID) -> tuple[Answer, str, str]:
    return asyncio.run(
        _ask_once(viewer, question=question, client=client),
        loop_factory=asyncio.SelectorEventLoop,
    )


async def _attach_once(store: FileDocumentStore, actor: Actor, client: uuid.UUID) -> str:
    """Документ контура ПРОДУКТОВЫМ путём: стейджинг, перенос по хэшу, ``document.attach``."""
    digest = hashlib.sha256(CIRCLE_DOCUMENT).hexdigest()
    with store.staging() as temp:
        temp.write_bytes(CIRCLE_DOCUMENT)
        store.put(actor.tenant, temp, digest)
    db = Database(min_size=1, max_size=2)
    await db.open()
    try:
        await CommandBus(db, documents=store).execute(
            AttachDocument(
                client_id=ClientId(client),
                content_hash=digest,
                filename="договор-круга.txt",
                mime="text/plain",
                size_bytes=len(CIRCLE_DOCUMENT),
            ),
            actor,
            idempotency_key=str(uuid.uuid4()),
        )
    finally:
        await db.close()
    return digest


def _run_cli(argv: list[str]) -> tuple[int, str]:
    """Подкоманда точки входа с перехваченным выводом: его строки уходят в SUMMARY."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue() + err.getvalue()


@pytest.fixture(scope="module")
def circle(database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Circle]:
    """Шесть шагов круга в СОБСТВЕННОЙ одноразовой базе кластера сессии.

    База заводится здесь и сносится здесь же: шаг «стереть» и сброс всех таблиц при
    восстановлении физически не дотягиваются до базы, на которую смотрит
    ``TEST_DATABASE_URL``. Роль приложения — общая на кластер, и её пароль круг
    меняет (``D-11-08``): после прогона на контуре разработки его возвращают шагом 3
    раздела шумного соседа ``docs/RUNBOOK.md``.
    """
    name = f"corecrm_circle_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(pgsql.SQL("create database {}").format(pgsql.Identifier(name)))
    owner_url = _with_database(database_url, name)
    volume = tmp_path_factory.mktemp("documents-volume")
    snapshot = tmp_path_factory.mktemp("snapshot") / "corecrm"
    patch = pytest.MonkeyPatch()
    try:
        _migrate(owner_url)
        password = f"circle{uuid.uuid4().hex[:16]}"
        with psycopg.connect(owner_url, autocommit=True) as admin:
            set_role_password(admin, APP_ROLE, password)
        app_url = with_credentials(owner_url, APP_ROLE, password)
        patch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(volume))
        get_settings.cache_clear()

        assert _seed_command(owner_url, tmp_path_factory.mktemp("anchors") / "a.json") == 0
        with psycopg.connect(owner_url, autocommit=True) as owner:
            tenants = Tenants(
                # По выведенным идентификаторам, а не по слагу (D-12-04, узел C7).
                a=laid_tenant(owner, TEST_TENANT_ID),
                b=laid_tenant(owner, TEST_NEIGHBOUR_TENANT_ID),
            )
            wording = _shared_wording(owner, tenants)
            viewer_a = _viewer(owner, tenants.a)
            responsible = owner.execute(
                "select responsible_user_id from public.client where tenant_id = %s and id = %s",
                (tenants.a, wording.twin_a),
            ).fetchone()
        assert responsible is not None and responsible[0] is not None
        actor = Actor(
            kind="human",
            id=UserId(uuid.UUID(str(responsible[0]))),
            tenant=TenantId(tenants.a),
            capabilities=capabilities_of(Role.ADMIN),
        )
        store = FileDocumentStore(root=volume)
        _as_app_role(patch, app_url)
        digest = asyncio.run(
            _attach_once(store, actor, wording.twin_a), loop_factory=asyncio.SelectorEventLoop
        )

        # (1) вопрос ASK на клиенте с историей — текст ответа и набор span_id
        _as_app_role(patch, app_url)
        before, corpus_before, role_before = _ask(
            viewer_a, question=wording.question, client=wording.twin_a
        )
        with psycopg.connect(owner_url, autocommit=True) as owner:
            journals_before = _journals(owner)
            rows_before = _rows(owner, tenants.a)
            neighbour_before = _rows(owner, tenants.b)
        document_before = _read_document(volume, tenants.a, digest)
        assert document_before is not None

        # (2′) тот же снимок с ЧУЖИМ (пустым) томом — объявленный отказ, описи нет
        patch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(tmp_path_factory.mktemp("foreign")))
        get_settings.cache_clear()
        foreign = tmp_path_factory.mktemp("foreign-snapshot") / "corecrm"
        foreign_exit, foreign_out = _run_cli(
            ["--database-url", owner_url, "backup", "--out", str(foreign)]
        )
        foreign_inventory = (foreign / backup.INVENTORY_NAME).exists()
        patch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(volume))
        get_settings.cache_clear()

        # (2) снять — продуктовой подкомандой, ролью владельца
        backup_exit, backup_out = _run_cli(
            ["--database-url", owner_url, "backup", "--out", str(snapshot)]
        )

        # (3) стереть — существующий wipe_tenant ПЛЮС байты тенанта операцией порта
        # remove_tenant (план 12.1-07): каталог тенанта — одно поддерево, и вычитать
        # «общие с соседом» хэши больше не нужно — у соседа свой файл. Глагола
        # удаления контура в дереве ещё нет (D-11-27, план 12.1-10).
        wiped_rows = loader.wipe_tenant(owner_url, tenant_id=tenants.a)
        bytes_removed = store.remove_tenant(tenants.a)

        # (4) убедиться, что стёрто
        with psycopg.connect(owner_url, autocommit=True) as owner:
            rows_after_wipe = _rows(owner, tenants.a)
        _as_app_role(patch, app_url)
        after_wipe, corpus_after_wipe, role_after_wipe = _ask(
            viewer_a, question=wording.question, client=wording.twin_a
        )
        document_after_wipe = _read_document(volume, tenants.a, digest)

        # (5) восстановить
        restore_exit, restore_out = _run_cli(
            ["--database-url", owner_url, "restore", "--from", str(snapshot)]
        )

        # (6) тот же вопрос
        _as_app_role(patch, app_url)
        after, corpus_after, role_after = _ask(
            viewer_a, question=wording.question, client=wording.twin_a
        )
        with psycopg.connect(owner_url, autocommit=True) as owner:
            journals_after = _journals(owner)
            rows_after = _rows(owner, tenants.a)
            neighbour_after = _rows(owner, tenants.b)

        yield Circle(
            tenants=tenants,
            question=wording.question,
            client=wording.twin_a,
            before=before,
            corpus_before=corpus_before,
            foreign_exit=foreign_exit,
            foreign_out=foreign_out,
            foreign_inventory=foreign_inventory,
            backup_exit=backup_exit,
            backup_out=backup_out,
            wiped_rows=wiped_rows,
            bytes_removed=bytes_removed,
            rows_after_wipe=rows_after_wipe,
            after_wipe=after_wipe,
            corpus_after_wipe=corpus_after_wipe,
            document_after_wipe=document_after_wipe,
            restore_exit=restore_exit,
            restore_out=restore_out,
            after=after,
            corpus_after=corpus_after,
            document_hash=digest,
            document_before=document_before,
            document_after=_read_document(volume, tenants.a, digest),
            journals_before=journals_before,
            journals_after=journals_after,
            rows_before=rows_before,
            rows_after=rows_after,
            neighbour_before=neighbour_before,
            neighbour_after=neighbour_after,
            session_roles=(role_before, role_after_wipe, role_after),
        )
    finally:
        patch.undo()
        get_settings.cache_clear()
        with psycopg.connect(database_url, autocommit=True) as admin:
            admin.execute(
                pgsql.SQL("drop database if exists {} with (force)").format(pgsql.Identifier(name))
            )


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_runs_in_its_declared_order_and_its_preconditions_hold(circle: Circle) -> None:
    """Предпосылки шагов (1) и (4) — отдельными утверждениями.

    Без них круг зелен на пустом контуре: пустой ответ «совпадает» с пустым, а
    «стёрли» неотличимо от «стирать было нечего».
    """
    assert circle.session_roles == (APP_ROLE, APP_ROLE, APP_ROLE), (
        f"ответы ASK сняты не ролью приложения {circle.session_roles}: под владельцем RLS"
        " не действует, и круг сравнивал бы весь кластер"
    )
    assert circle.before.refs and circle.before.texts, (
        f"(1) ответ до снятия пуст ({len(circle.before.refs)} ссылок): круг сравнивал бы"
        " пустоту с пустотой"
    )
    assert circle.corpus_before == "ready", circle.corpus_before
    assert any(circle.question in text for text in circle.before.texts), circle.question
    assert circle.backup_exit == 0, "(2) backup вернул не 0"
    assert circle.wiped_rows > 0, "(3) wipe_tenant удалил 0 строк — «стирать было нечего»"
    assert circle.bytes_removed >= 1, "(3) байты тенанта не сняты — круг не проверил бы том"
    assert sum(circle.rows_after_wipe.values()) == 0, {
        table: rows for table, rows in circle.rows_after_wipe.items() if rows
    }
    assert not circle.after_wipe.refs and not circle.after_wipe.texts, (
        f"(4) после стирания ASK всё ещё отвечает: {len(circle.after_wipe.refs)} ссылок"
    )
    assert circle.corpus_after_wipe != "ready", circle.corpus_after_wipe
    assert circle.document_after_wipe is None, "(4) байты документа пережили стирание"
    assert circle.restore_exit == 0, "(5) restore вернул не 0"


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_backup_refuses_a_foreign_documents_volume(circle: Circle) -> None:
    """(2′) Снимок с томом, где нет НИ ОДНОГО файла из тех, на которые ссылается база, — отказ.

    Чужой том выглядит как пустой и снимается без единой ошибки: так и вышло у
    первой редакции обёртки на контуре разработки. Код 78 и опись не написана.
    """
    assert circle.foreign_exit == EX_CONFIG, circle.foreign_out
    assert not circle.foreign_inventory, "отказ оставил опись: каталог выглядел бы снимком"
    assert "том байтов не тот" in circle.foreign_out, circle.foreign_out


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_backup_counts_call_recordings_on_their_own_line(circle: Circle) -> None:
    """Записи звонков — отдельной строкой, а не в сверке «чужой том» (план ``12.1-07``).

    Сидовый звонок несёт адрес записи без байтов (``seed/loader.py``, «БАЙТОВ
    ЗАПИСИ СИД НЕ КЛАДЁТ»). Войди записи в сверку — контур с одними звонками дал
    бы «ни одного из N файлов нет» и ложный отказ ``documents-foreign``. Предпосылка
    узла — в базе круга есть адреса записей и нет их байтов, и снятие при этом
    прошло.
    """
    found = re.search(
        r"backup: записи звонков — адресов в базе (\d+), байты в томе у (\d+)", circle.backup_out
    )
    assert found is not None, circle.backup_out
    addresses, present = int(found.group(1)), int(found.group(2))
    assert addresses > 0, "предпосылка: в базе круга нет ни одного адреса записи"
    assert present == 0, f"сид положил байты записей ({present}) — предпосылка узла другая"
    assert circle.backup_exit == 0, circle.backup_out
    assert "app.document и app.import_batch" in circle.foreign_out, circle.foreign_out


def test_the_foreign_volume_check_looks_for_the_tenant_and_the_hash_together() -> None:
    """Сверка «чужой том» ищет ПАРУ (тенант, хэш) — путь правила адреса.

    Три обстановки одного хэша: файл в каталоге своего тенанта — найден; файл
    только в каталоге соседа — не найден; файл в старой раскладке (до
    ``12.1-07``, без тенанта) — не найден. Сверка по одному хэшу нашла бы во всех
    трёх.
    """
    content_hash = "ab" * 32
    own = uuid.UUID("7a000000-0000-4000-8000-00000000007a")
    neighbour = uuid.UUID("7b000000-0000-4000-8000-00000000007b")
    pair = [(str(own), content_hash)]

    assert cli._absent_from(pair, {path_for(own, content_hash).as_posix()}) == []
    assert cli._absent_from(pair, {path_for(neighbour, content_hash).as_posix()}) == pair
    legacy = f"{content_hash[:2]}/{content_hash[2:4]}/{content_hash}"
    assert cli._absent_from(pair, {legacy}) == pair


def _backup_over(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    database_url: str,
    referenced: tuple[tuple[str, str, str], ...],
    files: dict[str, bytes],
) -> tuple[int, str, Path]:
    """``backup`` над томом ``files`` при ссылках базы ``referenced`` — исход, вывод, каталог.

    Снятие базы подменено ответом «ссылки такие-то» (предмет узлов — сверка тома, а не
    ``COPY``); соединение с базой настоящее и только на чтение.
    """
    root = tmp_path / "documents"
    for relative, data in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(data)
    root.mkdir(parents=True, exist_ok=True)

    def database(_conn: Any, target: Path, _subject: Any) -> Any:
        (target / backup.DATABASE_DIR).mkdir(parents=True)
        return cli.schema_head(), (), (), referenced, ()

    monkeypatch.setattr(cli, "_snapshot_database", database)
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    out = tmp_path / "snapshot"
    try:
        code, text = _run_cli(["--database-url", database_url, "backup", "--out", str(out)])
    finally:
        get_settings.cache_clear()
    return code, text, out


#: Пары контуров и хэшей узлов D-12.1-14: документ контура A, импорт контура B.
_OLD_A: Final = uuid.UUID("7c000000-0000-4000-8000-00000000007c")
_OLD_B: Final = uuid.UUID("7d000000-0000-4000-8000-00000000007d")
_OLD_ONE: Final = "c1" * 32
_OLD_TWO: Final = "d2" * 32
_OLD_REFERENCED: Final = (("document", str(_OLD_A), _OLD_ONE), ("import", str(_OLD_B), _OLD_TWO))


def _old(digest: str) -> str:
    return f"{digest[:2]}/{digest[2:4]}/{digest}"


def test_backup_on_an_old_layout_volume_names_the_relayout_step_not_a_foreign_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, migrated_db: str
) -> None:
    """``D-12.1-14``: том до переноса — тот же том, и совет обязан быть «перенесите», а не «не тот».

    Все файлы документов и импорта лежат по ``ab/cd/<хэш>`` (раскладка до ``12.1-07``): отказ
    кодом 78 называет ``bin/corecrm storage relayout`` и не говорит «смонтирован не том
    поставки». Том, где нет ни одного из файлов ни в одной раскладке, — по-прежнему «не тот».
    """
    old = {_old(_OLD_ONE): b"one", _old(_OLD_TWO): b"two"}
    code, text, out = _backup_over(monkeypatch, tmp_path / "old", migrated_db, _OLD_REFERENCED, old)
    assert code == EX_CONFIG, text
    assert "bin/corecrm storage relayout" in text, text
    assert "не тот" not in text and "не том поставки" not in text, text
    assert not (out / backup.INVENTORY_NAME).exists(), "отказ оставил опись"

    code, text, out = _backup_over(
        monkeypatch, tmp_path / "foreign", migrated_db, _OLD_REFERENCED, {}
    )
    assert code == EX_CONFIG, text
    assert "том байтов не тот" in text and "storage relayout" not in text, text


def test_backup_names_the_old_layout_part_of_a_half_moved_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, migrated_db: str
) -> None:
    """Том наполовину перенесён (обрыв переноса): снимок снят, а строка о недостающих файлах
    говорит, сколько из них лежит по-старому, и называет шаг переноса."""
    half = {path_for(_OLD_A, _OLD_ONE).as_posix(): b"one", _old(_OLD_TWO): b"two"}
    code, text, out = _backup_over(monkeypatch, tmp_path, migrated_db, _OLD_REFERENCED, half)
    assert code == 0, text
    assert (out / backup.INVENTORY_NAME).exists(), text
    line = next((row for row in text.splitlines() if "нет байтов в томе" in row), "")
    assert "у 1 из 2" in line, text
    assert "старой раскладке 1" in line and "bin/corecrm storage relayout" in line, line


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_returns_the_same_ask_answer_with_the_same_span_ids(circle: Circle) -> None:
    """(6) Тот же вопрос — тот же ответ: И набор ``span_id``, И тексты.

    Текст может совпасть случайно на коротком ответе; совпавший набор адресов — это
    утверждение о том, что вернулись те же фрагменты. Поэтому ссылки — первыми.
    """
    assert circle.before.refs, "предпосылка (1): ответ до снятия пуст"
    lost = sorted(circle.before.refs - circle.after.refs)
    foreign = sorted(circle.after.refs - circle.before.refs)
    assert not lost and not foreign, (
        f"набор span_id после восстановления другой: пропало {len(lost)} {lost[:3]},"
        f" появилось {len(foreign)} {foreign[:3]}"
    )
    assert circle.after.texts == circle.before.texts, "тексты ответа после восстановления другие"
    assert circle.corpus_after == "ready", circle.corpus_after


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_returns_the_document_bytes_byte_for_byte(circle: Circle) -> None:
    """Документ вернулся БАЙТАМИ по адресу из хэша, а не только строкой ``app.document``.

    Без этого узла «восстановили» зелено у бэкапа, снявшего одну базу.
    """
    assert circle.document_after is not None, (
        f"по адресу {path_for(circle.tenants.a, circle.document_hash)} после восстановления"
        " файла нет:"
        " строка документа вернулась, а байты — нет"
    )
    assert circle.document_after == circle.document_before, "байты документа не совпали"
    assert hashlib.sha256(circle.document_after).hexdigest() == circle.document_hash


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_returns_the_journals_to_the_exact_counts(circle: Circle) -> None:
    """Журналы вернулись ТОЧНЫМИ числами — та самая разность с ``WIPE_ORDER``."""
    assert all(count > 0 for count in circle.journals_before), (
        f"журналы до стирания пусты {circle.journals_before}: узел сравнивал бы ноль с нулём"
    )
    assert circle.journals_after == circle.journals_before, (
        f"(app.action_log, audit.change_log): было {circle.journals_before},"
        f" после восстановления {circle.journals_after}"
    )


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_returns_the_erased_rows_of_the_contour(circle: Circle) -> None:
    """Всё, что стёр ``wipe_tenant``, вернулось — по каждой таблице уборки точным числом."""
    assert sum(circle.rows_before.values()) == circle.wiped_rows, (
        f"строк контура до стирания {sum(circle.rows_before.values())}, а wipe_tenant"
        f" удалил {circle.wiped_rows}: прибор считает не то, что стирается"
    )
    differ = {
        table: (circle.rows_before[table], circle.rows_after[table])
        for table in circle.rows_before
        if circle.rows_before[table] != circle.rows_after[table]
    }
    assert not differ, f"строки контура не вернулись (было, стало): {differ}"


@pytest.mark.slow
@pytest.mark.db
def test_the_circle_leaves_the_neighbour_unchanged(circle: Circle) -> None:
    """Второй контур пережил круг БЕЗ изменений — счёт строк до и после равен."""
    assert sum(circle.neighbour_before.values()) > 0, "соседа нет — проверять нечего"
    differ = {
        table: (circle.neighbour_before[table], circle.neighbour_after[table])
        for table in circle.neighbour_before
        if circle.neighbour_before[table] != circle.neighbour_after[table]
    }
    assert not differ, f"восстановление задело соседа (было, стало): {differ}"
