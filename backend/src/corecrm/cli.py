"""Точка входа: ``corecrm migrate | version | preflight | seed | ingest``
``| tgingest | tgsend | relay | sweep | importparse | channel | mailseed | agent``
``| docparse | transcribe``
``| ari | serve | mcp | agent-eval | pipeline | tenant | backup | restore | storage | weights``.

`argparse`, а не Typer: ради двадцати подкоманд заводить зависимость незачем, а
любая зависимость в поставляемом продукте — это ещё одна лицензия, которую
придётся объяснять.

``agent-eval``, ``channel``, ``mailseed``, ``pipeline`` и ``tenant`` — подкоманды со
СВОИМИ вложенными глаголами, и вложенность здесь не украшение: выгрузка кейсов
оценочного набора — первая из семьи операций над ним (следом придут «слить в файл» и
«разметить»), ``channel set``/``channel list`` и ``mailseed append``/``mailseed list`` —
по две операции над одним предметом, ``pipeline init`` — первая операция над воронкой, у
которой их будет больше одной, а у контура вторая уже пришла: ``tenant create`` заводит его,
``tenant configure`` применяет к нему файл слоя заказчика (план ``12-15``). Плоские имена
(``agent-eval-export``, ``channel-set``, ``tenant-create``) пришлось бы переименовывать в
день появления второй или третьей.

``backup`` и ``restore`` — глаголы ВЕРХНЕГО уровня, а не вложенные у ``tenant``, хотя
прежняя редакция абзаца выше обещала их контуру (план ``11-19``). Предмет снимка — вся
установка, все контуры разом: восстановление одного заказчика из общего снимка
отвергнуто (``11-CONTEXT § Deferred``: это довод В ПОЛЬЗУ базы-на-тенанта), и
``tenant backup`` читался бы как обещание, которого продукт не держит.

``storage`` — тоже глагол ВЕРХНЕГО уровня и по тому же доводу: ``storage relayout`` (план
``12.1-08``) переносит раскладку тома байтов ВСЕЙ установки — шаг процедуры обновления между
``migrate`` и ``up`` и шаг отката до ``downgrade``. Вложенный — по доводу ``pipeline init``:
``relayout`` — первая операция над томом байтов, и плоское имя пришлось бы переименовывать в
день появления второй.

``weights`` (план ``12.1-20``, критерий 7 § Phase 12.1) — состав весов поставки, вложенными
``check`` (наличие и размер; его зовёт ``bin/corecrm up`` перед подъёмом) и ``verify`` (sha256 —
шаг установки). Манифест — раздел ``[weights.*]`` профиля железа; в базу глагол не ходит.

Модуль объявлен в ``exhaustive_ignores`` контракта слоёв: точка входа по
определению видит все слои, и уровня в стопке у неё нет.

**Тяжёлые модули сида импортируются внутри обработчика подкоманды, а не сверху.**
``corecrm.seed.generator`` и ``corecrm.seed.loader`` тянут ``faker`` и ``psycopg``,
которые в поставляемой экстре есть, а в процессе ``corecrm serve`` не нужны ни
разу. Сверху импортируется только ``corecrm.seed.profiles`` — он на одной stdlib
и держит умолчания, которые обязаны попасть в саму справку по команде: параметр,
чьё умолчание не видно в ``--help``, воспроизводимым не является.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import hashlib
import json
import os
import secrets
import signal
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, Final

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

import corecrm
from corecrm import delivery, preflight
from corecrm.app import weights
from corecrm.app.commands.tenant_create import CONTOUR_NAME_MAX
from corecrm.app.commands.tenant_set_legal_class import LAW_CHANNELS, LEGAL_CLASS_NAMES
from corecrm.app.deals.stages import DEFAULT_PIPELINE_NAME, DEFAULT_STAGE_NAMES
from corecrm.app.failures import (
    DB_REFUSED,
    MAIL_LOGIN_REFUSED,
    PBX_PASSWORD_MISSING,
    PBX_RECORDING_ONE_TRACK,
    PBX_RECORDING_REFUSED,
    PBX_RECORDING_UNREACHABLE,
    PBX_RECORDING_UNVERIFIED,
    PBX_UNREACHABLE,
    SUBJECT_MISSING,
    UNEXPECTED,
    AgentAccountMissing,
    Failure,
    TenantSession,
    classify,
    journal_failure,
)
from corecrm.app.layer import layer_identity, layer_registry
from corecrm.app.mail.ingest import EventOrigin
from corecrm.app.messenger import outbound
from corecrm.app.messenger.channels import CHANNELS, channel_of
from corecrm.app.messenger.session import SESSION_WINDOW
from corecrm.app.messenger.stub import ChannelStubReason, emit_channel_stub, stub_reasons
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.logging import get_logger, libraries_routed
from corecrm.preflight import read_build_profile
from corecrm.seed.profiles import DEFAULT_MASTER_SEED, DEFAULT_PROFILE, PROFILES
from corecrm.settings import get_settings

__all__ = [
    "ACTIVITY_WARNING",
    "TG_RETENTION_NOTICE",
    "ActivityReport",
    "build_parser",
    "main",
    "migrations_path",
    "schema_head",
    "schema_revision",
    "seed_agent_activity",
]

log = get_logger("corecrm.cli")

if TYPE_CHECKING:
    from corecrm.adapters.ari_client import AriCredentials
    from corecrm.adapters.db.uow import Database
    from corecrm.adapters.imap_client import MailSession
    from corecrm.app.agent.loop import AgentDeps
    from corecrm.app.mail.noise import NoiseRule
    from corecrm.app.ports import UnitOfWork
    from corecrm.app.queries.agent_metrics import AgentMetrics, DigestRecipient, MetricsWindow


def migrations_path() -> Path:
    """Каталог ревизий Alembic — из резолвера поставки (колесо | дерево | переменная).

    Путь от ``__file__`` здесь не вычисляется: из ``site-packages`` он вёл в никуда,
    и колесо не умело ``migrate`` (план ``12-04``). Один дом — ``corecrm.delivery``.
    """
    return delivery.migrations_dir()


def _with_psycopg_driver(url: str) -> str:
    for prefix in ("postgresql+", "postgres+"):
        if url.startswith(prefix):
            return url
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def _resolve_database_url(explicit: str | None) -> str:
    url = (explicit or "").strip() or get_settings().database_url.strip()
    if not url:
        raise SystemExit("DSN не задан: передайте --database-url или задайте CORECRM_DATABASE_URL.")
    return url


#: Логгер alembic: строки «Running upgrade …» уровня INFO (уровень задаёт ``alembic.ini``).
_ALEMBIC_LOGGER: Final = "alembic"


def _alembic_config(database_url: str) -> Config:
    """Конфиг alembic образа на ``database_url``.

    **Журнал — чей процесс, того и настройка (``D-12.1-06``).** ``migrations/env.py`` зовёт
    ``fileConfig`` из ``alembic.ini``, пока атрибут ``configure_logger`` не выключит её. Когда
    корень stdlib уже ведёт записи библиотек в журнал процесса (одноразовый глагол под журналом
    запуска — ``restore`` в пустую базу, ``migrate`` из ``bin/corecrm up``), настройка
    выключается, а логгеру alembic ставится уровень INFO из того же ``alembic.ini``: строки
    «Running upgrade …» уходят в файл журнала событием ``library.log``, экран оператора — только
    строки поставки. Сервис ``migrate`` (журнал в stderr, читают ``docker compose logs``) —
    как прежде.
    """
    cfg = Config(str(delivery.alembic_ini()))
    cfg.set_main_option("script_location", str(migrations_path()))
    cfg.set_main_option("sqlalchemy.url", database_url)
    if libraries_routed():
        import logging

        cfg.attributes["configure_logger"] = False
        logging.getLogger(_ALEMBIC_LOGGER).setLevel(logging.INFO)
    return cfg


def schema_head() -> str:
    """Ревизия, на которую рассчитан этот код (``head`` из каталога ревизий)."""
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_path()))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"ожидалась ровно одна голова ревизий, найдено: {heads}")
    return heads[0]


def schema_revision(database_url: str) -> str | None:
    """Ревизия, на которой стоит БД. ``None`` — миграции никогда не применялись."""
    engine = sa.create_engine(_with_psycopg_driver(database_url), poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_heads()
    finally:
        engine.dispose()
    if not current:
        return None
    if len(current) != 1:
        raise RuntimeError(f"в БД несколько голов ревизий: {current}")
    return current[0]


def _cmd_migrate(args: argparse.Namespace) -> int:
    database_url = _resolve_database_url(args.database_url)
    head = schema_head()

    if args.check:
        current = schema_revision(database_url)
        if current == head:
            log.info("migrate.check.ok", schema_version=current)
            return 0
        log.error("migrate.check.behind", schema_version=current, expected=head)
        return 1

    command.upgrade(_alembic_config(database_url), "head")
    log.info("migrate.applied", schema_version=schema_revision(database_url))
    return 0


def _cmd_version(args: argparse.Namespace) -> int:
    schema: str | None
    try:
        schema = schema_revision(_resolve_database_url(args.database_url))
    except SystemExit:
        schema = None
    except Exception as exc:  # версия не обязана требовать живой БД
        log.warning("version.schema.unavailable", error=str(exc))
        schema = None
    profile = read_build_profile()
    # Установленный слой заказчика (план 12-11, UI-SPEC § Достройка D): имя
    # дистрибутива и версия либо `null` — команда говорит «слоя нет», а не молчит.
    # Это поверхность оператора, а не экрана: анонимная /api/system/version слоя не
    # называет. Чтение — через единственный вход реестров слоя: процесс `corecrm
    # version` шины не трогает, и прямое чтение словаря увидело бы пустоту. Слой,
    # нарушивший контракт, роняет и эту команду — отказ старта общий для процессов.
    identity = layer_identity()
    log.info(
        "version",
        # Из дома, атрибутом во время вызова (план 12-04): та же строка, что в
        # ответе /api/system/version и в метаданных колеса.
        app_version=corecrm.__version__,
        schema_version=schema,
        schema_head=schema_head(),
        build_profile=profile.name,
        layer=None if identity is None else {"name": identity.name, "version": identity.version},
    )
    return 0


#: Что печатается вместо аргумента, который на путь не похож (`T-07-18-01`).
_NOT_A_PATH: Final = "<не похоже на путь>"


def _shown_path(value: str | None) -> str:
    """Эхо аргумента-ПУТИ, безопасное для лога: значение секрета не печатается.

    **Зачем правило вообще есть.** Аргумент назван `--token-file` ровно затем,
    чтобы значение секрета не приезжало командной строкой. Администратор всё
    равно однажды наберёт туда ЗНАЧЕНИЕ — это та самая ошибка, ради
    невозможности которой аргумент так и назван, — и дальше решает не парсер, а
    текст отказа: в поставке глаголы запускаются `bin/corecrm`, то есть внутри
    `docker compose run`, и stdout/stderr уезжают в `docker compose logs` и в
    файл лога демона, где живут дольше, чем история шелла. CWE-532.

    **Признак — «абсолютный путь», и он выведен, а не выбран.** Документированная
    форма аргумента — абсолютный путь внутри контура
    (`/run/secrets/telegram_token`); значение токена Bot API имеет форму
    `<id>:<секрет>` и абсолютным путём не является ни на одной платформе
    (`ntpath` считает диском только двоеточие ВТОРЫМ символом, а id бота — восемь
    цифр и больше). `os.path.isabs` спрашивает ровно это и работает на обеих
    платформах — на Windows ещё и про `E:\…`, чтобы узлы дерева разработчика
    не читались как «не похоже на путь».

    **Относительный путь эхом не возвращается, и это цена, названная вслух.**
    Человек, набравший `secrets/token`, увидит `<не похоже на путь>` вместо
    своей опечатки. Обмен сознательный: отличить относительный путь от строки,
    которая просто не содержит `/`, нечем, а цена ошибки в другую сторону —
    секрет в логе контура.

    **Дом правила ОДИН.** Второе выражение того же различения разошлось бы с
    этим молча — ровно так, как разъехался аргумент правила заглушки (`D48`).
    """
    if not value:
        return _NOT_A_PATH
    return value if os.path.isabs(value) else _NOT_A_PATH


def _say(line: str) -> None:
    """Напечатать строку, что бы ни было выставлено кодовой страницей консоли.

    Голый ``print`` кириллицы падает ``UnicodeEncodeError`` на консоли Windows с
    однобайтовой кодовой страницей без русского (например cp437). Для гейта,
    который стоит ПЕРЕД сервером, это означало бы отказ контура по причине
    «не смог напечатать, почему отказывает» — худший из возможных режимов.
    В поставке (Linux, UTF-8) ветка не срабатывает ни разу.
    """
    try:
        print(line)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(line.encode("utf-8", "replace") + b"\n")
        sys.stdout.flush()


def _say_err(line: str) -> None:
    """Строка в stderr — с той же оговоркой про кодовую страницу, что ``_say``.

    stderr, а не stdout: отказ конфигурации (EX_CONFIG) читают из потока
    ошибок — и человек в ``docker compose logs``, и обвязка, которая по нему
    решает, перезапускать ли процесс.
    """
    try:
        print(line, file=sys.stderr)
    except UnicodeEncodeError:
        sys.stderr.buffer.write(line.encode("utf-8", "replace") + b"\n")
        sys.stderr.flush()


# ---------------------------------------------------------------------------
# Журнал одноразового запуска (критерий 23 § Phase 12.1, `D-12-24`, план 12.1-01)
# ---------------------------------------------------------------------------

#: Каталог журнала одноразовых запусков ВНУТРИ контейнера. Ставит его только обёртка
#: (`bin/corecrm`, у каждого одноразового `dc run`); у сервисов compose переменной нет, и они
#: пишут журнал в stderr, как прежде.
RUN_JOURNAL_DIR_ENV: Final = "CORECRM_RUN_JOURNAL_DIR"

#: Тот же каталог, как его видит оператор НА ХОСТЕ: процесс в контейнере путь хоста знать не
#: может, и обёртка подаёт его переменной (образец — `CORECRM_CONFIGURE_SHOWN_PATH`).
RUN_JOURNAL_SHOWN_ENV: Final = "CORECRM_RUN_JOURNAL_SHOWN"

#: Последняя строка экрана при коде ≠ 0: где лежит журнал этого запуска.
RUN_JOURNAL_DETAILS: Final = "подробности: {path}"

#: Глагол упал исключением — строка поставки вместо трейсбэка; трейсбэк — в файле.
RUN_JOURNAL_FAILED: Final = "{verb}: команда прервана — причина в журнале запуска"

#: Глагол упал недоступной базой (`OperationalError` драйвера или SQLAlchemy).
RUN_JOURNAL_DATABASE_DOWN: Final = "{verb}: база недоступна — команда не выполнена"

#: Каталог журнала не открыть: журнал идёт на экран, глагол исполняется.
RUN_JOURNAL_UNWRITABLE: Final = (
    "журнал запуска не открыт: каталог {path} недоступен на запись — журнал идёт на экран"
)


def _cause(failure: BaseException) -> str:
    """Причина отказа для поля ``cause`` строки ``*.refused`` журнала запуска (``D-12.1-04``).

    Имя класса и текст исключения — и его причины (``__cause__``), если она есть: обёртка
    продукта (``MailSeedUnavailable``, ``InventoryError``) несёт свою строку, а текст библиотеки
    или ОС — у причины. На экран это не идёт никогда: экран — строка поставки.
    """
    from corecrm.app.operator_text import echoed

    parts = [f"{type(failure).__name__}: {failure}"]
    if failure.__cause__ is not None:
        parts.append(f"{type(failure.__cause__).__name__}: {failure.__cause__}")
    return echoed(" <- ".join(parts))


def _verb_of(args: argparse.Namespace) -> str:
    """Глагол запуска словами: ``tenant create``, ``backup``, ``channel list``.

    Подглагол парсер кладёт в ``<глагол>_command`` (``channel_command``, ``tenant_command``…).
    """
    command = str(args.command)
    sub = getattr(args, f"{command.replace('-', '_')}_command", None)
    return f"{command} {sub}" if sub else command


def _database_down(failure: BaseException) -> bool:
    """База недоступна: ``OperationalError`` драйвера (и ``PoolTimeout``) или SQLAlchemy."""
    import psycopg

    return isinstance(failure, (psycopg.OperationalError, sa.exc.OperationalError))


def _run_journaled(args: argparse.Namespace, directory: Path) -> int:
    """Одноразовый запуск: журнал — файл каталога, на экране — строки поставки.

    Порядок: файл открыт и журнал перенастроен ДО диспетчера (логгеры модулей ещё не писали);
    глагол исполняется; его исключение — строка поставки и строка журнала ``run.failed`` с
    трейсбэком полем, а не трейсбэк на экране; ``SystemExit`` со строкой — его строка; при коде
    ≠ 0 последней строкой экрана — :data:`RUN_JOURNAL_DETAILS`. Аргументы командной строки в
    журнал не пишутся: у ``tenant create`` среди них бывает пароль.

    Каталог не открыть — строка :data:`RUN_JOURNAL_UNWRITABLE`, журнал остаётся в stderr, глагол
    исполняется: отказ журнала не повод не выполнить операцию, но и молчать о нём нельзя.
    """
    from corecrm.app.operator_text import echoed
    from corecrm.logging import configure_logging, open_run_journal

    verb = _verb_of(args)
    shown_dir = os.environ.get(RUN_JOURNAL_SHOWN_ENV, "").strip()
    try:
        path, removed = open_run_journal(directory, verb, now=datetime.now(UTC))
    except OSError as cannot:
        _say_err(RUN_JOURNAL_UNWRITABLE.format(path=echoed(shown_dir or str(directory))))
        configure_logging(force=True, libraries=True)
        log.warning("run.journal.unwritable", command=verb, cause=echoed(str(cannot)))
        unjournaled: int = args.func(args)
        return unjournaled
    configure_logging(journal=path, force=True)
    shown = f"{shown_dir.rstrip('/')}/{path.name}" if shown_dir else str(path)
    # Путь этого файла, как его видит оператор, — глаголу, который печатает перечень в журнал и
    # называет, где его искать (`storage relayout`: сироты). Только чтение, только этот запуск.
    args.run_journal_shown = shown
    log.info("run.started", command=verb, removed_by_keep_days=removed)
    try:
        code = int(args.func(args))
    except SystemExit as stop:
        if isinstance(stop.code, str):
            _say_err(stop.code)
            code = 1
        else:
            code = int(stop.code or 0)
    except Exception as failure:
        down = _database_down(failure)
        log.error(
            "run.failed",
            command=verb,
            cause=echoed(f"{type(failure).__name__}: {failure}"),
            exc_info=failure,
        )
        line = RUN_JOURNAL_DATABASE_DOWN if down else RUN_JOURNAL_FAILED
        _say_err(line.format(verb=verb))
        code = _EX_CONFIG if down else 1
    log.info("run.finished", command=verb, code=code)
    if code != 0:
        _say_err(RUN_JOURNAL_DETAILS.format(path=echoed(shown)))
    return code


def _cmd_preflight(args: argparse.Namespace) -> int:
    """Что известно о машине до того, как что-либо поднялось.

    Профиль сборки (OPS-02) и гейт по железу (OPS-07) — одна команда, а не две:
    администратор не должен искать, где ещё посмотреть, почему контур не встал.

    Печатается ДВАЖДЫ и намеренно: таблицей в stdout — чтобы человек прочитал её
    в `docker compose logs`, и структурными событиями в stderr — чтобы их нашёл
    сборщик логов. Событие остаётся ключом (PLAT-05), человеческая строка едет
    значением поля, а не склеенным именем события.

    Код возврата ≠0, если провалилась хотя бы одна fatal-проверка. Команда стоит
    в `deploy/entrypoint.sh` ДО uvicorn, поэтому ненулевой код останавливает
    контейнер, и compose это показывает.
    """
    profile = read_build_profile()
    _say(profile.banner)

    build_fields = {
        "build_profile": profile.name,
        "forced": profile.forced,
        "reason": profile.reason,
        "flags_source": profile.flags_source,
        "banner": profile.banner,
    }
    if profile.degraded:
        # Уровень warning обязателен: молчаливая деградация до avx2 — это
        # T-01-05-01 (Repudiation), и закрывается она именно тем, что профиль
        # виден и назван вместе с причиной.
        log.warning("preflight.build_profile.degraded", **build_fields)
    else:
        log.info("preflight.build_profile", **build_fields)

    try:
        checks = preflight.run(args.profile)
    except OSError as exc:
        # Профиля железа нет — это НЕ повод молча стартовать. Отсутствие порога
        # означает, что проверять не с чем, а не что проверка пройдена.
        _say(f"preflight: профиль железа не прочитан: {exc}")
        log.error("preflight.profile.unreadable", path=str(args.profile or ""), error=str(exc))
        return 78  # EX_CONFIG — та же конвенция, что в deploy/entrypoint.sh

    width = max(len(check.name) for check in checks)
    for check in checks:
        mark = "ok  " if check.ok else ("FATAL" if check.fatal else "warn")
        _say(f"preflight: {check.name.ljust(width)}  [{mark.strip()}]  {check.detail}")
        fields = {"check": check.name, "ok": check.ok, "detail": check.detail}
        if check.blocking:
            log.error("preflight.check.failed", **fields)
        elif not check.ok:
            log.warning("preflight.check.degraded", **fields)
        else:
            log.info("preflight.check.ok", **fields)

    blocking = [check for check in checks if check.blocking]
    if blocking:
        names = ", ".join(check.name for check in blocking)
        _say(f"preflight: контур НЕ поднимается: провалены обязательные проверки: {names}")
        log.error("preflight.refused", failed=names)
        return 1
    return 0


#: Манифест якорей по явному ``--out-manifest`` положить некуда — отказ ДО загрузки набора
#: (``D-12.1-12``): после загрузки контур уже лёг, а оператор увидел бы только трассировку.
SEED_MANIFEST_UNWRITABLE: Final = (
    "seed: манифест якорей не записать в {path} — каталог не на запись; набор не загружен."
    " Укажите --out-manifest в каталоге, куда процесс может писать (HOME или /tmp)"
)

#: Рабочий каталог не на запись — манифест лёг в ``HOME`` или во временный каталог
#: (``D-12.1-12``): в образе рабочий каталог ``/app/backend`` — код за root (план ``12.1-05``).
SEED_MANIFEST_ELSEWHERE: Final = (
    "seed: рабочий каталог {cwd} не на запись — манифест якорей положен в {path}"
)


def _writable(path: Path) -> bool:
    """Ляжет ли файл ``path``: каталог заводится, пробный файл пишется и снимается."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        probe = path.parent / f".{path.name}.probe-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return False
    return True


def _anchors_manifest_target(explicit: str | None, profile: str) -> tuple[Path | None, bool]:
    """Куда положить манифест якорей — ДО загрузки набора (``D-12.1-12``).

    Явный ``--out-manifest`` — только он, и ``None``, если туда не записать (отказ до
    загрузки). Умолчание — ``artifacts/anchors.<профиль>.json`` рабочего каталога (дерево
    разработчика), а если там не записать — ``~/artifacts/``, затем временный каталог
    (``docker compose run --rm migrate corecrm seed`` без ``-w``: рабочий каталог образа —
    код за root). Второй элемент — «положен не в рабочий каталог»: вывод это называет.
    """
    import tempfile

    if explicit:
        path = Path(explicit).expanduser()
        return (path if _writable(path) else None), False
    name = f"anchors.{profile}.json"
    candidates = (
        Path("artifacts") / name,
        Path.home() / "artifacts" / name,
        Path(tempfile.gettempdir()) / "corecrm-artifacts" / name,
    )
    for index, path in enumerate(candidates):
        if _writable(path):
            return path, index > 0
    return None, True


def _cmd_seed(args: argparse.Namespace) -> int:
    """Создать синтетический контур и выпустить манифест якорей (DATA-01, DATA-02).

    Все четыре параметра имеют детерминированные значения по умолчанию,
    зафиксированные в ``corecrm.seed.profiles``: «прогнали дважды и получили одно
    и то же» обязано быть свойством команды без аргументов, а не награды за
    правильно набранную строку.

    **``--agent-activity`` уводит в ДРУГУЮ работу целиком, и это не ветка внутри
    сида.** Он не генерирует набор, ничего не убирает и манифеста не выпускает —
    он дописывает активность агента в УЖЕ засеянный контур. Общая подкоманда у
    них потому, что предмет один («наполнить контур синтетикой»), а флаг —
    потому, что перепутать их нельзя: обычный сид сносит тенант целиком, и
    случайный запуск его вместо инструмента стёр бы очередь, которую человек
    разбирает.
    """
    if args.agent_activity:
        return _cmd_seed_agent_activity(args)

    from corecrm.seed import anchors, generator, loader, profiles, rng

    profile = profiles.profile_named(args.profile)
    reference_now = (
        profiles.DEFAULT_REFERENCE_NOW
        if args.reference_now is None
        else _parse_reference_now(args.reference_now)
    )
    database_url = _resolve_database_url(args.database_url)

    dataset = generator.build(
        profile=profile, master_seed=args.master_seed, reference_now=reference_now
    )
    # Манифест якорей выпускается ТОЛЬКО для основного тенанта, и для соседа он
    # не выпускается намеренно. Манифест — вход полосы эвала: по нему считаются
    # пороги приёмки фазы. У соседнего контура роли в эвале нет — его предмет
    # граница тенантов, — а второй файл манифеста означал бы второй эталон, по
    # которому кто-нибудь однажды выставит пороги. Отсутствие записано здесь, а
    # не оставлено умолчанием, потому что умолчание читается как недоделка.
    manifest = anchors.build_manifest(
        generated=generator.generated_block(dataset), anchors=dataset.anchors
    )
    # Куда ляжет манифест — решается ДО загрузки (`D-12.1-12`): прежде он писался после неё
    # относительно рабочего каталога, и в образе (код за root) сид падал трассировкой, когда
    # контур уже лёг.
    manifest_path, elsewhere = _anchors_manifest_target(args.out_manifest, profile.name)
    if manifest_path is None:
        from corecrm.app.operator_text import echoed

        wanted = args.out_manifest or f"artifacts/anchors.{profile.name}.json"
        _say_err(SEED_MANIFEST_UNWRITABLE.format(path=echoed(str(wanted))))
        log.warning("seed.refused", reason="manifest-unwritable")
        return _EX_CONFIG
    report = loader.load(dataset, database_url=database_url)

    manifest_path.write_text(anchors.render_manifest(manifest), encoding="utf-8")
    if elsewhere:
        _say(SEED_MANIFEST_ELSEWHERE.format(cwd=Path.cwd(), path=manifest_path))

    _say(f"seed: профиль {report.profile}, тенант {report.tenant_id}")
    for table, rows in report.counts.items():
        _say(f"seed:   {table.ljust(22)} {rows}")
    _say(f"seed: дайджест набора {report.digest}")
    _say(f"seed: манифест якорей → {manifest_path} ({len(manifest['anchors'])} якорей)")
    _say("seed: синтетические учётки контура (данные тоже синтетические):")
    for email, password in report.accounts:
        _say(f"seed:   {email.ljust(30)} {password}")
    log.info(
        "seed.done",
        profile=report.profile,
        tenant_id=report.tenant_id,
        dataset_digest=report.digest,
        manifest=str(manifest_path),
        manifest_digest=anchors.manifest_digest(manifest),
    )

    # ТРЕТИЙ такт — сделки, и он ВНЕ `loader.load` намеренно: их кладут КОМАНДЫ,
    # а у команды вся ценность в строке `action_log`, образе `audit.change_log` и
    # строке ленты — внутри загрузки триггеры погашены, и ни одного образа не
    # появилось бы. Разбор целиком — в докстроке `seed_deals`.
    #
    # ПОСЛЕ печати профиля и учёток, а не до: читатель вывода сначала узнаёт, в
    # какой контур попал, и только потом — что в нём за доска.
    _cmd_seed_deals(database_url, dataset)

    # ВТОРОЙ проход — соседний тенант, и только если профиль его объявляет.
    #
    # Ни одна строка ВЫШЕ этой не тронута, и это условие, а не аккуратность.
    # **Прежняя редакция этого абзаца утверждала больше — что при `None` новый код
    # не исполняется ВОВСЕ** (`git show 492c51d:backend/src/corecrm/cli.py`), и
    # после правки WR-05 это неверно: при `None` исполняется уборка соседа. Что
    # осталось верным: на профилях `small` и `large` уборке нечего удалять (соседа
    # там никогда не было), а печатает она только при фактическом удалении —
    # поэтому их вывод неподвижен, но теперь по УСЛОВИЮ, а не по построению, и
    # проверяется он узлами, а не рассуждением.
    #
    # Порядок фиксирован: сначала основной тенант, потом сосед. Каждый проход
    # идёт СВОЕЙ транзакцией — `loader.load` открывает своё соединение, — поэтому
    # падение второго оставляет первый загруженным и зафиксированным, и `seed.done`
    # выше про него уже сказано правдиво. Лечится это повторным запуском ТОЙ ЖЕ
    # команды: уборка каждого прохода привязана к его собственному `tenant_id`
    # (`loader.load`: `_wipe_statement(table), (dataset.tenant.id,)` и
    # `delete from app.tenant where id = %s`), то есть проход идемпотентен и
    # соседа по построению не может снести чужой контур.
    neighbour = generator.neighbour_dataset(
        profile, master_seed=args.master_seed, reference_now=reference_now
    )
    if neighbour is None:
        # Отсутствие соседа — ДЕЙСТВИЕ, а не пропущенная ветвь (WR-05).
        #
        # Прежняя редакция уходила отсюда сразу (`git show 492c51d:backend/src/corecrm/cli.py`),
        # и поэтому `--profile isolation`, а затем `--profile small` оставляли
        # соседний тенант жить целиком — с его клиентами, перепиской и РАБОТАЮЩИМИ
        # синтетическими учётками, — при том что команда печатала один тенант,
        # один дайджест и писала `seed.done`. Идемпотентность КАЖДОГО прохода при
        # этом была и остаётся верной (уборка привязана к его собственному
        # `tenant_id`); неидемпотентной была КОМАНДА между профилями, и об этом не
        # говорилось нигде.
        #
        # Идентификатор соседа считается ТЕМ ЖЕ выражением, каким его считает
        # генератор (`generator.build`: `id_for("tenant", tenant_slug, master=...)`,
        # мастер-сид соседа — `profiles.neighbour_master_seed`). Второе выражение
        # означало бы вторую формулу того же идентификатора, а расхождение таких
        # формул не падает, а тихо не находит контур.
        removed = loader.wipe_tenant(
            database_url,
            tenant_id=rng.id_for(
                "tenant",
                profiles.NEIGHBOUR_TENANT_SLUG,
                master=profiles.neighbour_master_seed(args.master_seed),
            ),
        )
        # Печать — ТОЛЬКО при фактическом удалении. «Ничего не удалено» на
        # профилях `small` и `large` сдвинуло бы их вывод, а его неподвижность
        # держится узлом (план 02-58), поэтому молчание здесь — условие, а не
        # скромность.
        if removed:
            _say(
                f"seed: СОСЕДНИЙ тенант предыдущего прогона снят ({removed} строк) —"
                f" профиль {report.profile} его не объявляет"
            )
            log.info(
                "seed.neighbour.removed",
                profile=report.profile,
                rows=removed,
                main_tenant_id=report.tenant_id,
            )
        return 0

    neighbour_report = loader.load(neighbour, database_url=database_url)
    # **У СОСЕДА ЕСТЬ ДОСКА — с плана `11-23`, и это закрытие D-10-36 / D-11-26.**
    #
    # С плана `10-26` по план `11-23` здесь стоял ЗАМЕР вместо вызова: первая
    # редакция звала `_cmd_seed_deals(database_url, neighbour)`, и прогон
    # `--profile isolation` упал `ForeignKeyViolation deal_pipeline_same_tenant_fk`
    # (`DETAIL: Key (tenant_id, pipeline_id)=(a91d4cf4…, 5eeea159…)`). Причина —
    # `deal_create.PIPELINE_OF_TENANT_SQL` ищет воронку БЕЗ предиката по тенанту,
    # «его держит RLS», а сид ходил ВЛАДЕЛЬЦЕМ (`rolbypassrls = t`), и второму
    # тенанту доставалась воронка первого. Изоляция доски, проверенная на пустой
    # доске соседа, была зелена по построению — утекать нечему.
    #
    # Из двух путей записи D-10-36 выбран второй: проход сделок идёт под РОЛЬЮ
    # ПОЛИТИК (`SET ROLE` параметром подключения, `_cmd_seed_deals`), и RLS сужает
    # выбор воронки — а не предикат в тексте запроса команды (довод `10-09`: второе
    # место предиката видимости). Отвергнут DSN прикладной роли: её секрета в
    # контейнере сида нет. Решение владельца D-11-26 — «засеять соседа» — исполнено
    # тем же продуктовым проходом, что у демонстрационного контура; печать доски
    # стоит ПОД заголовком соседа.
    _say(
        f"seed: СОСЕДНИЙ тенант {neighbour_report.tenant_id} "
        f"({neighbour.tenant.slug}, профиль {neighbour_report.profile})"
    )
    _say("seed:   зачем он есть: на нём проверяется, что ответ не собирается из чужого контура")
    for table, rows in neighbour_report.counts.items():
        _say(f"seed:   {table.ljust(22)} {rows}")
    _say(f"seed: дайджест набора соседа {neighbour_report.digest}")
    # Учётки СОСЕДА печатаются отдельным списком под своим тенантом. Без этого
    # человек, пришедший проверять изоляцию, не знает, кем входить во второй
    # контур, — а именно этим UAT фазы и занимался.
    _say("seed: синтетические учётки СОСЕДНЕГО контура (войти нужно именно ими):")
    for email, password in neighbour_report.accounts:
        _say(f"seed:   {email.ljust(30)} {password}")
    # Доска соседа — ПОСЛЕ его учёток, тем же порядком, что у демонстрационного
    # контура выше: сначала контур, потом его доска.
    _cmd_seed_deals(database_url, neighbour)
    _say(
        "seed: манифест якорей для соседа НЕ выпускается — у него нет роли "
        "в полосе эвала (разбор у построения манифеста выше)"
    )
    log.info(
        "seed.neighbour.done",
        profile=neighbour_report.profile,
        tenant_id=neighbour_report.tenant_id,
        tenant_slug=neighbour.tenant.slug,
        dataset_digest=neighbour_report.digest,
        main_tenant_id=report.tenant_id,
    )
    return 0


# ---------------------------------------------------------------------------
# `corecrm seed --agent-activity` — ОБЪЁМ ПРИЁМКИ Экрана 18, а не часть поставки
# ---------------------------------------------------------------------------
#
# Инструмент существует потому, что сегодня его нет: `seed/loader.py::_WRITE_ORDER`
# не содержит ни `app.agent_run`, ни `app.action_log`, а приёмка Экрана 18
# (§ Density Acceptance, п. 2) требует сотни ходов и трёхсот действий. Без него
# шаг приёмки неисполним, и самый дешёвый выход — «посмотреть на десяти
# строках», то есть принять экран на объёме, на котором язык фаз 1–5 и так
# работал.
#
# **Данные кладутся ТЕМ ЖЕ путём, что продукт.** Ходы строит настоящая петля
# агента с подложенным решением (приём планов `05-11` и `05-26`), действия едут
# ЧЕРЕЗ ШИНУ. Прямой `INSERT` в `app.action_log` не «запрещён правилом» — он
# невозможен: гранта у прикладной роли нет (`tests/boundary/test_db_guards.py`),
# и номер действия назначает `app.begin_action`. Инструмент, писавший бы мимо,
# наполнил бы экран данными, которых продукт не создаёт.
#
# **Живая модель не нужна и не должна быть нужна.** Ход стоит ≈76 с, сотня ходов
# — больше двух часов, и приёмка ЭКРАНА не имеет права зависеть от того, поднята
# ли модель. Двойники ровно два и оба про сеть: индекс и решение.

#: Что инструмент говорит о себе вслух. Печатается ПЕРЕД работой: инструмент,
#: наполняющий домен синтетикой молча, — это тот, чьи строки однажды примут за
#: настоящую работу агента.
ACTIVITY_WARNING: Final = (
    "ВНИМАНИЕ: это инструмент КОНТУРА, а не часть поставки. Он кладёт в домен "
    "синтетическую активность агента для приёмки экранов. На контуре заказчика "
    "его запускать нельзя."
)

#: Чем подписаны ходы инструмента. Строка НАЗЫВАЕТ себя синтетикой прямо в
#: поповере «Модель и промпт»: человек, принимающий экран, обязан отличать её от
#: настоящего хода, а длина строки при этом остаётся боевой — вёрстка поповера
#: принимается на ней же.
_ACTIVITY_MODEL: Final = "GigaChat3.1-10B-A1.8B-q4_K_M.gguf (синтетика: seed --agent-activity)"
_ACTIVITY_ENGINE: Final = "synthetic-0"

#: Каждый третий ход упирается в порог «спрашивает»: без него у очереди нет
#: полосы «Ждут решения», и три ряда действий из четырёх непроверяемы.
_ACTIVITY_GATED_EVERY: Final = 3

#: Потолок дописанных действий на ход. Не вкус: заголовок «{N} действий» и
#: анатомия хода в потолке (§ Экран 18, п. 6 приёмки) проверяются на ходе из
#: пяти действий, а ход из пятидесяти — это уже другой экран.
_ACTIVITY_MAX_EXTRA: Final = 4

#: Каждое N-е успешное действие откатывается человеком: без откаченных строк ряд
#: «Откатано {дата}» на экране не появится, и метка вместо кнопок непроверяема.
_ACTIVITY_REVERT_EVERY: Final = 5

#: Сколько писем инструмент готов перебрать, чтобы набрать ходы. Запас нужен
#: потому, что письмо без единого фрагмента источника ходу не годится: факт
#: обоснования разрешается спаном, а ход без фактов эскалирует.
_ACTIVITY_TRIGGER_SLACK: Final = 4

#: Письма, по которым ход ЕЩЁ НЕ ходил, вместе с фрагментом их карточки.
#:
#: ``trigger_event_id`` — ключ дедупа хода (уникальный индекс ревизии ``0014``),
#: поэтому одно письмо даёт ровно один ход, а инструмент обязан брать
#: следующее, а не натыкаться на повтор доставки.
_ACTIVITY_TRIGGERS_SQL: Final = """
select i.client_id,
       i.id,
       (select s.id from public.content_span s
         where s.tenant_id = i.tenant_id and s.subject_id = i.client_id
         order by s.id limit 1)
  from public.interaction i
  left join app.agent_run r on r.tenant_id = i.tenant_id and r.trigger_event_id = i.id
 where r.id is null
   and exists (select 1 from public.content_span s
                where s.tenant_id = i.tenant_id and s.subject_id = i.client_id)
 order by i.occurred_at desc
 limit %s
"""

#: Учётка человека, от чьего имени ставится политика и делается откат. По РОЛИ,
#: а не по адресу: адрес — данные сида, роль ``admin`` — объявление продукта.
#:
#: **Предикат по тенанту здесь ОБЯЗАТЕЛЕН, и это замер, а не осторожность.**
#: Все три вызывающих (``seed --agent-activity``, ``pipeline init``, проход
#: сделок) ходят соединением ВЛАДЕЛЬЦА, а ``corecrm_owner`` — суперпользователь
#: с ``rolbypassrls = t`` (проверено ``pg_roles`` 2026-09-28). Значит
#: ``FORCE ROW LEVEL SECURITY`` к нему не применяется и ``SET LOCAL
#: app.tenant_id`` выборку НЕ сужает: без предиката запрос отдавал бы «первого
#: администратора ПО ВСЕМУ КЛАСТЕРУ», и на контуре с соседним тенантом
#: (профиль ``isolation``) проход работал бы от имени чужого человека. Отказ при
#: этом был бы не тихим, а невнятным — нарушением составного внешнего ключа
#: ленты, — но чинить пришлось бы не то.
#:
#: **Только АКТИВНЫЙ администратор** (``D-12-41``, форма ``WR-B06``): шина не
#: перепроверяет ``is_active`` у человека-актора, и выключенная учётка ушедшего
#: основателя исполняла и подписывала команду прохода. Читает запрос ОДНА функция —
#: :func:`_activity_admin`, и отказ у трёх вызывающих один.
_ACTIVITY_ADMIN_SQL: Final = (
    "select u.id from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where u.tenant_id = %s and r.code = 'admin' and u.is_active"
    " order by u.created_at, u.id limit 1"
)


class ActivityRefused(RuntimeError):
    """Отказ служебного прохода СТРОКОЙ ПРОДУКТА — её печатает подкоманда как есть.

    ``D-12.1-04``: ``seed --agent-activity`` печатал ``{bad}`` любого ``RuntimeError`` и
    ``ValueError`` — строки продукта и текст библиотеки одинаково. Отказ, написанный продуктом
    для человека, теперь объявлен типом; всё прочее — строка поставки
    :data:`SEED_ACTIVITY_FAILED`, причина — в журнал. Наследник ``RuntimeError``: вызывающие,
    ловящие ``RuntimeError`` (``pipeline init``, порт онбординга), его по-прежнему ловят.
    """


#: Ход сида упал не строкой продукта: на экране — это, причина — полем ``cause`` строки
#: ``seed.agent_activity.refused`` журнала запуска (``D-12.1-04``).
SEED_ACTIVITY_FAILED: Final = "seed --agent-activity: ходы не положены — причина в журнале запуска"

#: Актора не нашлось: в контуре нет АКТИВНОГО администратора (``D-12-41``). Одна строка у
#: трёх проходов (``pipeline init`` и порт онбординга, ``seed --agent-activity``, проход
#: сделок) — та же причина, что у ``configure.ADMIN_MISSING`` (``WR-B06``).
ACTIVITY_ADMIN_MISSING: Final = (
    "в контуре нет активного администратора (тенант {tenant}) — действовать от его имени"
    " некому: журнал назвал бы автором учётную запись, которая действовать не может; верните"
    " контуру активного администратора и повторите"
)

#: Ход по его ключу дедупа: петля отдаёт исход, а номер хода нужен, чтобы
#: дописать ему действия ТЕМ ЖЕ ``run_id``.
_ACTIVITY_RUN_SQL: Final = (
    "select id from app.agent_run where tenant_id = %s and trigger_event_id = %s"
)


async def _activity_admin(uow: Any, tenant_id: uuid.UUID) -> uuid.UUID:
    """Активный администратор контура — актор служебного прохода (``D-12-41``).

    Единственный читатель :data:`_ACTIVITY_ADMIN_SQL`: три прохода берут актора здесь и
    получают один отказ — :data:`ACTIVITY_ADMIN_MISSING` (``RuntimeError``, его строку
    печатает подкоманда). Четвёртый — :func:`init_task_stages` (план ``12.2-05``), тот же
    отказ.
    """
    cursor = await uow.execute(_ACTIVITY_ADMIN_SQL, (str(tenant_id),))
    row = await cursor.fetchone()
    if row is None:
        raise ActivityRefused(ACTIVITY_ADMIN_MISSING.format(tenant=tenant_id))
    return uuid.UUID(str(row[0]))


#: Успешные действия агента, которые ещё можно откатить.
_ACTIVITY_REVERTABLE_SQL: Final = (
    "select id, subject_id from app.action_log"
    " where tenant_id = %s and actor_kind = 'agent' and outcome = 'ok'"
    "   and undone_by is null and subject_kind = 'client'"
    " order by id"
)


@dataclass(frozen=True)
class ActivityReport:
    """Что инструмент положил. Числа отчёта — те же, что печатает команда."""

    runs: int
    actions: int
    gated: int
    reverted: int


@dataclass(frozen=True)
class _PlantedRetrieval:
    """Индекс-двойник: отдаёт адреса, которые в базе уже лежат.

    Настоящий индекс живёт в воркере, ходит по HTTP и требует поднятой модели;
    предмет инструмента — не он. Цитаты по этим адресам резолвит петля через
    ``public.content_span``, и эта половина здесь настоящая.
    """

    refs: tuple[str, ...]

    async def window(
        self,
        *,
        tenant_id: uuid.UUID,
        client_id: uuid.UUID,
        question: str,
        limit: int,
        chain_ids: Any = None,
    ) -> Any:
        from corecrm.app.ports import Window

        return Window(refs=self.refs)


@dataclass(frozen=True)
class _PlantedDecision:
    """Подложенное решение: то же, что вернула бы модель, но без модели.

    Идентификатор карточки НЕ называется верным: живая модель его не знает
    (промпт не кладёт его вовсе), и подставляет его петля (``_substitute``).
    Двойник, кладущий верный идентификатор, проверял бы вход, которого в бою не
    бывает, — урок ``05-18``.
    """

    name: str
    arguments: dict[str, Any]
    claim: str
    inference: str

    async def choose(self, request: Any) -> Any:
        from corecrm.app.ports import Decision

        return Decision(
            name=self.name,
            arguments=dict(self.arguments),
            model_file=_ACTIVITY_MODEL,
            engine_version=_ACTIVITY_ENGINE,
        )

    async def explain(self, request: Any) -> Any:
        from corecrm.app.ports import RawExplanation

        return RawExplanation(
            facts=({"ref": 1, "claim": self.claim},),
            inference=self.inference,
            proposed_action=self.name,
            model_file=_ACTIVITY_MODEL,
            engine_version=_ACTIVITY_ENGINE,
        )


def _activity_plan(runs: int, actions: int) -> list[int]:
    """Сколько действий у каждого хода. Список длиной ``runs``, суммой ``actions``.

    Три свойства, и каждое куплено состоянием Экрана 18:

    * **ход из ОДНОГО действия есть всегда** — иначе состояние 2 (строка без
      заголовка хода) непроверяемо. Его дают ходы, упёршиеся в порог, и
      последний обычный ход, которому дописок не достаётся;
    * **ход ДЛИННЕЕ одного есть всегда**, пока действий больше, чем ходов, —
      иначе непроверяем заголовок хода со своим рядом действий;
    * **потолок дописок объявлен** (:data:`_ACTIVITY_MAX_EXTRA`): анатомия хода
      в потолке принимается на пяти действиях, а не на пятидесяти.
    """
    if runs <= 0:
        raise ValueError("--runs: ходов должно быть хотя бы один")
    if actions < runs:
        raise ValueError(
            f"--actions: {actions} действий на {runs} ходов не разложить: "
            "у каждого хода есть хотя бы одно действие"
        )

    lengths = [1] * runs
    # Ходы, упёршиеся в порог, дописок не получают: гейт останавливает ход на
    # первой же команде, и второе действие в нём означало бы, что порог не
    # сработал.
    growable = [index for index in range(runs) if not _is_gated_run(index) and index != runs - 1]
    extra = actions - runs
    if extra > 0 and not growable:
        raise ValueError(f"--actions: {actions} на {runs} ходов не разложить: дописывать нечему")
    if extra > len(growable) * _ACTIVITY_MAX_EXTRA:
        raise ValueError(
            f"--actions: {actions} на {runs} ходов не разложить: потолок дописок "
            f"{_ACTIVITY_MAX_EXTRA} на ход, дописывать можно {len(growable)} ходам"
        )
    position = 0
    while extra > 0:
        index = growable[position % len(growable)]
        if lengths[index] <= _ACTIVITY_MAX_EXTRA:
            lengths[index] += 1
            extra -= 1
        position += 1
    return lengths


def _is_gated_run(index: int) -> bool:
    """Упрётся ли этот ход в порог «спрашивает». Одно объявление на два места."""
    return (index + 1) % _ACTIVITY_GATED_EVERY == 0


async def seed_agent_activity(
    db: Database, *, tenant_id: uuid.UUID, runs: int, actions: int
) -> ActivityReport:
    """Наполнить контур синтетической активностью агента.

    Работает ровно теми механизмами, которыми работает продукт: политика
    ставится командой ``agent.policy_set``, ходы идут петлёй, действия — шиной,
    откат — командой ``action.revert``. Единственные двойники — индекс и решение
    модели.
    """
    from corecrm.app.agent.budget import RunBudget
    from corecrm.app.agent.loop import AgentDeps, Trigger, run_agent_turn
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.action_revert import RevertAction
    from corecrm.app.commands.agent_policy_set import SetAgentPolicy
    from corecrm.app.commands.client_add_note import AddClientNote
    from corecrm.app.defaults import capabilities_of
    from corecrm.app.policy import DEFAULT_POLICY_DEFAULT_MODE, DEFAULT_POLICY_RULES
    from corecrm.domain.access import Role
    from corecrm.domain.ids import ActionId, ClientId
    from corecrm.settings import agent_shadow_enabled

    if agent_shadow_enabled():
        raise ActivityRefused(
            "shadow-режим агента включён (CORECRM_AGENT_SHADOW), и шина отклонит "
            "каждое действие: контур получил бы три сотни отказов вместо очереди. "
            "Запускать так: CORECRM_AGENT_SHADOW=0 corecrm seed --agent-activity"
        )

    lengths = _activity_plan(runs, actions)
    bus = CommandBus(db)

    agent_id = await _agent_actor_id(db, tenant_id)
    if agent_id is None:
        raise ActivityRefused(
            f"в тенанте {tenant_id} нет учётки с ролью agent: ход некому исполнить. "
            "Сначала `corecrm seed`, потом этот инструмент."
        )
    agent = Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.AGENT)),
    )

    async with bus.unit_of_work_for(agent) as uow:
        admin_id = await _activity_admin(uow, tenant_id)
        cursor = await uow.execute(_ACTIVITY_TRIGGERS_SQL, (runs + _ACTIVITY_TRIGGER_SLACK,))
        triggers = [
            (uuid.UUID(str(item[0])), uuid.UUID(str(item[1])), str(item[2]))
            for item in await cursor.fetchall()
        ]

    if len(triggers) < runs:
        raise ActivityRefused(
            f"писем, по которым агент ещё не ходил, найдено {len(triggers)}, а нужно "
            f"{runs}: ход ключуется письмом (AGENT-10). Засейте контур большего "
            "профиля либо просите меньше ходов."
        )

    admin = Actor(
        kind="human",
        id=UserId(admin_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )

    # Политика: заметка — «делает сам», правка карточки — «спрашивает». Ставится
    # ПРОДУКТОВОЙ командой, а не вставкой в таблицу: инструмент, подкрутивший
    # это мимо команды, наполнил бы контур состоянием, которого продукт не умеет
    # создавать. Остальные пороги остаются дефолтными — снимок едет целиком.
    rules = dict(DEFAULT_POLICY_RULES)
    rules["client.add_note"] = "auto"
    rules["client.update_fields"] = "gate"
    await bus.execute(
        SetAgentPolicy(
            policy_id=uuid.uuid4(),
            paused=False,
            rules=rules,
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
        ),
        admin,
        idempotency_key=str(uuid.uuid4()),
    )

    written = 0
    gated = 0
    for index in range(runs):
        client_id, interaction_id, span_id = triggers[index]
        planted = (
            _PlantedDecision(
                name="client.update_fields",
                arguments={"client_id": str(uuid.uuid4()), "fields": {"short_name": "Уточнено"}},
                claim="Клиент просит сдвинуть приёмку на две недели",
                inference="Название в карточке разошлось с подписью в письме.",
            )
            if _is_gated_run(index)
            else _PlantedDecision(
                name="client.add_note",
                arguments={
                    "client_id": str(uuid.uuid4()),
                    "body": "Клиент просит сдвинуть приёмку на две недели.",
                },
                claim="Клиент просит сдвинуть приёмку на две недели",
                inference="Просьба о переносе срока — стоит зафиксировать в карточке.",
            )
        )
        deps = AgentDeps(
            bus=bus,
            retrieval=_PlantedRetrieval(refs=(span_id,)),
            decision=planted,
            actor_id=agent_id,
            # Шестой бюджет снят, и только он: контур маленького профиля даёт
            # несколько ходов по одной карточке, а cooldown отсекает их ВЕРНО
            # (AGENT-09). Инструмент — не проверка бюджета, и ждать десять минут
            # между ходами ему незачем.
            budget=lambda: RunBudget(cooldown_seconds=0.0),
        )
        await run_agent_turn(
            Trigger(
                tenant_id=tenant_id,
                client_id=client_id,
                interaction_id=interaction_id,
                trigger_event_id=interaction_id,
            ),
            deps,
        )
        written += 1
        if _is_gated_run(index):
            gated += 1
            continue

        async with bus.unit_of_work_for(agent) as uow:
            cursor = await uow.execute(_ACTIVITY_RUN_SQL, (str(tenant_id), str(interaction_id)))
            found = await cursor.fetchone()
        if found is None:  # pragma: no cover - ход только что записан шагом 0
            continue
        run_id = uuid.UUID(str(found[0]))

        # Дописки едут ШИНОЙ от актора того же хода: ``run_id`` попадает в журнал
        # пятым ``set_config`` (план ``06-01``), и строки группируются в ход ровно
        # так же, как строка самой петли.
        inside = Actor(
            kind="agent",
            id=UserId(agent_id),
            tenant=TenantId(tenant_id),
            capabilities=agent.capabilities,
            run_id=run_id,
        )
        for step in range(lengths[index] - 1):
            await bus.execute(
                AddClientNote(
                    client_id=ClientId(client_id),
                    body=(
                        "Уточнение по срокам приёмки: подтверждение от клиента "
                        f"получено ({step + 1})."
                    ),
                ),
                inside,
                idempotency_key=str(uuid.uuid4()),
            )
            written += 1

    # Откат: он и есть состояние «Откатано {дата}» на экране, и делает его
    # ЧЕЛОВЕК — то есть строка отката сама встаёт в очередь объявленным
    # отступлением (``HUMAN_OVER_AGENT``), как и требует AUDIT-04.
    async with bus.unit_of_work_for(agent) as uow:
        cursor = await uow.execute(_ACTIVITY_REVERTABLE_SQL, (str(tenant_id),))
        revertable = [(int(item[0]), uuid.UUID(str(item[1]))) for item in await cursor.fetchall()]
    reverted = 0
    for position, (action_id, subject_id) in enumerate(revertable):
        if (position + 1) % _ACTIVITY_REVERT_EVERY != 0:
            continue
        await bus.execute(
            RevertAction(action_id=ActionId(action_id), subject_id=ClientId(subject_id)),
            admin,
            idempotency_key=str(uuid.uuid4()),
        )
        reverted += 1

    return ActivityReport(runs=runs, actions=written, gated=gated, reverted=reverted)


def _cmd_seed_agent_activity(args: argparse.Namespace) -> int:
    """Подкоманда: наполнить контур активностью агента и отчитаться числами."""
    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.seed import profiles, rng

    _say(ACTIVITY_WARNING)

    database_url = _resolve_database_url(args.database_url)
    os.environ["CORECRM_DATABASE_URL"] = database_url
    get_settings.cache_clear()

    # Тенант считается ТЕМ ЖЕ выражением, каким его считает генератор сида
    # (``generator.build``: ``id_for("tenant", tenant_slug, master=...)``). Второе
    # выражение означало бы вторую формулу того же идентификатора, а расхождение
    # таких формул не падает, а тихо не находит контур.
    tenant_id = (
        uuid.UUID(args.tenant)
        if args.tenant
        else rng.id_for("tenant", profiles.SEED_TENANT_SLUG, master=args.master_seed)
    )

    # Раскладка — чистая функция продукта, и её отказ — строка для человека: она проверяется
    # ДО базы, чтобы ``ValueError`` хода ниже значил только чужой текст (``D-12.1-04``).
    try:
        _activity_plan(args.runs, args.actions)
    except ValueError as bad:
        _say_err(f"seed --agent-activity: {bad}")
        return _EX_CONFIG

    async def _run() -> ActivityReport:
        db = _Database()
        await db.open()
        try:
            return await seed_agent_activity(
                db, tenant_id=tenant_id, runs=args.runs, actions=args.actions
            )
        finally:
            await db.close()

    try:
        report = asyncio.run(_run())
    except ActivityRefused as refused:
        _say_err(f"seed --agent-activity: {refused}")
        log.warning("seed.agent_activity.refused", reason="refused")
        return _EX_CONFIG
    except (RuntimeError, ValueError) as bad:
        _say_err(SEED_ACTIVITY_FAILED)
        log.warning("seed.agent_activity.refused", reason="failed", cause=_cause(bad))
        return _EX_CONFIG

    _say(f"seed: тенант {tenant_id}")
    _say(f"seed:   ходов               {report.runs}")
    _say(f"seed:   действий            {report.actions}")
    _say(f"seed:   из них ждут решения {report.gated}")
    _say(f"seed:   откачено человеком  {report.reverted}")
    log.info(
        "seed.agent_activity.done",
        tenant_id=str(tenant_id),
        runs=report.runs,
        actions=report.actions,
        gated=report.gated,
        reverted=report.reverted,
    )
    return 0


def _parse_reference_now(raw: str) -> datetime:
    """Разобрать точку отсчёта. Без часового пояса — отказ, а не догадка.

    Наивная метка времени означала бы, что «год назад» зависит от локали машины,
    на которой запустили сид, — то есть ровно та же ошибка, что системные часы,
    только въехавшая через аргумент (Pitfall 3).
    """
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError as bad:
        raise SystemExit(f"--reference-now: не ISO-8601: {raw!r}") from bad
    if moment.tzinfo is None:
        raise SystemExit(
            f"--reference-now: нужен часовой пояс, получено {raw!r}. "
            "Без него «год назад» зависит от машины, на которой запустили сид."
        )
    return moment


def _cmd_serve(args: argparse.Namespace) -> int:
    """Поднять HTTP-API.

    Приложение адресуется строкой, а не импортом: баннер старта печатает сам
    lifespan приложения, а не CLI — иначе `uvicorn --reload` и запуск из
    compose печатали бы разное.

    Цикл событий создаётся здесь, а не отдаётся uvicorn: на Windows uvicorn
    жёстко берёт `ProactorEventLoop` (`uvicorn/loops/asyncio.py`), игнорируя
    политику процесса, а асинхронный psycopg на нём отказывается открывать
    соединение. Поставка идёт в Linux-контейнере, где ветка не срабатывает;
    строка нужна ровно для того, чтобы контур на машине разработчика вёл себя
    так же, как в поставке.
    """
    import uvicorn

    config = uvicorn.Config("corecrm.api.app:app", host=args.host, port=args.port, log_config=None)
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(server.serve())
    return 0


# --------------------------------------------------------------------- ingest
#
# Долгоживущий приём почты: поллинг + IDLE, курсор в Postgres (Pattern 2 из
# 03-RESEARCH). Процесс НАМЕРЕННО отдельный от API: IMAP-сокеты и построчная
# обработка писем не должны жить в процессе, отвечающем на HTTP (та же
# причина, по которой воркер индексации — отдельный сервис).
#
# Тяжёлые модули (Database, IMAP-адаптер, цепочка записи) импортируются ВНУТРИ
# обработчиков — тот же довод, что у _cmd_seed: они не нужны ни `corecrm
# serve`, ни `corecrm migrate`.

#: Актор фоновых записей ingest'а: kind='system', id детерминирован от имени
#: процесса. Строки app_user за ним нет и не нужно: RLS читает только тенанта,
#: видимость даёт scope='tenant' (D-19 — «агент разбирает входящее до того,
#: как стало ясно, чьё оно» — это ровно ingest).
_INGEST_ACTOR_ID: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://ingest/system-actor")

#: Тенант для КРОСС-тенантных вызовов (app.mailbox_list — SECURITY DEFINER и
#: GUC не читает). Нулевой uuid означает «ни один тенант»: RLS с таким GUC не
#: отдаёт ни одной строки, поэтому транзакция физически не может прочитать
#: ничего, кроме объявленной definer-двери.
_INGEST_NO_TENANT: Final = uuid.UUID(int=0)

#: Пауза между проходами, когда IDLE неприменим: ящиков нет (ждём конфигурацию)
#: или ящиков несколько (IDLE держит одну папку одного соединения, и ждать на
#: первом ящике значило бы не опрашивать остальные). С плана ``11-24`` — ещё и
#: после отказа, удержанного границей ящика (докстрока ``_ingest_cycles``). С
#: плана ``11-28`` — потолок паузы переподключения единственного ящика
#: (:func:`_ingest_reconnect_pause`): второго числа того же смысла в модуле нет.
_INGEST_POLL_SECONDS: Final = 30

#: Первая пауза переподключения единственного ящика, секунд (решение владельца 11,
#: ``D-11-41``). Подряд идущие отказы удваивают её до ``_INGEST_POLL_SECONDS``,
#: соединение, доказавшее себя (``_INGEST_IDLE_PROVEN_SECONDS``), сбрасывает. Одна
#: секунда — «почти немедленно» решения: обычный обрыв IDLE стоит человеку секунду
#: задержки писем, а горячего цикла уже нет.
_INGEST_RECONNECT_FIRST_SECONDS: Final = 1

#: Сколько секунд IDLE должен прожить, чтобы его обрыв считался обычным и сбросил
#: счёт отказов (WR-G01 ревью закрытия разрыва фазы 11). Успеха ОПРОСА для сброса
#: мало: сервер или прокси, отвечающий ``BYE`` на саму команду IDLE (а также предел
#: соединений учётки и балансировщик с коротким сроком простоя), даёт на каждом
#: витке успешный опрос и мгновенный обрыв — и при сбросе опросом счёт вечно равнялся
#: бы 1, а ящик входил бы к провайдеру раз в секунду, около 86 400 раз в сутки.
#: Порог — интервал опроса, а не новое число: IDLE, проживший его, дал контуру не
#: меньше, чем дал бы опрос с паузой, и такой обрыв — обычный. С этим порогом
#: единственный ящик при любом повторяющемся обрыве IDLE входит не чаще, чем раз в
#: интервал опроса (около 2 880 раз в сутки) — ритм нескольких ящиков.
_INGEST_IDLE_PROVEN_SECONDS: Final = _INGEST_POLL_SECONDS

#: Ключ реестра компонентов, которым приём почты подписывает строку журнала
#: отказов контура (план ``11-24``). Ключ реестра, а не имя сервиса compose: у
#: ``ingest`` они совпадают, но дверь журнала сверяет с реестром.
_INGEST_COMPONENT: Final = "ingest"

#: Код возврата ошибки конфигурации — тот же EX_CONFIG, что у preflight,
#: deploy/entrypoint.sh и воркера: «контур собран неверно» != «процесс упал».
_EX_CONFIG: Final = 78


def _layer_at_start() -> None:
    """Слой заказчика — на СТАРТЕ потребителя канала (``D-12-18``, план ``12-13``).

    Шесть потребителей — ``ingest``, ``tgingest``, ``tgsend``, ``ari``,
    ``importparse``, ``transcribe`` — шину не трогают, а их места поиска
    идентичности зовут ``canonicalizer_for``, который грузит слой сам, через
    ``layer_registry()``. Без этого вызова сломанный слой всплыл бы на ПЕРВОМ
    поиске — внутри обработки сообщения, в локализации отказа (строка журнала
    контура и пауза), — и так на каждом сообщении, пока процесс жив. Контракт
    ``12-11`` другой: процесс со сломанным слоем не стартует.

    Седьмой — ``agent`` (WR-D02 ревью фазы 12): перепись ``D-12-18`` шла по
    вызывающим ``canonicalizer_for``, а агент доходит до слоя иначе — ``layer_tools()``
    в правах хода и ``handler_for`` шины, тоже только на первом триггере. Перепись
    теперь — по процессам, доходящим до ЛЮБОГО читателя ``layer_registry()``. ``api``
    грузит реестр команд вместе со слоем при сборке роутера; ``docparse``, ``relay`` и
    ``sweep`` до читателей слоя не доходят вовсе.

    ``LayerContractError`` здесь не ловится: строка отказа — последняя строка
    трейсбэка, как у любого процесса скелета (``corecrm version`` — та же форма).
    Рабочий слой загружается заранее, и первый поиск за загрузку не платит. Вызов
    стоит ПЕРВЫМ — раньше проверки конфигурации: сломанная поставка называется
    раньше, чем недонастроенный контур.
    """
    layer_registry()


_MAILBOXES_SQL: Final = (
    "select id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
    " smtp_port, address, username, password_file, folders from app.mailbox_list()"
)

_NOISE_RULES_SQL: Final = (
    "select id, rule_kind, header_name, match_kind, value"
    " from app.noise_rule where enabled order by created_at, id"
)

_CURSOR_GET_SQL: Final = (
    "select uidvalidity, last_uid from app.mail_cursor where mailbox_id = %s and folder = %s"
)

# Смена UIDVALIDITY — сброс курсора и полный ресинк: дубли гасит уникальный
# (tenant_id, external_key) на app.mail_message — подход imapsync
# (FAQ.Duplicates: идентичность письма = Message-ID, fallback-ключ у парсера).
_CURSOR_RESET_SQL: Final = (
    "insert into app.mail_cursor (tenant_id, mailbox_id, folder, uidvalidity, last_uid)"
    " values (%s, %s, %s, %s, 0)"
    " on conflict (tenant_id, mailbox_id, folder)"
    " do update set uidvalidity = excluded.uidvalidity, last_uid = 0, updated_at = now()"
)

# Курсор двигается ТОЛЬКО вверх (greatest) и только СВОЕЙ транзакцией, после
# фиксации письма: kill -9 в любом месте даёт максимум повторную обработку,
# которую гасит upsert (CHAN-02).
_CURSOR_ADVANCE_SQL: Final = (
    "update app.mail_cursor set last_uid = greatest(last_uid, %s), updated_at = now()"
    " where mailbox_id = %s and folder = %s"
)

#: Отметка УСПЕШНОГО ОПРОСА ящика (ревизия ``0041``, ``CHAN-12``).
#:
#: Ставится ПОСЛЕ обхода всех папок одного ящика — независимо от того, приехало
#: ли хоть одно письмо. Это и есть разница с предшественницей:
#: ``max(app.mail_cursor.updated_at)`` двигается только продвижением курсора, то
#: есть только ПРИХОДОМ письма, и потому исправный ящик, за неделю не принёсший
#: писем, неотличим по ней от ящика, в который неделю не могли войти. Прочтение
#: «когда в последний раз пришло письмо» запрещено поимённо (``11-UI-SPEC``), и
#: отметка, перенесённая «для простоты» к вставке письма, вернула бы его молча —
#: узел ``test_channel_poll.py`` краснеет ровно на этой правке.
#:
#: ``now()`` СЕРВЕРА базы, а не часы процесса: у трёх процессов приёма три
#: часовых механизма, а строка «последний успех» на экране сравнивается с
#: датами из той же базы. Ключ — ЯЩИК (``id``), а не тенант: ящиков у тенанта
#: может быть несколько, и свернуть их в одну строку экрана — правило читателя
#: (план ``11-10``), а не писателя. Тенант в предикате не назван — его ставит
#: RLS транзакции ``_ingest_uow``; грант колоночный (``update (last_success_at)``),
#: поэтому включить себе ящик или подменить путь к паролю этой дорогой нельзя.
_MAIL_POLL_SUCCESS_SQL: Final = "update app.mailbox set last_success_at = now() where id = %s"


@dataclass(frozen=True)
class _MailboxRow:
    """Строка app.mailbox_list(): конфиг одного ящика, кросс-тенантно."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    imap_host: str
    imap_port: int
    imap_security: str
    address: str
    username: str
    password_file: str
    folders: tuple[str, ...]


def _ingest_actor(tenant_id: uuid.UUID) -> Actor:
    """Системный актор тенанта ящика: RLS-контекст per-tenant записи."""
    return Actor(
        kind="system",
        id=UserId(_INGEST_ACTOR_ID),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(),
    )


def _ingest_uow(db: Database, tenant_id: uuid.UUID) -> AbstractAsyncContextManager[Any]:
    """Транзакция приёма: тенант ящика или канала, видимость — ВЕСЬ тенант.

    **Приём мессенджера (план 07-11) ходит ЭТОЙ ЖЕ функцией, а не своей.**
    Довод тот же и обстановка та же: цикл канала разбирает входящее ДО того, как
    стало ясно, чьё оно, и при scope='user' системный актор без строки app_user
    не прошёл бы ни одну RESTRICTIVE-политику. Вторая такая функция была бы
    вторым местом, где правило можно изменить, — и гейт `test_layering`
    (``_TENANT_SCOPE_CALL_SITES``) считает вхождения, а не файлы, ровно поэтому.

    **Разбор документов (план 08-04) — ТРЕТИЙ вызывающий, и пришёл он сюда
    КРАСНЫМ.** Первая редакция процесса открывала транзакцию своей функцией со
    своим system-актором, и `content_span` отверг вставку:
    ``new row violates row-level security policy "visibility"``. Обстановка та
    же, что у двух предыдущих, — у системного актора нет строки ``app_user``, и
    RESTRICTIVE-политика ревизии ``0008`` не пропускает ни одного фрагмента, —
    поэтому третьей функции не заведено, а заведён третий вызывающий. Гейт при
    этом не покраснел и краснеть не должен: вхождение по-прежнему ОДНО.

    **Заведение воронки (план 10-05, ``pipeline init``) — ЧЕТВЁРТЫЙ вызывающий,
    и только для ЧТЕНИЯ.** Проход ищет администратора контура и уже заведённую
    воронку до того, как у него есть человеческий актор; своя сборка актора
    здесь была бы вторым местом, где задаётся ``visibility_scope`` (урок
    ``09-19``). Пишет проход НЕ этой транзакцией: строку воронки — транзакцией
    администратора, стадии — шиной от него же.

    **Единственное место бэкенда, расширяющее видимость до тенанта, — и это
    переобъявленная граница.** Гарантия фазы 1 звучала «слот D-19 не ставится
    никогда» и держалась двумя гейтами (test_layering, test_rls); фаза 3
    применяет D-19 по прямому назначению: ingest разбирает входящее ДО того,
    как стало ясно, чьё оно, — при scope='user' системный актор без строки
    app_user не прошёл бы ни одну RESTRICTIVE-политику и не смог бы записать
    interaction ни одному клиенту. Оба гейта переписаны в той же правке:
    теперь они требуют, чтобы расширение существовало РОВНО здесь и ровно
    одно, — граница пересечена письменно, а не молчанием (дисциплина 03-02).
    """
    return db.unit_of_work(_ingest_actor(tenant_id), visibility_scope="tenant")


def _install_stop_flag() -> threading.Event:
    """SIGTERM — корректное завершение цикла между письмами/папками/ящиками.

    Флаг, а не исключение: sync-вызовы imap-tools внутри цикла прерывать
    небезопасно, а «дочитать письмо и выйти» — ровно та семантика, при которой
    курсор в БД остаётся честным.
    """
    stop = threading.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass
    return stop


def _ingest_password(path: str) -> str | None:
    """Пароль ящика из файла-секрета; нечитаемый файл — None, не исключение.

    `ValueError` рядом с `OSError` — про КОДИРОВКУ, а не про запас:
    `UnicodeDecodeError` его подкласс, и файл с одним «лишним» байтом иначе
    уронил бы цикл приёма трассировкой вместо честного «пароля нет».
    """
    try:
        return Path(path).read_text("utf-8").strip()
    except (OSError, ValueError):
        return None


async def _ingest_mailboxes(db: Database) -> list[_MailboxRow]:
    """Ящики всех тенантов — через объявленную definer-дверь app.mailbox_list()."""
    async with db.unit_of_work(_ingest_actor(_INGEST_NO_TENANT)) as uow:
        cursor = await uow.execute(_MAILBOXES_SQL)
        rows = await cursor.fetchall()
    return [
        _MailboxRow(
            id=row[0],
            tenant_id=row[1],
            imap_host=str(row[2]),
            imap_port=int(row[3]),
            imap_security=str(row[4]),
            address=str(row[7]),
            username=str(row[8]),
            password_file=str(row[9]),
            folders=tuple(row[10]),
        )
        for row in rows or []
    ]


async def _ingest_noise_rules(db: Database, tenant_id: uuid.UUID) -> tuple[NoiseRule, ...]:
    """ОДИН SELECT правил тенанта на проход ящика: правила — данные, не код.

    Конвертация строк в NoiseRule валидирует закрытые наборы rule_kind и
    match_kind на входе в память (контракт 03-03) — noise.py про БД не знает,
    правила приходят в classify аргументом.
    """
    from corecrm.app.mail.noise import NoiseRule

    async with _ingest_uow(db, tenant_id) as uow:
        cursor = await uow.execute(_NOISE_RULES_SQL)
        rows = await cursor.fetchall()
    return tuple(
        NoiseRule(
            id=row[0],
            rule_kind=str(row[1]),
            header_name=None if row[2] is None else str(row[2]),
            match_kind=str(row[3]),
            value=str(row[4]),
        )
        for row in rows or []
    )


async def _ingest_banner(db: Database, boxes: list[_MailboxRow]) -> None:
    """Стартовый баннер фактического состояния: ящики, папки, версии курсоров."""
    _say(f"ingest: ящиков {len(boxes)}")
    for box in boxes:
        _say(
            f"ingest:   {box.address} — {box.imap_host}:{box.imap_port}"
            f" ({box.imap_security}), папки: {', '.join(box.folders)}"
        )
        async with _ingest_uow(db, box.tenant_id) as uow:
            for folder in box.folders:
                cursor = await uow.execute(_CURSOR_GET_SQL, (str(box.id), folder))
                row = await cursor.fetchone()
                if row is None:
                    _say(f"ingest:     {folder}: курсора ещё нет — первый проход прочтёт всё")
                else:
                    _say(f"ingest:     {folder}: uidvalidity={row[0]} last_uid={row[1]}")


async def _ingest_folder(
    db: Database,
    session: MailSession,
    box: _MailboxRow,
    folder: str,
    rules: tuple[NoiseRule, ...],
    stop: threading.Event,
) -> None:
    """Одна папка одного ящика: сверка курсора → выборка → по письму за раз."""
    from corecrm.app.mail import ingest as mail_ingest

    if not session.has_folder(folder):
        # Объявленное отсутствие вместо исключения (форма воркера): у свежего
        # ящика Sent появляется с первым исходящим, и это не отказ.
        log.info("ingest.folder.absent", mailbox=box.address, folder=folder)
        return

    status = session.status(folder)
    async with _ingest_uow(db, box.tenant_id) as uow:
        cursor = await uow.execute(_CURSOR_GET_SQL, (str(box.id), folder))
        row = await cursor.fetchone()

    if row is None or int(row[0]) != status.uidvalidity:
        async with _ingest_uow(db, box.tenant_id) as uow:
            await uow.execute(
                _CURSOR_RESET_SQL,
                (str(box.tenant_id), str(box.id), folder, status.uidvalidity),
            )
        last_uid = 0
        log.info(
            "ingest.cursor.reset",
            mailbox=box.address,
            folder=folder,
            uidvalidity=status.uidvalidity,
            reason="new" if row is None else "uidvalidity-changed",
        )
    else:
        last_uid = int(row[1])

    direction = "out" if folder == "Sent" else "in"
    handled = 0
    for raw_mail in session.fetch_after(folder, last_uid):
        if stop.is_set():
            break
        # Каждое письмо — СВОЯ транзакция; курсор — следующей, после фиксации.
        # new_group_id — uuid4-фабрика процесса: это НЕ seed-слой (сид даёт
        # uuid5 и детерминизм, ingest живых писем детерминизма id не обещает).
        async with _ingest_uow(db, box.tenant_id) as uow:
            await mail_ingest.process_one(
                uow,
                tenant_id=box.tenant_id,
                mailbox_id=box.id,
                folder=folder,
                uid=raw_mail.uid,
                raw=raw_mail.raw,
                internal_date=raw_mail.internal_date,
                direction=direction,
                rules=rules,
                new_group_id=uuid.uuid4(),
            )
        async with _ingest_uow(db, box.tenant_id) as uow:
            await uow.execute(_CURSOR_ADVANCE_SQL, (raw_mail.uid, str(box.id), folder))
        handled += 1
    if handled:
        log.info("ingest.folder.done", mailbox=box.address, folder=folder, letters=handled)


async def _ingest_mark_polled(db: Database, box: _MailboxRow) -> None:
    """Отметить УСПЕШНЫЙ ОПРОС ящика — момент сервера базы (``_MAIL_POLL_SUCCESS_SQL``).

    Единственный писатель величины у почты. При одном ящике цикл ждёт в IDLE до
    :data:`~corecrm.adapters.imap_client.IDLE_TIMEOUT` (25 мин), и отметка у
    исправного ящика без писем стареет ровно на этот срок между проходами;
    порог «свежести» выбирает читатель (план ``11-10``), а не писатель.
    """
    async with _ingest_uow(db, box.tenant_id) as uow:
        await uow.execute(_MAIL_POLL_SUCCESS_SQL, (str(box.id),))


def _ingest_failure_of(failed: BaseException) -> Failure:
    """Код строки журнала для отказа ящика — правда для процесса БЕЗ очереди (план ``11-24``).

    Тип адаптера слою ``app`` недоступен, поэтому отказ входа к
    ``MAIL_LOGIN_REFUSED`` сводит сам писатель — кодом из того же перечня
    (прецедент ``doc_consumer.failure_of``). Остальное отдаёт ``classify`` с одной
    поправкой: ``SUBJECT_MISSING`` (SQLSTATE 23503 — например, ящик удалили
    посреди прохода) сводится к ``DB_REFUSED``. Причина ``SUBJECT_MISSING``
    говорит «Событие снято с очереди и повторяться не будет», а для ящика это
    ложь: он повторяется следующим проходом. Временный отказ входа RFC 5530
    ``[UNAVAILABLE]`` сюда не доходит: адаптер отдаёт его как
    ``MailboxUnavailable``, и он идёт прежней транспортной веткой цикла, а не
    получает причину, которая велит править учётные данные.
    """
    from corecrm.adapters import imap_client

    if isinstance(failed, imap_client.MailboxLoginRefused):
        return MAIL_LOGIN_REFUSED
    failure = classify(failed)
    if failure == SUBJECT_MISSING:
        return DB_REFUSED
    return failure


def _ingest_reconnect_pause(streak: int) -> int:
    """Пауза перед следующим витком единственного ящика после ``streak`` отказов подряд, секунд.

    ``0`` без отказа (штатный возврат из IDLE — сразу снова), затем
    ``_INGEST_RECONNECT_FIRST_SECONDS``, удвоенная на каждый следующий отказ, с
    потолком ``_INGEST_POLL_SECONDS``: 0, 1, 2, 4, 8, 16, 30, 30 … Что считается
    отказом и что успехом — докстрока :func:`_ingest_cycles`.

    Показатель ограничен: счёт растёт всё время отказа (месяц — 86 400 витков по
    30 с), а потолок достигается уже на шестом. Ограничитель — разрядность
    потолка: ``2 ** bit_length(P)`` больше ``P`` при любом ``P``, так что
    ограничение показателя потолка не сдвигает.
    """
    if streak <= 0:
        return 0
    doublings = min(streak - 1, _INGEST_POLL_SECONDS.bit_length())
    # Сдвиг, а не ``2 ** n``: у степени с целым показателем тип — «int или float»
    # (показатель мог бы быть отрицательным), у сдвига — int.
    return min(_INGEST_RECONNECT_FIRST_SECONDS << doublings, _INGEST_POLL_SECONDS)


async def _ingest_cycles(
    db: Database, *, once: bool, stop: threading.Event, journal: TenantSession
) -> int:
    """Главный цикл: ящики → папки → письма → IDLE/пауза → снова.

    **Граница ящика (план ``11-24``, ``D-11-05``).** Отказ одного ящика остаётся
    в границе ЭТОГО ящика: после неизменной транспортной ветки стоит одна ветка
    ``except Exception``, и проход идёт к следующему ящику. Это форма
    ``tgingest.chain.failed`` (``_tgingest_channel``): граница ПРОЦЕССА, и один
    сломавшийся тенант не имеет права уносить с собой каналы остальных. До плана
    неверный пароль одного ящика ронял процесс, ``restart: unless-stopped`` уводил
    его в петлю перезапусков, а ящики после сломанного в выдаче
    ``app.mailbox_list()`` не опрашивались вовсе. Ловить только тип отказа входа
    значило бы оставить класс открытым: ядовитое письмо в ``process_one`` или
    отказ ``STATUS`` у одного тенанта роняли бы почту всех ровно так же. Порядок
    ``except`` несущий: транспортная ветка первая, широкая — вторая.

    **Что ложится в журнал.** Правило: отказ, который раньше ронял процесс и
    теперь удержан в границе ящика, оставляет строку журнала контура своего
    тенанта (компонент ``ingest``, код — :func:`_ingest_failure_of`). Иначе
    удержание снижало бы видимость: громкое падение стало бы строкой лога.
    Отказы, которые и раньше были в границе, ведут себя как прежде, вплоть до
    паузы: транспортный ``MailboxUnavailable`` (переподключение с курсором,
    «Молчит» через час) и нечитаемый файл пароля. Они — названная граница
    ``D-11-16`` п. 1. Одно исключение из правила, намеренное: временный отказ
    входа RFC 5530 ``[UNAVAILABLE]`` до плана тоже ронял процесс, а теперь
    адаптер отдаёт его как ``MailboxUnavailable``. Это единственный удержанный
    отказ без строки журнала: он того же рода, что недоступный сервер, и виден
    так же — «Молчит» через час и строкой процесса «недоступен». Причина, велящая
    править пароль, была бы для него хуже, чем отсутствие строки. Текст
    исключения ни в строку процесса, ни в лог новой ветки не идёт — только имя
    класса и код: в тексте бывают DSN и ответ сервера.

    **Отказ входа лечимый.** ``mail.login_refused`` вне ``PERMANENT_FAILURES``:
    пароль читается заново на каждом проходе, отказ не оставляет состояния,
    выключающего ящик, и первый проход после исправления файла пароля ставит
    отметку успеха. «Повтор» у процесса без очереди — следующий опрос, и он же
    детектор излечения; «перестать опрашивать ящик» дало бы молчащий канал до
    перезапуска процесса после починки.

    **Пауза — ровно там, где появилась запись в журнал.** Поимки новой ветки
    считает свой счётчик ``contained``, и пауза интервала опроса идёт при
    ``len(boxes) != 1 or contained``. IDLE достигается только на успехе, так что
    без паузы единственный ящик с удержанным отказом переподключался бы горячим
    циклом, и строка журнала на каждый виток залила бы журнал. Условие намеренно
    УЖЕ, чем «любой отказ»: 30 с после обрыва IDLE у единственного ящика
    (Pitfall 3, самый частый ``MailboxUnavailable``) задержали бы письма, а этого
    ``D-11-05`` не касается. Прежние ветки строк журнала не пишут, и заливать
    журнал им нечем; их собственный горячий цикл у единственного ящика снят
    паузой переподключения — следующий абзац.

    **Пауза переподключения единственного ящика (``D-11-41``, решение владельца
    11).** До плана ``11-28`` транспортный ``MailboxUnavailable`` (отказ
    подключения, обрыв, а с плана ``11-24`` ещё и временный отказ входа
    ``[UNAVAILABLE]``) и нечитаемый файл пароля у единственного ящика
    переподключались без паузы: новое соединение и запрос ``app.mailbox_list()``
    на каждом витке, десятки тысяч витков за несколько секунд. Теперь счёт
    ``reconnect_streak`` таких витков подряд живёт между витками, и пауза перед
    следующим — :func:`_ingest_reconnect_pause`: 1, 2, 4, 8, 16 с, дальше
    интервал опроса. **Сброс** — соединение, доказавшее себя: опрос дошёл до
    :func:`_ingest_mark_polled` (обход всех папок без отказа) И после него либо IDLE
    вернулся штатно, либо прожил ``_INGEST_IDLE_PROVEN_SECONDS`` до обрыва. Отказ ДО
    отметки (подключение, ``[UNAVAILABLE]``, нечитаемый пароль) счёт наращивает.
    Обычный обрыв IDLE — после долгого ожидания — даёт счёт 1 и паузу в 1 с:
    обычный обрыв не стоит человеку 30 с задержки писем, а свойство 3 адаптера
    (переподключение с курсором) по-прежнему описывает цикл — с секундой вместо
    горячего повтора. **Мгновенный обрыв IDLE** (сервер рвёт соединение на самой
    команде, WR-G01 ревью закрытия разрыва) счёт не сбрасывает, а наращивает, как
    любой отказ: иначе успешный опрос перед ним обнулял бы экспоненту на каждом
    витке, и ящик входил бы к провайдеру раз в секунду бесконечно — горячий цикл,
    снятый для прочих отказов, остался бы ровно у этого. Ноль паузы остался у
    штатного возврата из IDLE, как было.
    Удержанный отказ (``contained``) и несколько ящиков остались на 30 с: у
    ``contained`` пауза — предел числа строк журнала (не больше одной за 30 с,
    цена ниже), и экспонента его только ослабила бы; при нескольких ящиках IDLE
    не применяется вовсе, и интервал опроса — их обычный ритм.

    **Объём журнала — цена, названная числом.** Не больше строки за
    ``_INGEST_POLL_SECONDS`` = 30 с на ящик с удержанным отказом: 2 880 строк в
    сутки и до 86 400 за ``RETENTION`` (30 суток). План ``11-10`` замерил
    ``contour_health`` на 74 000 строк журнала и 30 839 событиях за
    0.844–0.879 с при бюджете 7.5 с (``11-10-SUMMARY.md`` § 3): один сломанный
    ящик — порядок замеренного верха, несколько — уже выше замера. Механики сверх
    этого нет намеренно: дедупликацию и предел для журнала владелец отверг
    («больше механики, чем нужно v1», ``D-11-17``).
    """
    from corecrm.adapters import imap_client

    banner_shown = False
    # Отказы единственного ящика подряд — между витками (докстрока, абзац о паузе
    # переподключения). Живёт вне витка: иначе каждый виток начинал бы с нуля.
    reconnect_streak = 0
    while True:
        boxes = await _ingest_mailboxes(db)
        if not boxes:
            # Объявленное отсутствие, не исключение: пустой app.mailbox —
            # легальное состояние контура до онбординга первого ящика.
            _say("ingest: ящиков нет, жду конфигурацию (app.mailbox пуст или всё выключено)")
            if once:
                return 0
            reconnect_streak = 0
            for _ in range(_INGEST_POLL_SECONDS):
                if stop.is_set():
                    return 0
                await asyncio.sleep(1)
            continue

        if not banner_shown:
            await _ingest_banner(db, boxes)
            banner_shown = True

        failures = 0
        contained = 0
        # Опрос дошёл до отметки успеха — первое условие сброса счёта отказов подряд
        # (второе — IDLE после него не умер раньше порога, ниже).
        polled = False
        # Отказ транспорта (в том числе [UNAVAILABLE]) или нечитаемый пароль —
        # наращивает его. Удержанный отказ (`contained`) — ни то ни другое: у него
        # своя пауза, интервал опроса.
        refused = False
        # Момент входа в IDLE: обрыв раньше порога соединения не доказал (WR-G01).
        idle_entered: float | None = None
        for box in boxes:
            if stop.is_set():
                break
            password = _ingest_password(box.password_file)
            if password is None:
                failures += 1
                refused = True
                _say(
                    f"ingest: пароль ящика {box.address} не прочитан"
                    f" ({box.password_file}) — ящик пропущен"
                )
                log.warning("ingest.password.unreadable", address=box.address)
                continue
            config = imap_client.MailboxConfig(
                host=box.imap_host,
                port=box.imap_port,
                security=box.imap_security,
                username=box.username,
                password=password,
            )
            try:
                with imap_client.open_mailbox(config) as session:
                    rules = await _ingest_noise_rules(db, box.tenant_id)
                    for folder in box.folders:
                        if stop.is_set():
                            break
                        await _ingest_folder(db, session, box, folder, rules, stop)
                    if not stop.is_set():
                        # Обход ВСЕХ папок завершился без отказа — опрос удался,
                        # были письма или нет (`_MAIL_POLL_SUCCESS_SQL`). Сюда не
                        # доходит ни отказ сокета (`MailboxUnavailable` ниже), ни
                        # отказ входа и иной отказ ящика (граница ящика ниже), ни
                        # нечитаемый пароль (`continue` выше), ни обход,
                        # прерванный SIGTERM: прерванный опрос успехом не является.
                        # Своя транзакция ПОСЛЕ последней транзакции курсора: убитый
                        # между ними процесс недоотметит успех, но не припишет его.
                        await _ingest_mark_polled(db, box)
                        polled = True
                    if not once and len(boxes) == 1 and not stop.is_set():
                        # IDLE по INBOX единственного ящика: письма приезжают
                        # событием, а не раз в _INGEST_POLL_SECONDS. При
                        # нескольких ящиках IDLE держал бы одно соединение и
                        # морил остальные — тогда поллинг с паузой ниже.
                        idle_entered = time.monotonic()
                        session.idle_wait()
            except imap_client.MailboxUnavailable as gone:
                failures += 1
                refused = True
                # Единственная стратегия восстановления — reconnect с курсором
                # из БД (докстрока адаптера): следующий виток цикла соединится
                # заново и продолжит с last_uid — у единственного ящика после
                # паузы переподключения (докстрока функции).
                _say(
                    f"ingest: ящик {box.address} недоступен ({gone}) — переподключусь, курсор в БД"
                )
                log.warning("ingest.mailbox.unavailable", address=box.address, error=str(gone))
            except Exception as failed:
                # Граница ящика (докстрока функции): отказ этого ящика не уносит
                # почту остальных тенантов. Строка журнала — своему тенанту, текст
                # исключения не берётся ни сюда, ни в лог: только класс и код.
                failures += 1
                contained += 1
                failure = _ingest_failure_of(failed)
                await journal_failure(
                    journal, box.tenant_id, component=_INGEST_COMPONENT, failure=failure
                )
                _say(
                    f"ingest: ящик {box.address} отказал ({failure.code}) — пропущен,"
                    " следующий проход попробует снова"
                )
                log.error(
                    "ingest.mailbox.failed",
                    address=box.address,
                    tenant=str(box.tenant_id),
                    code=failure.code,
                    error=type(failed).__name__,
                )

        if once:
            return 1 if failures else 0
        if stop.is_set():
            _say("ingest: SIGTERM — цикл завершён, курсор в БД")
            return 0
        if len(boxes) != 1:
            reconnect_streak = 0
        else:
            # Сброс — только соединением, доказавшим себя (докстрока функции): опрос
            # дошёл до отметки, и IDLE после него вернулся штатно (отказа нет) либо
            # прожил порог до обрыва. Мгновенный обрыв IDLE — отказ без сброса
            # (WR-G01): успешный опрос перед ним иначе обнулял бы экспоненту на
            # каждом витке. Порядок несущий: сброс ДО счёта отказа, поэтому обычный
            # обрыв IDLE даёт счёт 1 — паузу в одну секунду.
            proven = polled and (
                not refused
                or (
                    idle_entered is not None
                    and time.monotonic() - idle_entered >= _INGEST_IDLE_PROVEN_SECONDS
                )
            )
            if proven:
                reconnect_streak = 0
            if refused:
                reconnect_streak += 1
        pause = (
            _INGEST_POLL_SECONDS
            if len(boxes) != 1 or contained
            else _ingest_reconnect_pause(reconnect_streak)
        )
        for _ in range(pause):
            if stop.is_set():
                return 0
            await asyncio.sleep(1)


async def _ingest_serve(*, once: bool) -> int:
    from corecrm.adapters.db.uow import Database

    try:
        db = Database()
    except RuntimeError as bad:
        # Отказ КОНФИГУРАЦИИ, а не сбой — тот же EX_CONFIG, что у воркера.
        _say(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()
    stop = _install_stop_flag()
    try:
        return await _ingest_cycles(db, once=once, stop=stop, journal=_contour_journal(db))
    finally:
        await db.close()


def _cmd_ingest(args: argparse.Namespace) -> int:
    """Поднять приём почты.

    Цикл событий создаётся так же, как в `_cmd_serve`, и по той же причине:
    асинхронный psycopg на Windows требует SelectorEventLoop. DSN — только из
    окружения (как у serve): строка подключения — выбор роли, часть модели
    безопасности, а не параметр вызова.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(_ingest_serve(once=args.once), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_ingest_serve(once=args.once))


# ------------------------------------------------------------------ tgingest
#
# Приём мессенджера (план 07-11): `corecrm tgingest` — долгоживущий цикл
# `getUpdates` с курсором платформы. Точный близнец `corecrm ingest`, включая
# довод про отсутствие секции `ports` в compose: процессу нечего слушать, он
# сам ходит наружу.
#
# ПОЧЕМУ ОПРОС, А НЕ ВЕБХУК — прескриптивно и с ценой. Контур заказчика стоит
# внутри его периметра; входящее соединение из интернета в контур с данными
# клиентов противоречит центральной ценности продукта. Цена long polling — свой
# процесс с курсором, и она заплачена сознательно.
#
# ЧЕМ ЭТОТ ПРОЦЕСС ОТЛИЧАЕТСЯ ОТ ПОЧТОВОГО
# ----------------------------------------
#
#   что            почта (`corecrm ingest`)      канал (`corecrm tgingest`)
#   -------------  ----------------------------  ---------------------------
#   курсор         `app.mail_cursor` в БД        `offset` ПЛАТФОРМЫ; наш
#                  (UIDVALIDITY + last_uid)      экземпляр — только память
#                                                процесса, подтверждение
#                                                едет следующим запросом
#   потеря         невозможна: IMAP хранит       возможна: платформа хранит
#                  письмо до удаления            непринятое не дольше суток
#   конфиг         `app.mailbox_list()`          `app.messenger_channel_list()`
#   секрет         `password_file`               `token_file`
#   ожидание       IDLE по INBOX                 long polling самой платформы
#
# КУРСОР ЖИВЁТ У ПЛАТФОРМЫ, И ЭТО НЕ ЭКОНОМИЯ НА ТАБЛИЦЕ. `getUpdates(offset)`
# по контракту Bot API означает «всё, что до offset, я принял» — то есть
# подтверждение приёма и есть продвижение курсора, и другого места, где он
# может лежать честно, не существует: наша копия в БД была бы вторым домом
# факта, которым владеет чужой сервер. Отсюда порядок: цепочка → commit →
# только потом `offsets[key]`. Наоборот — значит подтвердить приём того, что в
# базу не легло, и потерять входящее БЕЗВОЗВРАТНО.

#: Ограничение ПРОДУКТА, объявляемое заранее, а не обнаруживаемое у заказчика.
#:
#: Первоисточник дословно: «Incoming updates are stored on the server until the
#: bot receives them either way, but they will not be kept longer than 24
#: hours» (``core.telegram.org/bots/api``). У почты такого нет: IMAP хранит
#: письмо. Значит `CHAN-02` («сбой не теряет входящее») для мессенджера
#: выполним ТОЛЬКО в пределах суток, и это записано тремя домами одного текста:
#: докстрока команды, баннер старта и учёт фазы (`07-VERIFICATION.md`, план
#: `07-17`). Первые два стоят под узлом
#: `test_tgingest_declares_the_day_limit_in_the_docstring_and_in_the_banner`.
TG_RETENTION_NOTICE: Final = (
    "платформа хранит непринятые входящие не дольше 24 часов: простой процесса"
    " дольше суток теряет входящие БЕЗВОЗВРАТНО. У почты этого нет (IMAP хранит"
    " письмо), поэтому CHAN-02 для мессенджера выполним только в пределах суток."
)

#: Пауза прохода, когда включённых каналов нет вовсе, секунды. Ждём
#: конфигурацию — ровно как почтовый цикл ждёт первый ящик.
_TG_IDLE_SECONDS: Final = 15

#: Как часто вторая и третья точки эмиссии повторяют строку заглушки для ОДНОГО
#: канала, секунды.
#:
#: Число, а не «на каждый оборот»: цикл приёма оборачивается каждые несколько
#: секунд, и заглушённый канал утопил бы второй дом заглушки в себе — то есть
#: уничтожил бы ровно ту полноту, ради которой этот дом ведётся. Строка пишется
#: на СМЕНУ состояния (набор действующих причин изменился) либо по этому
#: интервалу; час выбран как масштаб смены дежурства, а не как красивое число.
_TG_STUB_REPEAT_SECONDS: Final = 3600

#: Конфиг каналов ВСЕХ тенантов — через объявленную definer-дверь ревизии 0027.
#: Прямого `select` у процесса нет по построению: без tenant-GUC роль
#: приложения видит ноль строк.
_TG_CHANNELS_SQL: Final = (
    "select tenant_id, channel, token_file, forbidden_by_law, last_seen_at"
    " from app.messenger_channel_list()"
)

#: Отметка наблюдения. Тенант в предикате не назван — его ставит RLS; грант
#: колоночный (`update (last_seen_at)`), поэтому включить себе канал этой
#: дорогой процесс не может.
_TG_TOUCH_SQL: Final = "update app.messenger_channel set last_seen_at = now() where channel = %s"

#: СНЯТИЕ отметки — второй писатель того же наблюдения (`WR-01`).
#:
#: Тот же колоночный грант `update (last_seen_at)`, тот же предикат по RLS:
#: нового рубежа не заводится, и границу «наблюдение пишет процесс» ревизия
#: `0026` уже провела ровно здесь.
_TG_FORGET_SQL: Final = "update app.messenger_channel set last_seen_at = null where channel = %s"

#: Отметка УСПЕШНОГО ОПРОСА канала (ревизия ``0041``, ``CHAN-12``) — ВТОРАЯ
#: величина рядом с ``last_seen_at``, и их две, а не одна, НАМЕРЕННО.
#:
#: * ``last_seen_at`` — «платформа ОТВЕТИЛА»: ставится сразу после ``getUpdates``,
#:   до разбора апдейтов (:data:`_TG_TOUCH_SQL`);
#: * ``last_success_at`` — «НАШ опрос завершился без отказа»: платформа ответила,
#:   И каждый принятый апдейт лёг в базу, И курсор продвинут. Ставится в конце
#:   прохода по каналу (:func:`_tg_mark_success`).
#:
#: Расходятся они в двух измеренных случаях. (1) Цепочка записи отказала на
#: апдейте (``tgingest.chain.failed``): платформа отвечает на каждом проходе,
#: ``last_seen_at`` свеж, а апдейт выдаётся снова и снова и в историю не
#: ложится — ``last_success_at`` стоит, и канал, дырявящий историю, виден
#: молчащим. (2) Платформа отвергла токен: ``last_seen_at`` СНИМАЕТСЯ
#: (:data:`_TG_FORGET_SQL`, ``WR-01``), а ``last_success_at`` хранит момент
#: последнего настоящего успеха — это история, а не состояние, и стирать её
#: нечем и незачем. На ``429`` сегодня НЕ двигается ни одна: отметка ответа стоит
#: после ВОЗВРАТА ``get_updates``, а ``429`` поднимается ``TelegramRejected`` с
#: ``retry_after`` раньше неё. Если ответ платформы когда-нибудь начнут отмечать
#: на любом её ответе, ``429`` станет третьим случаем расхождения.
#:
#: ``now()`` сервера базы, тенант ставит RLS, грант колоночный
#: (``update (last_success_at)``) — та же дисциплина, что у ``last_seen_at``.
_TG_SUCCESS_SQL: Final = (
    "update app.messenger_channel set last_success_at = now() where channel = %s"
)


@dataclass(frozen=True)
class _ChannelRow:
    """Строка app.messenger_channel_list(): конфиг одного канала одного тенанта.

    ``token_file`` — ПУТЬ, а не значение: колонки со значением токена в схеме
    нет и не будет (`0026`). ``forbidden_by_law`` приезжает ЗНАЧЕНИЕМ, а не
    фильтруется дверью: запрет по праву есть причина заглушки, а заглушку
    положено показать и записать, а не молча пропустить строку.
    """

    tenant_id: uuid.UUID
    channel: str
    token_file: str | None
    forbidden_by_law: bool
    last_seen_at: datetime | None


@dataclass
class _TgIngestState:
    """Состояние ПРОЦЕССА приёма между проходами. Курсор — здесь и только здесь.

    Не dataclass ради красоты: три словаря, разложенные по аргументам цикла,
    разъехались бы при первом же добавлении четвёртого, а «перезапуск процесса»
    в узле выражается ровно одним действием — новым экземпляром.
    """

    #: Курсор платформы по каналу: какой ``offset`` уедет следующим запросом.
    offsets: dict[tuple[uuid.UUID, str], int] = field(default_factory=dict)

    #: Каналы, у которых уже проверено отсутствие вебхука в этом процессе.
    greeted: set[tuple[uuid.UUID, str]] = field(default_factory=set)

    #: Когда и с какими причинами последний раз писалась строка заглушки.
    stubbed: dict[tuple[uuid.UUID, str], tuple[float, tuple[str, ...]]] = field(
        default_factory=dict
    )


async def _tg_channels(db: Database) -> list[_ChannelRow]:
    """Каналы всех тенантов — кросс-тенантно, через объявленную дверь.

    Форма и довод — ``_ingest_mailboxes`` дословно: нулевой тенант в GUC
    означает «ни один», поэтому транзакция физически не может прочитать ничего,
    кроме двери.
    """
    async with db.unit_of_work(_ingest_actor(_INGEST_NO_TENANT)) as uow:
        cursor = await uow.execute(_TG_CHANNELS_SQL)
        rows = await cursor.fetchall()
    return [
        _ChannelRow(
            tenant_id=row[0],
            channel=str(row[1]),
            token_file=None if row[2] is None else str(row[2]),
            forbidden_by_law=bool(row[3]),
            last_seen_at=row[4],
        )
        for row in rows or []
    ]


def _tg_secret_present(token_file: str | None) -> bool:
    """Секрет канала лежит на месте и не пуст.

    Пустой файл — ОТДЕЛЬНОЕ состояние, а не отсутствие: обёртка контура создаёт
    файл секрета заготовкой (токен выдаёт платформа, продукт его не
    придумывает), и до того, как администратор положит туда токен, канал обязан
    остаться `not_configured` — заглушённым с исполнимым советом, а не
    сломанным процессом.
    """
    if not token_file:
        return False
    try:
        return bool(Path(token_file).read_text("utf-8").strip())
    except (OSError, ValueError):
        # `UnicodeDecodeError` — подкласс `ValueError`, не `OSError`. Файл
        # секрета с одним «лишним» байтом иначе давал бы трассировку вместо
        # заглушки `not_configured` с исполнимым советом (`IN-02` ревью фазы 7).
        return False


def _tg_stub_reasons(row: _ChannelRow) -> tuple[ChannelStubReason, ...]:
    """ВСЕ действующие причины заглушки этого канала у этого тенанта.

    ``enabled`` спрашивается у СЕКРЕТА, а не у колонки: дверь уже отфильтровала
    выключенные каналы, и единственное, что отличает «включён» от «включён, но
    работать нечем», — наличие токена.

    ``reachable=True`` передаётся НЕ от знания, а от его отсутствия, и это тот
    же довод, что записан у команды `telegram.send`. Недостижимость платформы
    наблюдается процессом и уезжает СВОЕЙ строкой лога
    (``tgingest.channel.unavailable``), а не причиной `blocked_in_region`:
    причина «сеть не пускает» есть вывод ИЗМЕРЕНИЯ (план `07-02`, и то
    измерение ХОЛОСТО), а один таймаут измерением не является. Производителя у
    этой причины на данном пути нет, и заводить его молча значило бы выдать
    моргание сети за вердикт о регионе.
    """
    return stub_reasons(
        channel_of(row.channel),
        enabled=_tg_secret_present(row.token_file),
        forbidden_by_law=row.forbidden_by_law,
        reachable=True,
    )


def _tg_stub_is_due(
    row: _ChannelRow,
    reasons: tuple[ChannelStubReason, ...],
    *,
    seen: dict[tuple[uuid.UUID, str], tuple[float, tuple[str, ...]]],
) -> bool:
    """Пора ли писать строку заглушки: смена состояния либо объявленный интервал."""
    key = (row.tenant_id, row.channel)
    keys = tuple(reason.value for reason in reasons)
    now = time.monotonic()
    previous = seen.get(key)
    if previous is not None and previous[1] == keys and now - previous[0] < _TG_STUB_REPEAT_SECONDS:
        return False
    seen[key] = (now, keys)
    return True


async def _tg_touch_channel(db: Database, row: _ChannelRow) -> None:
    """Отметить наблюдение: платформа ОТВЕТИЛА.

    Пишется на каждом успешном ответе, были апдейты или нет: отметка отвечает на
    вопрос «канал живой?», а не «приходили ли сообщения». Без этого писателя
    ветка Экрана 26 «Подключён · последнее сообщение …» непроизводима вовсе.
    """
    async with _ingest_uow(db, row.tenant_id) as uow:
        await uow.execute(_TG_TOUCH_SQL, (row.channel,))


async def _tg_forget_channel(db: Database, row: _ChannelRow) -> None:
    """Снять наблюдение: процесс наблюдил, что канал РАБОТАТЬ НЕ МОЖЕТ (`WR-01`).

    **Зачем второй писатель вообще существует.** До него писатель у отметки был
    один и только ВЫСТАВЛЯЛ её. Значит конъюнкция
    :func:`~corecrm.app.messenger.stub.channel_is_working` отвечала на вопрос
    «платформа отвечала КОГДА-НИБУДЬ», а докстрока и `D48` читали её как «канал
    работает». Отказ достижим на живом контуре: один успешный проход → ротация
    токена либо очистка файла секрета → процесс на каждом проходе пишет
    ``not_configured``, а Экран 26 говорит «Подключён» и даёт поле для набора
    текста, который никуда не уйдёт. Это тот же разъезд, который `D48` объявил
    закрытым, только достижимый после ротации.

    **Срока годности отметке НЕ заводится, и это выбор, а не упущение.** Окно
    (``last_seen_at > now() - STALE_AFTER``) ввело бы число, которого никто не
    выбирал: период цикла приёма — не то же, что порог доверия к наблюдению, и
    выводить второе из первого нечем. Второй писатель не вводит ни числа, ни
    рубежа.

    **Снимается НЕ на любом отказе, и это несущее различение.** Оно уже живёт в
    таксономии клиента: ``TelegramRejected`` значит «платформа ответила и
    отвергла», ``TelegramUnreachable`` — «до платформы не дошли» (таймаут, DNS,
    TLS, 5xx). Во втором случае процесс не наблюдал НИЧЕГО и снимать чужое
    наблюдение не вправе — иначе моргание сети переводило бы экран в
    ``not_configured``, то есть в причину с исходом ``admin``, которую
    администратор починить не может, потому что чинить нечего.
    """
    async with _ingest_uow(db, row.tenant_id) as uow:
        await uow.execute(_TG_FORGET_SQL, (row.channel,))


async def _tg_mark_success(db: Database, row: _ChannelRow) -> None:
    """Отметить УСПЕШНЫЙ ОПРОС канала: проход по нему завершился без отказа.

    Пишется и тогда, когда апдейтов не было: величина про то, что опрос
    состоялся, а не про то, что пришло сообщение (``CHAN-12``). Почему она не
    совпадает с ``last_seen_at`` и когда они расходятся — :data:`_TG_SUCCESS_SQL`.
    """
    async with _ingest_uow(db, row.tenant_id) as uow:
        await uow.execute(_TG_SUCCESS_SQL, (row.channel,))


def _tg_is_a_refusal_of_the_token(broken: Exception) -> bool:
    """Отказ платформы, означающий «этим ботом работать нельзя».

    ``retry_after`` исключает 429: «канал попросил подождать» — состояние того
    же отказа, а не отказ БОТУ, и так это и объявлено в докстроке
    :class:`~corecrm.adapters.telegram_client.TelegramError`. Пауза, принятая
    за отзыв токена, стирала бы наблюдение у работающего канала.
    """
    from corecrm.adapters import telegram_client

    return isinstance(broken, telegram_client.TelegramRejected) and broken.retry_after is None


def _tgingest_stub(
    row: _ChannelRow, reasons: tuple[ChannelStubReason, ...], *, state: _TgIngestState
) -> None:
    """ВТОРАЯ точка эмиссии заглушки (``STUB_EMISSION_SITES[1]``).

    Канал тенанта заглушён ⇒ цикл в платформу НЕ ходит и пишет строку со всеми
    действующими причинами. Единственный писатель строки — `emit_channel_stub`;
    прямого ``log.warning("channel.stub", …)`` здесь нет и быть не должно
    (продуктовый гейт `tests/integration/test_channel_stub.py`).
    """
    if not _tg_stub_is_due(row, reasons, seen=state.stubbed):
        return
    emit_channel_stub(channel_of(row.channel), reasons, log=log)


async def _tgingest_probe(row: _ChannelRow, *, state: _TgIngestState, transport: Any) -> str:
    """Фактическое состояние канала одной строкой — для баннера.

    Баннер печатает ФАКТ, а не намерение (форма релея): «платформа отвечает» —
    это состоявшийся вызов, а не предположение по конфигу. Здесь же
    выполняется `assert_no_webhook()`: `getUpdates` и вебхук взаимоисключающи, и
    без ранней проверки симптом «канал молчит» необъясним.
    """
    from corecrm.adapters import telegram_client

    try:
        async with telegram_client.TelegramClient(
            Path(str(row.token_file)), transport=transport
        ) as channel:
            me = await channel.get_me()
            await channel.assert_no_webhook()
    except telegram_client.TelegramError as broken:
        return f"платформа НЕ отвечает: {type(broken).__name__} ({broken})"
    except (OSError, ValueError) as unreadable:
        # Имя класса, а не текст: `str(OSError)` несёт имя файла, то есть
        # ровно то значение, которое колонка `token_file` и хранит. Строка
        # уезжает в stdout контейнера и в `docker compose logs` (`T-07-18-01`).
        return f"секрет не прочитан ({type(unreadable).__name__})"
    state.greeted.add((row.tenant_id, row.channel))
    name = me.get("username") or me.get("id")
    return f"платформа отвечает (@{name}), вебхука нет"


async def _tgingest_banner(
    rows: list[_ChannelRow], *, state: _TgIngestState, transport: Any = None
) -> None:
    """Стартовый баннер: сколько каналов, у скольких тенантов, что с платформой."""
    tenants = {row.tenant_id for row in rows}
    _say(f"tgingest: включённых каналов {len(rows)} у тенантов: {len(tenants)}")
    _say(f"tgingest: {TG_RETENTION_NOTICE}")
    for row in rows:
        reasons = _tg_stub_reasons(row)
        if reasons:
            named = ", ".join(reason.value for reason in reasons)
            _say(
                f"tgingest:   {row.channel} / {row.tenant_id}: заглушён ({named})"
                " — в платформу не хожу"
            )
            continue
        fact = await _tgingest_probe(row, state=state, transport=transport)
        _say(
            f"tgingest:   {row.channel} / {row.tenant_id}:"
            f" секрет {_shown_path(row.token_file)}, {fact}"
        )
        # Сутки берутся у ЕДИНСТВЕННОГО дома числа (`session.SESSION_WINDOW`):
        # окно сессии найдено у двух платформ, и одна из двух цитат — ровно эта,
        # про хранение непринятых апдейтов. Второе объявление той же
        # длительности разошлось бы с первым молча, поэтому его здесь нет; узел
        # `test_tgingest_takes_the_day_from_the_single_home_of_the_number`
        # зовёт прибор плана 07-05 и краснеет на любом втором доме.
        if row.last_seen_at is not None and datetime.now(UTC) - row.last_seen_at > SESSION_WINDOW:
            _say(
                f"tgingest:   ВНИМАНИЕ: простой канала длился дольше суток"
                f" (последний ответ платформы {row.last_seen_at:%Y-%m-%d %H:%M} UTC)"
                " — входящие за это время платформа удалила безвозвратно"
            )


async def _tgingest_channel(
    db: Database,
    row: _ChannelRow,
    *,
    state: _TgIngestState,
    stop: threading.Event,
    transport: Any = None,
) -> int | None:
    """Один проход по одному каналу. ``None`` — канал недоступен (не отказ процесса).

    **Порядок несущий:** `getUpdates` → разбор → `record_message` в транзакции
    процесса → COMMIT → и только потом продвижение курсора. Продвинуть курсор
    раньше значит подтвердить платформе приём того, что в базу не легло;
    позже — значит в худшем случае перечитать, а повтор гасит ограничение
    ``(tenant_id, channel, external_key)``.
    """
    from corecrm.adapters import telegram_client
    from corecrm.app.messenger import ingest as messenger_ingest
    from corecrm.app.messenger.parse import MalformedUpdate, parse_update

    key = (row.tenant_id, row.channel)
    try:
        async with telegram_client.TelegramClient(
            Path(str(row.token_file)), transport=transport
        ) as channel:
            if key not in state.greeted:
                await channel.assert_no_webhook()
                state.greeted.add(key)
            updates = await channel.get_updates(offset=state.offsets.get(key))
            # Платформа ответила — отметка наблюдения, независимо от того, было
            # ли что принимать: она про живость канала, а не про поток.
            await _tg_touch_channel(db, row)
    except telegram_client.TelegramError as broken:
        log.warning(
            "tgingest.channel.unavailable",
            tenant=str(row.tenant_id),
            channel=row.channel,
            error=type(broken).__name__,
            reason=str(broken),
        )
        _say(f"tgingest: канал {row.channel} тенанта {row.tenant_id} недоступен: {broken}")
        # Отвергнутый токен — НАБЛЮДЕНИЕ отказа, недостижимая платформа — нет
        # (`WR-01`, разбор в `_tg_forget_channel`).
        if row.last_seen_at is not None and _tg_is_a_refusal_of_the_token(broken):
            await _tg_forget_channel(db, row)
        return None
    except (OSError, ValueError) as unreadable:
        # `reason` — ИМЯ КЛАССА, а не текст: `str(OSError)` несёт имя файла,
        # то есть значение колонки `token_file`, а строка лога уезжает в
        # `docker compose logs` (`T-07-18-01`, тот же класс, что `CR-01`).
        log.warning(
            "tgingest.channel.unavailable",
            tenant=str(row.tenant_id),
            channel=row.channel,
            error=type(unreadable).__name__,
            reason=type(unreadable).__name__,
        )
        # Секрет пропал между дверью и проходом: работать нечем, и это
        # наблюдение того же класса, что пустой файл в ветке заглушки.
        if row.last_seen_at is not None:
            await _tg_forget_channel(db, row)
        return None

    handled = 0
    for update in updates:
        if stop.is_set():
            break
        update_id = update.get("update_id")
        if not isinstance(update_id, int) or isinstance(update_id, bool):
            # Апдейт без номера курсором не адресуется вовсе: продвинуть его
            # нечем, и пропуск здесь единственный честный исход.
            log.warning("tgingest.update.unnumbered", tenant=str(row.tenant_id))
            continue
        try:
            parsed = parse_update(update, now=datetime.now(UTC))
        except MalformedUpdate as broken:
            # Курсор ДВИГАЕТСЯ, и цена названа: реплика пропущена. Не сдвинуть
            # значило бы упереться в неё навсегда — платформа перевыдаёт её
            # каждый проход, а всё, что за ней, теряется через сутки.
            log.warning(
                "tgingest.update.malformed",
                tenant=str(row.tenant_id),
                update_id=update_id,
                reason=str(broken),
            )
            state.offsets[key] = update_id + 1
            continue
        if parsed is not None:
            try:
                async with _ingest_uow(db, row.tenant_id) as uow:
                    await messenger_ingest.record_message(
                        uow,
                        tenant_id=row.tenant_id,
                        channel=row.channel,
                        parsed=parsed,
                        raw=update,
                    )
            except Exception as broken:
                # Цепочка не дошла до фиксации ⇒ курсор НЕ двигается и проход
                # по этому каналу обрывается ЗДЕСЬ. Продолжить со следующего
                # апдейта значило бы подтвердить платформе приём и этого тоже —
                # то есть потерять его безвозвратно.
                #
                # Отказ пойман по всей ширине намеренно: это граница ПРОЦЕССА, и
                # один сломавшийся тенант не имеет права уносить с собой каналы
                # остальных. Следующий проход попробует тот же апдейт снова;
                # если он ядовит, канал встанет и скажет об этом строкой — это
                # видно и чинится, в отличие от тихого пропуска.
                log.error(
                    "tgingest.chain.failed",
                    tenant=str(row.tenant_id),
                    channel=row.channel,
                    update_id=update_id,
                    error=type(broken).__name__,
                    reason=str(broken),
                )
                _say(
                    f"tgingest: цепочка канала {row.channel} тенанта {row.tenant_id}"
                    f" не дошла до фиксации на апдейте {update_id}: {broken}."
                    " Курсор не сдвинут, апдейт платформа выдаст снова"
                )
                return None
            # COMMIT случился на выходе из `async with` — и ТОЛЬКО ПОСЛЕ него
            # курсор считается продвинутым. Строка ниже и есть эта граница.
        state.offsets[key] = update_id + 1
        handled += 1
    if not stop.is_set():
        # Опрос канала ЗАВЕРШИЛСЯ: все принятые апдейты легли в базу, курсор
        # продвинут. Ни одна ветка отказа выше сюда не доходит — каждая
        # кончается `return None`; прерванный SIGTERM проход успехом не является.
        await _tg_mark_success(db, row)
    if handled:
        log.info(
            "tgingest.channel.done",
            tenant=str(row.tenant_id),
            channel=row.channel,
            updates=handled,
        )
    return handled


async def _tgingest_pass(
    db: Database,
    *,
    rows: list[_ChannelRow],
    state: _TgIngestState,
    stop: threading.Event,
    transport: Any = None,
) -> int:
    """Один проход по всем каналам. Возвращает число НЕДОСТУПНЫХ каналов.

    Вынесен из вечного цикла намеренно — по тому же доводу, что `relay_pass`:
    узлы зовут проход напрямую и проверяют состояние МЕЖДУ проходами, без гонок
    и без пауз.
    """
    failures = 0
    for row in rows:
        if stop.is_set():
            break
        reasons = _tg_stub_reasons(row)
        if reasons:
            _tgingest_stub(row, reasons, state=state)
            # Процесс спросил СЕКРЕТ и получил «работать нечем». Наблюдение,
            # снятое до ротации токена, иначе осталось бы вечным, и читающая
            # поверхность говорила бы «Подключён» про канал, о котором этот же
            # проход пишет `not_configured` (`WR-01`).
            if row.last_seen_at is not None:
                await _tg_forget_channel(db, row)
            continue
        if await _tgingest_channel(db, row, state=state, stop=stop, transport=transport) is None:
            failures += 1
    return failures


async def _tgingest_cycles(
    db: Database, *, once: bool, stop: threading.Event, transport: Any = None
) -> int:
    """Главный цикл: каналы → апдейты → пауза → снова."""
    state = _TgIngestState()
    banner_shown = False
    while True:
        rows = await _tg_channels(db)
        if not rows:
            # Объявленное отсутствие, не ошибка и не молчание: пустой
            # app.messenger_channel — легальное состояние контура до того, как
            # администратор включил канал (глагол включения строит план 07-18).
            _say("tgingest: включённых каналов нет, жду конфигурацию (app.messenger_channel пуст)")
            if once:
                return 0
            for _ in range(_TG_IDLE_SECONDS):
                if stop.is_set():
                    return 0
                await asyncio.sleep(1)
            continue

        if not banner_shown:
            await _tgingest_banner(rows, state=state, transport=transport)
            banner_shown = True

        failures = await _tgingest_pass(db, rows=rows, state=state, stop=stop, transport=transport)
        if once:
            return 1 if failures else 0
        if stop.is_set():
            _say("tgingest: SIGTERM — цикл завершён; неподтверждённое платформа выдаст снова")
            return 0


async def _tgingest_serve(*, once: bool) -> int:
    from corecrm.adapters.db.uow import Database

    try:
        db = Database()
    except RuntimeError as bad:
        _say_err(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()
    stop = _install_stop_flag()
    try:
        return await _tgingest_cycles(db, once=once, stop=stop)
    finally:
        await db.close()


def _cmd_tgingest(args: argparse.Namespace) -> int:
    """Поднять приём мессенджера.

    Приём идёт ТОЛЬКО исходящими соединениями: вебхука в закрытом контуре не
    бывает, поэтому секции `ports` у сервиса нет, а отсутствие чужого вебхука
    проверяется при старте.

    ОБЪЯВЛЕННОЕ ОГРАНИЧЕНИЕ ПРОДУКТА: платформа хранит непринятые входящие не
    дольше 24 часов: простой процесса дольше суток теряет входящие
    БЕЗВОЗВРАТНО. У почты этого нет (IMAP хранит письмо), поэтому CHAN-02 для
    мессенджера выполним только в пределах суток.

    Цикл событий создаётся так же, как в `_cmd_ingest`, и по той же причине:
    асинхронный psycopg на Windows требует SelectorEventLoop. DSN — только из
    окружения: строка подключения есть выбор роли, часть модели безопасности,
    а не параметр вызова.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(_tgingest_serve(once=args.once), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_tgingest_serve(once=args.once))


# -------------------------------------------------------------------- tgsend
#
# Отправка мессенджера (план 07-11): `corecrm tgsend` — долгоживущий цикл
# `claim → эффект → mark`. Форма скопирована у релея (`adapters/nats_relay.py`)
# вместе с доводом: приём уже стоит в дереве и работает.
#
# ОТДЕЛЬНЫЙ СЕРВИС, А НЕ ФЛАГ ПРИЁМА: у процессов разные причины падать и разные
# окна простоя, и объединение сделало бы простой отправки следствием простоя
# приёма — то есть недоступность платформы для ЧТЕНИЯ отменяла бы ответы
# человека, которые платформа приняла бы.
#
# НИ ОДНОГО `sleep` РАДИ ЛИМИТА. Лимит держит строка очереди: предикат забора
# читает таблицу, в которую пишут все отправители сразу, а пауза в цикле знает
# только про свой цикл. Пауза ниже — ПОЛЛИНГ пустой очереди (у релея
# `DEFAULT_POLL_SECONDS` ровно затем же): она не зависит ни от чата, ни от того,
# когда ушло прошлое сообщение.
#
# ПОРЯДОК «ЗАПИСЬ РАНЬШЕ МЕТКИ» ВЫБРАН ТАБЛИЦЕЙ ИСХОДОВ, А НЕ ВКУСОМ:
#
#   краш между отправкой и меткой   строка осталась `sending`, попытка
#                                   повторится (at-least-once, названо честно
#                                   планом 07-08); сторож вернёт её в очередь
#   краш между меткой и записью     сообщение ушло, а в истории его нет —
#                                   ХУЖЕ, потому что молчит
#
# Значит запись реплики идёт РАНЬШЕ метки, и обе — в одной транзакции (дверь
# пометки `security definer`, она исполнима внутри тенант-транзакции). Если
# запись всё же провалилась ПОСЛЕ фактической отправки, строка всё равно
# помечается `sent`: сообщение уже у клиента, истина важнее зеркала — тот же
# довод, которым `email.send` не роняет команду на отказе APPEND в Sent.

#: Пауза при ПУСТОМ заборе, секунды. Поллинг, а не лимитер — довод выше.
_TG_SEND_POLL_SECONDS: Final = 2.0

#: Как часто отправитель обходит тенантов в поисках строк, застрявших в полёте.
#:
#: Сторож нужен потому, что цена сериализации по чату названа честно: предикат
#: забора не отдаёт чат, пока в нём есть `sending`, и процесс, умерший между
#: забором и пометкой, держал бы чат навсегда (`D14`). Порог «сколько считать
#: застрявшей» живёт НЕ здесь, а в правиле (`outbound.STUCK_AFTER`): здесь
#: только частота обхода, и она про стоимость запроса, а не про правило.
_TG_SWEEP_SECONDS: Final = 300

#: Происхождение реплики, ушедшей из очереди: ЧЕЛОВЕК.
#:
#: Строку очереди кладёт единственная команда — `telegram.send`, а у неё
#: ``surfaces = {"api"}``: agent-поверхности нет ни у одного канала фазы, и это
#: локед-решение, которое держат три существующих гейта. Значит отправитель
#: реплики ровно одного вида, и событие обязано это назвать: литерал `system`
#: представил бы человеческий ответ системным, а предел глубины каскада
#: (`AGENT-11`) режет каскад именно по этому полю. Это ЕДИНСТВЕННОЕ место фазы,
#: где у реплики `actor_kind='human'`.
_TG_REPLY_ORIGIN: Final = EventOrigin(actor_kind="human")


@dataclass
class _TgSendState:
    """Состояние процесса отправки между проходами."""

    #: Когда и с какими причинами последний раз писалась строка заглушки.
    stubbed: dict[tuple[uuid.UUID, str], tuple[float, tuple[str, ...]]] = field(
        default_factory=dict
    )

    #: Когда последний раз обходили тенантов в поисках застрявших строк.
    swept_at: float | None = None


def _tgsend_stub(
    row: _ChannelRow, reasons: tuple[ChannelStubReason, ...], *, state: _TgSendState
) -> None:
    """ТРЕТЬЯ точка эмиссии заглушки (``STUB_EMISSION_SITES[2]``).

    Строка забрана, а канал заглушён ⇒ она не отправляется, событие заглушки
    пишется, сообщение уходит в ``failed``. Писатель тот же и единственный.
    """
    if not _tg_stub_is_due(row, reasons, seen=state.stubbed):
        return
    emit_channel_stub(channel_of(row.channel), reasons, log=log)


def _tgsend_config(channels: dict[tuple[uuid.UUID, str], _ChannelRow], row: Any) -> _ChannelRow:
    """Конфиг канала для забранной строки; отсутствие — это `not_configured`.

    Строка очереди могла быть положена, когда канал был включён, и дождаться
    момента, когда его выключили. Отсутствие в списке двери означает ровно это, и
    молчаливая отправка «по старой памяти» была бы обращением к каналу, который
    тенант отключил.
    """
    known = channels.get((row.tenant_id, row.channel))
    if known is not None:
        return known
    return _ChannelRow(
        tenant_id=row.tenant_id,
        channel=row.channel,
        token_file=None,
        forbidden_by_law=False,
        last_seen_at=None,
    )


async def _tgsend_record(db: Database, row: Any, *, result: Any, door: Any) -> None:
    """Реплика в ТУ ЖЕ сессию и пометка ``sent`` — в одной транзакции, запись раньше.

    Разбор ответа платформы идёт ТЕМ ЖЕ ``parse_update``, что и приём: ответ
    ``sendMessage`` есть объект ``Message``, и второй разбор был бы вторым домом
    формы — координата чата, ключ дедупа и момент реплики разъехались бы молча.
    """
    from corecrm.app.messenger import ingest as messenger_ingest
    from corecrm.app.messenger.parse import parse_update

    try:
        parsed = parse_update({"message": dict(result)}, now=datetime.now(UTC))
        if parsed is None:
            raise ValueError("платформа не вернула реплику, которую можно учесть")
        async with _ingest_uow(db, row.tenant_id) as uow:
            await messenger_ingest.record_message(
                uow,
                tenant_id=row.tenant_id,
                channel=row.channel,
                parsed=parsed,
                raw=dict(result),
                origin=_TG_REPLY_ORIGIN,
            )
            await outbound.mark(uow, row.id, outbound.SENT)
    except Exception as mirror:
        # ИСТИНА ВАЖНЕЕ ЗЕРКАЛА. Сообщение уже у клиента: оставить строку в
        # полёте значило бы запереть чат и однажды отправить сообщение второй
        # раз, а отменить его нечем. Отметка ставится, а расхождение истории с
        # фактом объявляется строкой — тихим оно не остаётся.
        log.error(
            "tgsend.record.failed",
            tenant=str(row.tenant_id),
            channel=row.channel,
            row_id=row.id,
            error=type(mirror).__name__,
            reason=str(mirror),
        )
        _say(
            f"tgsend: сообщение {row.id} ушло клиенту, но не легло в историю: {mirror}."
            " Строка помечена отправленной — повторная отправка была бы хуже"
        )
        await outbound.mark(door, row.id, outbound.SENT)


async def _tgsend_deliver(
    db: Database, row: Any, config: _ChannelRow, *, door: Any, transport: Any
) -> None:
    """Одна попытка: эффект и его исход. Единственное место внешнего эффекта."""
    from corecrm.adapters import telegram_client

    try:
        async with telegram_client.TelegramClient(
            Path(str(config.token_file)), transport=transport
        ) as channel:
            result = await channel.send_message(chat_id=int(row.chat_key), text=row.body)
    except telegram_client.TelegramError as broken:
        # Судьбу попытки решает ЕДИНСТВЕННЫЙ дом правила: предел, лестница и
        # пауза платформы принадлежат очереди, а не циклу.
        attempt = outbound.after_failure(
            attempts=row.attempts,
            platform_answered=isinstance(broken, telegram_client.TelegramRejected),
            retry_after=broken.retry_after,
        )
        log.warning(
            "tgsend.attempt.failed",
            tenant=str(row.tenant_id),
            row_id=row.id,
            attempts=row.attempts,
            state=attempt.state,
            error=type(broken).__name__,
        )
        await outbound.mark(door, row.id, attempt)
        return
    except (OSError, ValueError) as unusable:
        # Секрет пропал между проходами либо координата чата не число: до
        # платформы не дошли, и различение провалов у нас ровно одно.
        attempt = outbound.after_failure(attempts=row.attempts, platform_answered=False)
        log.warning(
            "tgsend.attempt.unusable",
            tenant=str(row.tenant_id),
            row_id=row.id,
            error=type(unusable).__name__,
            reason=str(unusable),
        )
        await outbound.mark(door, row.id, attempt)
        return

    await _tgsend_record(db, row, result=result, door=door)


async def _tgsend_sweep(db: Database, tenants: set[uuid.UUID], *, state: _TgSendState) -> None:
    """Обход тенантов в поисках строк, брошенных в полёте (`D14`).

    Ходит по тенантам, которых уже назвала дверь конфига: кросс-тенантной двери
    у этого запроса нет, потому что ревизии фазы розданы целиком, — и видимость
    ему даёт тенант-транзакция, как и записи реплик.
    """
    now = time.monotonic()
    if state.swept_at is not None and now - state.swept_at < _TG_SWEEP_SECONDS:
        return
    state.swept_at = now
    for tenant_id in sorted(tenants):
        async with _ingest_uow(db, tenant_id) as uow:
            returned = await outbound.requeue_stuck(uow)
        if returned:
            log.warning(
                "tgsend.stuck.requeued",
                tenant=str(tenant_id),
                rows=len(returned),
                first_id=returned[0],
            )
            _say(
                f"tgsend: вернул в очередь брошенные в полёте строки тенанта {tenant_id}:"
                f" {len(returned)} шт. — чат был заперт"
            )


async def _tgsend_pass(
    db: Database,
    door: Any,
    *,
    channels: dict[tuple[uuid.UUID, str], _ChannelRow],
    state: _TgSendState,
    transport: Any = None,
) -> int:
    """Один проход ``claim → эффект → mark``. Возвращает число обработанных строк.

    Вынесен из вечного цикла по тому же доводу, что ``relay_pass``: узлы зовут
    проход напрямую и проверяют состояние МЕЖДУ проходами.
    """
    rows = await outbound.claim(door, limit=outbound.CLAIM_BATCH)
    for row in rows:
        config = _tgsend_config(channels, row)
        reasons = _tg_stub_reasons(config)
        if reasons:
            _tgsend_stub(config, reasons, state=state)
            await outbound.mark(
                door,
                row.id,
                outbound.Attempt(
                    state=outbound.STATE_FAILED,
                    failure=outbound.FAILURE_CHANNEL_UNREACHABLE,
                ),
            )
            continue
        await _tgsend_deliver(db, row, config, door=door, transport=transport)
    return len(rows)


async def _tgsend_cycles(
    db: Database, door: Any, *, once: bool, stop: asyncio.Event, transport: Any = None
) -> int:
    """Главный цикл отправителя: конфиг → забор → эффект → пометка → пауза."""
    state = _TgSendState()
    banner_shown = False
    while True:
        rows = await _tg_channels(db)
        channels = {(row.tenant_id, row.channel): row for row in rows}
        if not banner_shown:
            tenants = {row.tenant_id for row in rows}
            _say(f"tgsend: включённых каналов {len(rows)} у тенантов: {len(tenants)}")
            _say(
                f"tgsend: батч {outbound.CLAIM_BATCH}, пауза пустой очереди"
                f" {_TG_SEND_POLL_SECONDS} с; лимит держит ОЧЕРЕДЬ, а не цикл"
            )
            banner_shown = True
        await _tgsend_sweep(db, {tenant_id for tenant_id, _key in channels}, state=state)

        handled = await _tgsend_pass(db, door, channels=channels, state=state, transport=transport)
        if once:
            return 0
        if stop.is_set():
            _say("tgsend: SIGTERM — цикл завершён; забранное без пометки вернёт сторож")
            return 0
        if handled == 0:
            await asyncio.sleep(_TG_SEND_POLL_SECONDS)


async def _tgsend_serve(*, once: bool) -> int:
    from psycopg import AsyncConnection

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.adapters.db.uow import Database

    try:
        db = Database()
    except RuntimeError as bad:
        _say_err(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()
    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    # Соединение ДВЕРЕЙ: autocommit и БЕЗ tenant-GUC, как у релея. Вся видимость
    # кросс-тенантного отправителя есть три двери ревизии 0027; прямого select к
    # очереди у него нет по построению.
    door = await AsyncConnection.connect(psycopg_dsn(get_settings().database_url), autocommit=True)
    try:
        return await _tgsend_cycles(db, door, once=once, stop=stop)
    finally:
        await door.close()
        await db.close()


def _cmd_tgsend(args: argparse.Namespace) -> int:
    """Поднять отправку мессенджера.

    Единственное место продукта, совершающее внешний эффект канала: команда
    `telegram.send` кладёт строку очереди и не делает больше ничего. Секции
    `ports` у сервиса нет — процессу нечего слушать.

    Ни одной константы лимита здесь не живёт: правило (окно, предел попыток,
    лестница отступа) целиком принадлежит `app/messenger/outbound.py`, а
    порядок и блокировки — телу двери `app.outbound_claim` ревизии 0027.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(_tgsend_serve(once=args.once), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_tgsend_serve(once=args.once))


# ---------------------------------------------------------------------- sweep
#
# Сметание сроков (план 10-15): `corecrm sweep` — периодический проход по
# тенантам с просроченными предпросмотрами импорта (`app.import_batch`).
#
# **Дом вызывающего ВЫБРАН здесь, а не отложен, и цена названа.** Урок 09-20
# дословен: функция сметания без периодического вызывающего — это D-09-28,
# долг с ценой. Кандидаты и их цена: (1) `relay` — работает в каждом контуре,
# но его предмет `outbox`, и сметание чужого предмета в нём не читается;
# (2) `serve` — сметание в HTTP-процессе делает срок зависящим от трафика;
# (3) своя подкоманда с периодом — свой предмет, свой лог, объявляется в
# `compose.yaml` рядом с прочими процессами. Выбрано (3): у предпросмотра нет
# процесса-приёмника, значит привязать сметание к чужому процессу значит
# повторить D-09-28 — у контура, где чужой процесс не поднят, сроки не
# сметаются вовсе, а узел-канарейка при этом позеленел бы. Платим: ещё один
# процесс в поставке и definer-дверь перечисления тенантов
# (`app.import_batch_expired_tenants`, ревизия 0037, форма `app.mailbox_list`).
#
# **Сметание сроков ТЕЛЕФОНИИ переехало сюда же** (план 12.1-13, критерий 6, D-09-28).
# Прежний дом — процесс `ari` — знал контуры из перечня АТС, и у контура БЕЗ
# поднятого приёмника (сид: 104 записи из 240 старше срока; заказчик, выключивший
# АТС) срок хранения не исполнялся вовсе. Здесь контуры называет своя дверь
# (`app.telephony_sweep_tenants`, ревизии 0049 и 0050), работы — три: ожидание записи
# старше `RECORDING_WAIT` → `no_recording`, срок хранения — обе дорожки, и (план
# 12.1-15, D-09-29) расшифровка, зависшая дольше `TRANSCRIPTION_WAIT` от момента
# заявки, → `queued` с событием присоединения заново. Первый проход — СРАЗУ, как у
# импорта (довод у `_sweep_cycles`).

#: Интервал между проходами сметания: частота ОБХОДА, а не правило. Правила живут в
#: домене и меряются часами (`imports.sweep.PREVIEW_TTL` — 24, `recording.RECORDING_WAIT` —
#: четыре) и сутками (`app.telephony_config.retention_days`), то есть десять минут мельче
#: самого мелкого правила на порядок, а стоит проход двух дверей и транзакции на контур
#: с работой.
_SWEEP_SECONDS: Final = 600

#: Как часто задача просыпается проверить флаг остановки: интервал держит охранный
#: возврат, тик держит отзывчивость на SIGTERM — ждать выключения десять минут
#: администратор не станет.
_SWEEP_TICK_SECONDS: Final = 2.0

#: Тенанты с просроченными предпросмотрами — через объявленную definer-дверь
#: (`SECURITY_DEFINER_FUNCTIONS`). Момент приезжает параметром: дверь и
#: проход обязаны мерить одним «сейчас».
_EXPIRED_TENANTS_SQL: Final = "select tenant_id from app.import_batch_expired_tenants(%s)"


async def _sweep_tenants(db: Database, *, now: datetime) -> list[uuid.UUID]:
    """Тенанты, у которых есть просроченное, — дверью, без tenant-GUC.

    Форма — `_ingest_mailboxes`: транзакция нулевого тенанта, в ней один вызов
    двери. Дверь — предфильтр по `expires_at`; правило «применённый не
    сметается» живёт одним домом в `app/imports/sweep.py`, и тенант, у
    которого просрочено только применённое, будет назван и тихо пройден.
    """
    async with db.unit_of_work(_ingest_actor(_INGEST_NO_TENANT)) as uow:
        cursor = await uow.execute(_EXPIRED_TENANTS_SQL, (now,))
        rows = await cursor.fetchall()
    return [uuid.UUID(str(row[0])) for row in rows or []]


async def _import_sweep(db: Database, *, now: datetime) -> tuple[uuid.UUID, ...]:
    """Один проход сметания по всем тенантам. Возвращает АДРЕСА сметённого.

    **`now` — ОДНО значение на проход, и передаётся ЯВНО** в дверь и в каждую
    тенант-транзакцию: две операции, взявшие «сейчас» порознь, померили бы
    разные моменты. Момент берётся по часам ПРОЦЕССА (`_sweep_cycles`).

    **Каждый тенант — своя транзакция `_ingest_uow`, и свой `try/except`.**
    Общая транзакция сделала бы независимость недостижимой: откат одного
    тенанта унёс бы сметание остальных. Отказ одного тенанта пишется своей
    строкой журнала и не роняет ни проход, ни процесс.

    **Пустой проход МОЛЧИТ.** Строка журнала пишется только при непустом
    исходе и называет число: журнал заказчика, наполненный записью ни о чём
    раз в интервал, перестаёт читаться.

    Транзакция открывается делегатом `_ingest_uow`: своя сборка актора была бы
    вторым местом, где задаётся `visibility_scope` (урок 09-19).
    """
    from corecrm.app.imports import sweep

    swept: list[uuid.UUID] = []
    for tenant_id in await _sweep_tenants(db, now=now):
        try:
            async with _ingest_uow(db, tenant_id) as uow:
                swept.extend(await sweep.sweep_expired_imports(uow, now=now))
        # Широкий перехват — ПРЕДМЕТ этой ветви: отказ одного тенанта не имеет
        # права унести остальных и не имеет права уронить процесс.
        except Exception as failure:
            log.error("sweep.imports.failed", tenant_id=str(tenant_id), error=repr(failure))

    if not swept:
        return ()
    log.info("sweep.imports.done", swept=len(swept))
    _say(f"sweep: просроченных предпросмотров импорта удалено {len(swept)}")
    return tuple(swept)


#: Тенанты с работой сметания телефонии — через объявленную definer-дверь ревизий ``0049`` и
#: ``0050`` (``SECURITY_DEFINER_FUNCTIONS``). Три момента параметрами: порог ожидания записи,
#: «сейчас» срока хранения и порог зависшей расшифровки — дверь и проход обязаны мерить одним
#: «сейчас».
_TELEPHONY_SWEEP_TENANTS_SQL: Final = (
    "select tenant_id from app.telephony_sweep_tenants(%s, %s, %s)"
)


async def _telephony_sweep_tenants(db: Database, *, now: datetime) -> list[uuid.UUID]:
    """Тенанты, у которых есть работа сметания телефонии, — дверью, без tenant-GUC.

    Форма — :func:`_sweep_tenants`: транзакция нулевого тенанта, один вызов двери. Пороги
    ожидания записи и зависшей расшифровки считаются ЗДЕСЬ из ``recording.RECORDING_WAIT`` и
    ``recording.TRANSCRIPTION_WAIT`` — числа правил остаются одним домом, а дверь получает
    готовые моменты (довод ревизии ``0049``). Дверь — предфильтр: тенант, у которого по
    правилу работы не оказалось, будет назван и тихо пройден.
    """
    from corecrm.app.telephony.recording import RECORDING_WAIT, TRANSCRIPTION_WAIT

    async with db.unit_of_work(_ingest_actor(_INGEST_NO_TENANT)) as uow:
        cursor = await uow.execute(
            _TELEPHONY_SWEEP_TENANTS_SQL,
            (now - RECORDING_WAIT, now, now - TRANSCRIPTION_WAIT),
        )
        rows = await cursor.fetchall()
    return [uuid.UUID(str(row[0])) for row in rows or []]


async def _telephony_sweep_tenant(
    db: Database, tenant_id: uuid.UUID, *, now: datetime
) -> tuple[int, int, int]:
    """Сметание телефонии ОДНОГО контура. ``(прервано ожиданий, удалено записей, возвращено)``.

    **Работы ТРИ, и каждая в своей транзакции ``_ingest_uow`` и своём ``try/except``.** Общая
    транзакция сделала бы независимость недостижимой: откат второй унёс бы первую. Строки
    журнала разные — «сломано хранилище» и «не видно тенанта» чинятся разными людьми.

    1. ожидание записи старше ``RECORDING_WAIT`` → ``no_recording``;
    2. срок хранения — обе дорожки (план ``12.1-13``);
    3. **расшифровка, зависшая дольше ``TRANSCRIPTION_WAIT`` от МОМЕНТА ЗАЯВКИ, → ``queued`` и
       событие присоединения заново** (план ``12.1-15``, критерий 15, ``D-09-29``). Без неё
       возврат звала только перевыдача сообщения: ушло сообщение из стрима — и звонок
       «Расшифровывается» навсегда. Вызов — :func:`~corecrm.app.telephony.recording.
       release_stuck_transcription` на каждого кандидата читателя ``stuck_transcriptions``;
       событие ложится в ``app.outbox`` той же транзакцией, в брокер его несёт ``relay``.

    **Почему дом — процесс ``sweep``, а не приёмник и не ``transcribe``** (``D-09-28``): приёмник
    знает контуры из перечня АТС, ``transcribe`` — из потока сообщений; у контура без АТС либо
    без входящих оба множества пусты, и сметание не сработало бы именно там, где нужно. Дверь
    ``app.telephony_sweep_tenants`` называет контуры по ДАННЫМ — звонкам, сроку хранения и
    моменту заявки.

    ``now`` — ОДНО значение на проход, приезжает явно (:func:`_sweep_cycles`). Строку перевода
    в ``no_recording`` пишет сама операция (``telephony.recording.given_up``), строку удаления —
    тоже (``telephony.retention.erased``), строку возврата — тоже
    (``telephony.transcribe.unstuck``); здесь — только итог контура и только при непустом.
    """
    from corecrm.adapters.file_store import DOCUMENT_STORE
    from corecrm.app.telephony import recording, retention

    given_up: tuple[uuid.UUID, ...] = ()
    try:
        async with _ingest_uow(db, tenant_id) as uow:
            given_up = await recording.expire_awaiting_recordings(uow, now=now)
    # Широкий перехват — ПРЕДМЕТ этой ветви: отказ одной работы не имеет права унести
    # вторую, отказ одного контура — остальных, и ни один не имеет права уронить процесс.
    except Exception as failure:
        log.error("sweep.telephony.expire.failed", tenant_id=str(tenant_id), error=repr(failure))

    erased: tuple[Any, ...] = ()
    try:
        async with _ingest_uow(db, tenant_id) as uow:
            erased = await retention.erase_expired_recordings(uow, DOCUMENT_STORE, now=now)
    except Exception as failure:
        log.error("sweep.telephony.erase.failed", tenant_id=str(tenant_id), error=repr(failure))

    requeued: list[uuid.UUID] = []
    try:
        async with _ingest_uow(db, tenant_id) as uow:
            returned = [
                call_uuid
                for call_uuid in await recording.stuck_transcriptions(uow, now=now)
                if await recording.release_stuck_transcription(uow, call_uuid=call_uuid, now=now)
            ]
        # Число — только после коммита: отказ посреди транзакции откатывает и уже вернувшиеся.
        requeued = returned
    except Exception as failure:
        log.error("sweep.telephony.unstick.failed", tenant_id=str(tenant_id), error=repr(failure))

    if given_up or erased or requeued:
        log.info(
            "sweep.telephony.done",
            tenant_id=str(tenant_id),
            given_up=len(given_up),
            erased=len(erased),
            requeued=len(requeued),
        )
        _say(
            f"sweep: телефония контура {tenant_id} — ожиданий записи прервано {len(given_up)}, "
            f"записей удалено по сроку хранения {len(erased)}, зависших расшифровок возвращено "
            f"в очередь {len(requeued)}"
        )
    return len(given_up), len(erased), len(requeued)


async def _telephony_sweep(db: Database, *, now: datetime) -> tuple[int, int, int]:
    """Один проход сметания телефонии по контурам двери. ``(прервано, удалено, возвращено)``.

    Контуры — из двери ``app.telephony_sweep_tenants`` (ревизии ``0049``, ``0050``): у контура
    БЕЗ настроенной АТС срок хранения сметается и зависшая расшифровка возвращается так же, как
    у контура с ней — это клауза критерия 6 (``D-09-28``) и предостережение ``D-09-29``.
    Перечень не прочитан — строка журнала, следующий проход попробует снова; отказ контура не
    трогает соседей (:func:`_telephony_sweep_tenant`). Пустой проход МОЛЧИТ.
    """
    try:
        tenants = await _telephony_sweep_tenants(db, now=now)
    except Exception as failure:
        log.error("sweep.telephony.list.failed", error=repr(failure))
        return 0, 0, 0
    given_up = erased = requeued = 0
    for tenant_id in tenants:
        expired, removed, returned = await _telephony_sweep_tenant(db, tenant_id, now=now)
        given_up += expired
        erased += removed
        requeued += returned
    return given_up, erased, requeued


async def _sweep_cycles(db: Database, *, once: bool, stop: asyncio.Event) -> int:
    """Главный цикл: проход → ожидание сигнала с интервалом → проход.

    **Проход — две части одним моментом:** предпросмотры импорта и телефония (план
    ``12.1-13``; у телефонии три работы, третья — возврат зависшей расшифровки, план
    ``12.1-15``). ``now`` снимается ОДИН раз и едет в обе: две части, взявшие «сейчас»
    порознь, померили бы разные моменты.

    **Первый проход — СРАЗУ, а не через интервал, и для телефонии тоже** (решение плана
    ``12.1-13``). Прежний дом телефонии — процесс ``ari`` — откладывал первый проход на
    интервал, «чтобы контур после суточного простоя не снёс записи разговоров в секунду
    подъёма». Довод не держится: срок хранения — возраст ЗАПИСИ, а не время работы процесса,
    и запись, вышедшая за срок, вышла за него независимо от того, когда поднят контур;
    держать персональные данные сверх срока ещё десять минут незачем (152-ФЗ), а исход
    прохода назван числами в журнале — с дефектом его не спутать. Предпросмотр — намерение,
    а не запись; просроченное намерение тем более не ждёт.
    """
    _say(
        f"sweep: проход раз в {_SWEEP_SECONDS} с — предпросмотры импорта и телефония (ожидания"
        " записи, срок хранения, зависшие расшифровки); сроки — правила домена и данные контуров"
    )
    while True:
        now = datetime.now(UTC)
        await _import_sweep(db, now=now)
        await _telephony_sweep(db, now=now)
        if once:
            return 0
        waited = 0.0
        while waited < _SWEEP_SECONDS:
            try:
                await asyncio.wait_for(stop.wait(), timeout=_SWEEP_TICK_SECONDS)
            except TimeoutError:
                waited += _SWEEP_TICK_SECONDS
                continue
            _say("sweep: SIGTERM — цикл завершён")
            return 0


async def _sweep_serve(*, once: bool) -> int:
    from corecrm.adapters.db.uow import Database

    try:
        db = Database()
    except RuntimeError as bad:
        _say_err(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()
    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    try:
        return await _sweep_cycles(db, once=once, stop=stop)
    finally:
        await db.close()


def _cmd_sweep(args: argparse.Namespace) -> int:
    """Поднять сметание сроков: предпросмотры импорта и телефония.

    Единственный продуктовый вызывающий `sweep_expired_imports` (узел
    `test_import_sweep.py` считает вызывающих разбором дерева: ровно один) и — с плана
    12.1-13 — `expire_awaiting_recordings` и `erase_expired_recordings` (узел
    `test_telephony_sweep.py`: вызов достижим из `_sweep_cycles` и недостижим из `ari`);
    с плана 12.1-15 — вызывающий ПО ВРЕМЕНИ `release_stuck_transcription` (второй —
    перевыдача консюмера расшифровки; перепись — `test_delivery_contract.py`).
    Секции `ports` у сервиса нет — процессу нечего слушать; адреса брокера нет — в брокер
    проход не ходит: событие возвращённой расшифровки ложится строкой `app.outbox` той же
    транзакцией, а несёт его `relay`. Том байтов есть: срок хранения снимает файлы записей.
    """
    if sys.platform == "win32":
        return asyncio.run(_sweep_serve(once=args.once), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_sweep_serve(once=args.once))


# ---------------------------------------------------------------- importparse
#
# Фоновый разбор файлов импорта (план 10-16): `corecrm importparse` — цикл по
# тенантам, у которых есть предпросмотр в состоянии `parsing`.
#
# **Почему разбор фоновый — решение 11 владельца, снятое ЗАМЕРОМ.** 13,2 с на
# 50 000 строк (`10-RESEARCH § 1.3`) не помещаются в HTTP-запрос: это таймаут у
# прокси, а не медленный ответ. Загрузка кладёт файл и возвращается, экран
# показывает состояние 3 Экрана 37 («Загружается»), предпросмотр появляется
# потом.
#
# **Почему СВОЯ подкоманда, а не задача внутри `sweep`, и цена названа.**
# Кандидаты были два, и оба отвергнуты числом: (1) цепляться к `sweep` — у того
# интервал 600 с, потому что его предмет мерится ЧАСАМИ (срок 24 ч); разбор
# мерится ВНИМАНИЕМ человека, который смотрит на «Загружается», и десять минут
# ожидания там — отказ продукта, а не задержка; (2) цепляться к `docparse` — у
# того durable-консюмер JetStream и свой таймаут воркера, а у разбора нет ни
# очереди, ни воркера: очередь — это колонка состояния в той же строке.
# Выбрана своя подкоманда с интервалом 15 с, объявленная сервисом
# `importparse` в `compose.yaml`. Платим: ещё один процесс в поставке и третья
# definer-дверь перечисления тенантов (`app.import_batch_parsing_tenants`,
# ревизия 0038).
#
# **Почему не JetStream, хотя форма фазы 9 — консюмер.** У расшифровки и у
# разбора документов вход приезжает СОБЫТИЕМ, потому что работа начинается от
# чужого факта. Здесь работа начинается от строки, которая уже лежит в той же
# базе и в том же тенанте, и очередь у неё — колонка `state`. Консюмер добавил
# бы зависимость разбора от поднятого релея: предпросмотр, застрявший в
# «Загружается» из-за неопубликованного outbox, — отказ дороже пятнадцати
# секунд опроса.

#: Пауза между проходами. Не 600 с, как у сметания: там предмет мерится часами
#: (срок предпросмотра — 24), здесь — вниманием человека, который смотрит на
#: «Загружается». Пятнадцать секунд — верхняя граница ожидания СВЕРХ самого
#: разбора (13,2 с на 50 000 строк), то есть худший случай экрана примерно
#: вдвое хуже лучшего, а не на два порядка.
_IMPORT_PARSE_SECONDS: Final = 15.0

#: Как часто задача просыпается проверить флаг остановки. Довод —
#: `_SWEEP_TICK_SECONDS`: интервал держит темп, тик держит отзывчивость на
#: SIGTERM.
_IMPORT_PARSE_TICK_SECONDS: Final = 2.0

#: Через сколько строка, ВЗЯТАЯ этим процессом, берётся снова. Число с доводом:
#: десять секунд вернули бы в очередь работающую задачу — замеренный разбор
#: 50 000 строк идёт 13,2 с, — и завели бы бесконечный цикл, в котором один
#: файл разбирается вечно и ни один не доходит до `ready`. 900 с — это 68
#: замеренных худших случаев: срок, после которого «она всё ещё parsing»
#: означает «процесс её потерял», а не «он занят».
#:
#: Отметка живёт В ПРОЦЕССЕ, а не в колонке, и это решение: колонка «взято»
#: была бы ПЯТЫМ писателем доменной строки (разбор — в
#: `app/imports/parse_run.py`) ради факта, который не переживает перезапуск и
#: не должен его переживать — после перезапуска строка обязана быть взята
#: заново и немедленно. Форма — `_TgSendState`: состояние прохода живёт в
#: процессе.
_IMPORT_PARSE_RETRY_SECONDS: Final = 900.0

#: Тенанты с неразобранными предпросмотрами — через объявленную definer-дверь
#: (`SECURITY_DEFINER_FUNCTIONS`, ревизия 0038). Параметров у двери нет:
#: предикат про СОСТОЯНИЕ, а не про часы.
_PARSING_TENANTS_SQL: Final = "select tenant_id from app.import_batch_parsing_tenants()"


@dataclass
class _ImportParseState:
    """Что проход помнит между итерациями: когда он брал какую строку.

    Единственное поле — отметка взятия. Переживать перезапуск ей не нужно и не
    следует: после перезапуска предпросмотр, оставшийся в `parsing`, обязан
    быть взят немедленно — это и есть возврат застрявшего.
    """

    taken: dict[uuid.UUID, float] = field(default_factory=dict)

    def is_fresh(self, batch_id: uuid.UUID, *, now: float) -> bool:
        """Брал ли этот процесс строку недавно — то есть НЕ пора ли брать снова."""
        taken_at = self.taken.get(batch_id)
        return taken_at is not None and now - taken_at < _IMPORT_PARSE_RETRY_SECONDS

    def forget_stale(self, *, now: float) -> int:
        """Выбросить отметки старше окна повтора. Возвращает, сколько выброшено.

        **Без этого словарь рос бы без границы (`IN-01`).** Процесс
        долгоживущий, отметка ставится на КАЖДЫЙ предпросмотр и не снималась
        никогда: за месяц работы контура это тысячи записей о строках, которых
        уже нет — ни в `parsing`, ни в таблице (сметание сносит их через
        `PREVIEW_TTL`).

        Порог — то же окно, по которому `is_fresh` принимает решение: запись
        старше него на решение уже не влияет, а значит не является состоянием.
        Второго числа здесь нет и быть не должно.
        """
        stale = [
            batch_id
            for batch_id, taken_at in self.taken.items()
            if now - taken_at >= _IMPORT_PARSE_RETRY_SECONDS
        ]
        for batch_id in stale:
            del self.taken[batch_id]
        return len(stale)


async def _importparse_tenants(db: Database) -> list[uuid.UUID]:
    """Тенанты, у которых есть неразобранное, — дверью, без tenant-GUC.

    Форма — `_sweep_tenants`: транзакция нулевого тенанта, в ней один вызов
    двери. Без двери процесс видит ноль тенантов и «работает» с пустым
    результатом — тихий отказ, он же `D-09-28` другой дорогой.
    """
    async with db.unit_of_work(_ingest_actor(_INGEST_NO_TENANT)) as uow:
        cursor = await uow.execute(_PARSING_TENANTS_SQL)
        rows = await cursor.fetchall()
    return [uuid.UUID(str(row[0])) for row in rows or []]


async def _importparse_batch(uow: UnitOfWork, batch: Any, *, tenant_id: uuid.UUID) -> None:
    """Разобрать ОДИН предпросмотр и записать исход. Отказ — слово, а не тишина.

    Каждый отказ чтения приезжает ОБЪЯВЛЕННЫМ типом и получает своё слово на
    экране: «файл повреждён», «строк больше потолка», «кодировка не
    распознана», «нет обязательной колонки». Родовое «не получилось» не
    сказало бы человеку, что именно чинить в его файле.
    """
    from corecrm.adapters.import_reader import read_table
    from corecrm.app.imports import parse_run
    from corecrm.app.imports.formats import MAX_IMPORT_ROWS, UnpackedTooLarge
    from corecrm.app.imports.parse import UndecodableFile
    from corecrm.app.imports.rows import MissingColumn

    try:
        # Тенант партии — тот, чьей транзакцией (RLS) она и прочитана: файл лежит
        # в его каталоге (план ``12.1-07``).
        table = read_table(tenant_id, batch.content_hash, batch.file_format)
    except UnpackedTooLarge as bomb:
        log.warning(
            "importparse.refused",
            batch_id=str(batch.id),
            tenant_id=str(tenant_id),
            unpacked=bomb.unpacked,
        )
        await parse_run.record_failed(uow, batch.id, parse_run.UNREADABLE_FILE)
        return
    except UndecodableFile as encoding:
        await parse_run.record_failed(uow, batch.id, str(encoding))
        return
    except Exception as broken:
        # Широкий перехват — ПРЕДМЕТ этой ветви, а не лень, и перечень
        # объявленных типов выше это ДОКАЗЫВАЕТ: `UnknownImportFormat`,
        # `DocumentStoreUnavailable`, `OSError` и `ValueError` его НЕ
        # покрывают — замер этого плана поймал здесь `zipfile.BadZipFile` и
        # `openpyxl.utils.exceptions.InvalidFileException`, а обе они наследуют
        # прямо от `Exception`. Назвать их поимённо слой `app` не может:
        # `openpyxl` ему запрещён контрактом `import-linter`. Файл приехал
        # из-за границы доверия, и его содержимое роняет чужие библиотеки
        # способами, которых мы не перечислим. Исход один и объявленный:
        # `failed` со словом, а не упавший процесс и не строка, висящая в
        # `parsing` навсегда.
        log.warning(
            "importparse.unreadable",
            batch_id=str(batch.id),
            tenant_id=str(tenant_id),
            error=repr(broken),
        )
        await parse_run.record_failed(uow, batch.id, parse_run.UNREADABLE_FILE)
        return

    if len(table.rows) > MAX_IMPORT_ROWS:
        # Потолок строк держит РАЗБОР, а не приём: число строк известно только
        # после чтения, и 20 МиБ принятого вмещают больше.
        await parse_run.record_failed(uow, batch.id, parse_run.TOO_MANY_ROWS)
        return

    try:
        analysis = await parse_run.analyse(uow, table)
    except MissingColumn as absent:
        await parse_run.record_failed(uow, batch.id, str(absent))
        return

    await parse_run.record_ready(uow, batch.id, analysis)
    log.info(
        "importparse.ready",
        batch_id=str(batch.id),
        tenant_id=str(tenant_id),
        row_count=analysis.row_count,
        will_create=analysis.will_create,
        will_match=analysis.will_match,
        will_skip=analysis.will_skip,
    )


async def _importparse_tenant(
    db: Database, tenant_id: uuid.UUID, *, state: _ImportParseState, now: datetime
) -> tuple[uuid.UUID, ...]:
    """Разобрать всё неразобранное одного тенанта. Каждая строка — своя работа.

    Транзакция открывается делегатом `_ingest_uow`: своя сборка актора была бы
    вторым местом, где задаётся `visibility_scope` (урок 09-19). Видимость —
    ВЕСЬ тенант, и довод записан в `app/imports/parse_run.analyse`: совпадение,
    невидимое загрузившему, — всё равно совпадение, а пропустив его, импорт
    завёл бы вторую карточку той же компании.

    **ТРАНЗАКЦИЯ НА ПРЕДПРОСМОТР, А НЕ НА ТЕНАНТА (`WR-03`).** Широкий перехват
    ниже объявляет изоляцию: «отказ одного предпросмотра не имеет права унести
    остальные». С одной транзакцией на тенанта изоляция не работала ровно в том
    классе отказа, ради которого написана. `Database.unit_of_work` открывает
    `connection.transaction()` ОДИН раз, и любая ошибка УРОВНЯ БАЗЫ (а
    `analyse` -> `match_rows` -> `_client_names` — это SQL) переводит её в
    `InFailedSqlTransaction`: `continue` идёт на следующий батч, каждый
    следующий `uow.execute` падает тем же, `record_failed` падает тоже, и
    коммит в конце не проходит. То есть один сломанный файл уносил разбор
    ВСЕГО тенанта — и уносил молча, оставляя строки в `parsing` до срока.

    Форма повторяет `_import_sweep`, где «каждый тенант — своя транзакция»
    названо несущим; здесь единица независимости на уровень мельче, потому что
    и заявленная независимость — на уровень мельче.

    Перечень берётся ОТДЕЛЬНОЙ короткой транзакцией: держать её открытой на всё
    время разбора значило бы вернуть общий снимок другим способом.
    """
    from corecrm.app.imports import parse_run

    done: list[uuid.UUID] = []
    stamp = now.timestamp()
    async with _ingest_uow(db, tenant_id) as uow:
        pending = await parse_run.pending_batches(uow)

    for batch in pending:
        if state.is_fresh(batch.id, now=stamp):
            continue
        state.taken[batch.id] = stamp
        try:
            async with _ingest_uow(db, tenant_id) as uow:
                await _importparse_batch(uow, batch, tenant_id=tenant_id)
        # Широкий перехват — ПРЕДМЕТ этой ветви: отказ одного предпросмотра
        # не имеет права унести остальные и не имеет права уронить процесс.
        except Exception as failure:
            log.error(
                "importparse.failed",
                batch_id=str(batch.id),
                tenant_id=str(tenant_id),
                error=repr(failure),
            )
            continue
        done.append(batch.id)
    return tuple(done)


async def _importparse_once(
    db: Database, *, state: _ImportParseState, now: datetime
) -> tuple[uuid.UUID, ...]:
    """Один проход по всем тенантам. Возвращает АДРЕСА разобранного.

    **`now` — ОДНО значение на проход**, как у сметания: две операции, взявшие
    «сейчас» порознь, померили бы разные моменты, и отметка взятия поехала бы
    вместе с часами.

    **Каждый тенант — своя транзакция и свой `try/except`.** Общая транзакция
    сделала бы независимость недостижимой: откат одного тенанта унёс бы разбор
    остальных.

    **Пустой проход МОЛЧИТ.** Строка журнала пишется только при непустом
    исходе: журнал заказчика, наполненный записью ни о чём раз в пятнадцать
    секунд, перестаёт читаться.
    """
    # Отметки взятия чистятся В НАЧАЛЕ прохода, а не в конце: проход решает по
    # ним, что брать, и запись, выброшенная после решения, была бы выброшена
    # на такт позже своего последнего употребления (`IN-01`).
    state.forget_stale(now=now.timestamp())

    done: list[uuid.UUID] = []
    for tenant_id in await _importparse_tenants(db):
        try:
            done.extend(await _importparse_tenant(db, tenant_id, state=state, now=now))
        # Широкий перехват — ПРЕДМЕТ этой ветви: отказ одного тенанта не имеет
        # права унести остальных и не имеет права уронить процесс.
        except Exception as failure:
            log.error("importparse.tenant_failed", tenant_id=str(tenant_id), error=repr(failure))

    if not done:
        return ()
    log.info("importparse.done", parsed=len(done))
    _say(f"importparse: разобрано предпросмотров {len(done)}")
    return tuple(done)


async def _importparse_cycles(db: Database, *, once: bool, stop: asyncio.Event) -> int:
    """Главный цикл: проход -> ожидание сигнала с интервалом -> проход.

    Первый проход — СРАЗУ: предпросмотр, лежащий в `parsing` с прошлого
    запуска, ждёт человека, который смотрит на «Загружается», и держать его
    ещё пятнадцать секунд незачем.
    """
    _say(f"importparse: проход раз в {_IMPORT_PARSE_SECONDS} с; очередь — колонка состояния")
    state = _ImportParseState()
    while True:
        await _importparse_once(db, state=state, now=datetime.now(UTC))
        if once:
            return 0
        waited = 0.0
        while waited < _IMPORT_PARSE_SECONDS:
            try:
                await asyncio.wait_for(stop.wait(), timeout=_IMPORT_PARSE_TICK_SECONDS)
            except TimeoutError:
                waited += _IMPORT_PARSE_TICK_SECONDS
                continue
            _say("importparse: SIGTERM — цикл завершён")
            return 0


async def _importparse_serve(*, once: bool) -> int:
    from corecrm.adapters.db.uow import Database

    try:
        db = Database()
    except RuntimeError as bad:
        _say_err(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()
    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    try:
        return await _importparse_cycles(db, once=once, stop=stop)
    finally:
        await db.close()


def _cmd_importparse(args: argparse.Namespace) -> int:
    """Поднять фоновый разбор файлов импорта.

    Единственный продуктовый вызывающий `parse_run.record_ready` и
    `record_failed`: очередь у разбора — колонка состояния, и второй проход по
    ней означал бы два расписания разбора одного файла.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(
            _importparse_serve(once=args.once), loop_factory=asyncio.SelectorEventLoop
        )
    return asyncio.run(_importparse_serve(once=args.once))


# ---------------------------------------------------------------------- relay
#
# Релей outbox → JetStream (план 03-11): `corecrm relay` — долгоживущий цикл
# claim → publish → mark (adapters/nats_relay.py). Процесс отдельный от API по
# той же причине, что ingest и воркер: фоновая публикация очереди не должна
# жить в процессе, отвечающем на HTTP. Тяжёлый модуль импортируется внутри
# обработчика — тот же довод, что у _cmd_seed.


async def _relay_serve() -> int:
    from corecrm.adapters import nats_relay

    settings = get_settings()
    nats_url = settings.nats_url.strip()
    if not nats_url:
        # Отказ КОНФИГУРАЦИИ (EX_CONFIG), а не баннер: релей без NATS-адреса
        # бессмыслен — публиковать некуда, процессу нечего делать. Это отличие
        # от api, который обязан подниматься и называть отсутствие релея
        # строкой состояния: у него есть остальная работа, у релея — нет.
        _say_err(
            "FATAL: CORECRM_NATS_URL не задан: релею некуда публиковать. "
            "Задайте адрес NATS внутри сети контура (nats://nats:4222) — "
            "в поставке его несёт compose-сервис relay."
        )
        return _EX_CONFIG
    if not settings.database_url.strip():
        _say_err(
            "FATAL: CORECRM_DATABASE_URL не задан: релею нечего публиковать — "
            "очередь app.outbox живёт в БД."
        )
        return _EX_CONFIG

    # Стартовый баннер — фактические параметры процесса, по которым разбирают
    # «почему события не доезжают»: адрес, стрим, батч, интервал поллинга.
    _say(f"relay: публикация app.outbox → {nats_url}")
    _say(
        f"relay: стрим {nats_relay.STREAM_NAME} ({nats_relay.STREAM_SUBJECTS}), "
        f"дедуп-окно {nats_relay.DUPLICATE_WINDOW_SECONDS} с"
    )
    _say(
        f"relay: батч {nats_relay.CLAIM_BATCH}, пауза пустой очереди "
        f"{nats_relay.DEFAULT_POLL_SECONDS} с"
    )

    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        # Сигнал приходит в главный поток между байткодами; Event.set() без
        # await безопасен — ожидающая корутина проснётся на ближайшем тике.
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    relay_task = asyncio.create_task(
        nats_relay.run_relay(nats_url=nats_url, poll_interval=nats_relay.DEFAULT_POLL_SECONDS)
    )
    stop_task = asyncio.create_task(stop.wait())
    done, _pending = await asyncio.wait(
        {relay_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
    )
    if relay_task in done:
        # Вечный цикл штатно не возвращается: сюда попадает только исключение,
        # пережившее reconnect-обвязку. Пробросить, а не проглотить.
        stop_task.cancel()
        await relay_task
        return 1
    # SIGTERM: отменить цикл и дождаться. Между claim и mark завершение
    # безопасно по построению — незапомеченные строки честно опубликует
    # следующий запуск, дубль погасит серверный дедуп по Nats-Msg-Id.
    relay_task.cancel()
    try:
        await relay_task
    except asyncio.CancelledError:
        pass
    _say("relay: SIGTERM — публикация остановлена; незапомеченное опубликует следующий запуск")
    return 0


def _cmd_relay(_args: argparse.Namespace) -> int:
    """Поднять релей outbox → JetStream.

    Цикл событий создаётся как в `_cmd_serve` и по той же причине: асинхронный
    psycopg на Windows требует SelectorEventLoop. Конфиг — только из окружения
    (CORECRM_NATS_URL + CORECRM_DATABASE_URL): адрес публикации и строка
    подключения — топология контура и модель безопасности, не параметры вызова.
    """
    if sys.platform == "win32":
        return asyncio.run(_relay_serve(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_relay_serve())


# ---------------------------------------------------------------------- agent
#
# Фоновый агент (план 05-13): `corecrm agent` — durable-консюмер триггеров, ход
# по каждому событию и сверка незакрытых ходов между проходами.
#
# ОТДЕЛЬНЫЙ процесс, а не задача внутри релея и не задача внутри `serve`
# (решение координатора K-4). Доводы, каждый из которых стоил бы отказа:
#
#   * у агента другой домен отказа и другой слот очереди (`agent.run` против
#     `index.build`); совмещение с релеем связало бы их живучесть — агент,
#     ждущий слот модели, перестал бы публиковать outbox;
#   * ход длится десятки секунд и держит слот; в процессе, обслуживающем
#     браузер, это конкуренция за event loop и невозможность остановить агента,
#     не уронив API.
#
# Силуэт взят у `corecrm relay` (план 03-11) целиком: подкоманда, отказ
# конфигурации кодом 78, стартовый баннер фактического состояния, остановка по
# SIGTERM. Тяжёлые модули импортируются ВНУТРИ обработчика — тот же довод, что
# у _cmd_seed и _relay_serve.

#: Служебный актор ЧТЕНИЯ учётки агента. Ни одной записи за ним не стоит: он
#: существует ровно затем, чтобы поставить tenant-GUC перед одним SELECT'ом из
#: app.app_user, у которого RLS — только tenant_isolation. Актором самих ходов
#: становится учётка, которую этот SELECT находит.
_AGENT_LOOKUP_ACTOR_ID: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://agent/lookup-actor")

#: Учётка агента ЭТОГО тенанта, найденная ПО РОЛИ.
#:
#: По роли, а не по адресу: адрес служебной учётки — данные сида, а роль
#: `agent` — четвёртый код ревизии 0014, то есть объявление продукта. Тенант в
#: тексте не упоминается — его ставит RLS, поэтому строка ровно одна. Форма та
#: же, что у app/queries/agent_runs.py::_IDENTITY_SQL; второе объявление здесь
#: неизбежно (запрос другой: там имя для экрана, здесь идентификатор для FK),
#: и расхождение не тихое — пустой результат останавливает ход названной
#: причиной, а не даёт худший ответ.
#: Предикат по тенанту — по тому же доводу, что у :data:`_ACTIVITY_ADMIN_SQL`:
#: проход сделок ходит сюда соединением ВЛАДЕЛЬЦА, а владелец обходит RLS
#: (``rolbypassrls = t``), и без предиката запрос отдал бы учётку агента первого
#: попавшегося тенанта кластера. Процессу агента предикат ничего не меняет — он
#: ходит прикладной ролью, где то же сужение делает политика.
_AGENT_ACTOR_SQL: Final = (
    "select u.id from app.app_user u"
    " join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
    " where u.tenant_id = %s and r.code = 'agent' order by u.created_at, u.id limit 1"
)


#: Тема сообщения о просроченной задаче. Своя, а не имя команды: у напоминания
#: команды нет и не будет — оно не действие по домену.
_OVERDUE_SUBJECT: Final = "task.overdue"

#: Просроченные задачи, которым за СЕГОДНЯ ещё не напоминали, — и отметка о том,
#: что напомнили, ОДНИМ оператором.
#:
#: **Идемпотентность выражена ПЕРВИЧНЫМ КЛЮЧОМ, а не проверкой в питоне.**
#: ``(tenant_id, task_id, reminded_on)`` плюс ``on conflict do nothing``: повтор
#: гасит база, значит его не обходит ни перезапуск процесса, ни гонка двух
#: процессов, ни ход, начавшийся между чтением и записью. Проверка «а не
#: напоминали ли уже» в питоне дала бы окно ровно между своими двумя половинами.
#:
#: ``returning`` отдаёт ТОЛЬКО вставленные строки — то есть ровно те задачи, о
#: которых надо сообщить. Соединение с ``due`` возвращает их содержание:
#: ``returning`` insert'а не видит колонок исходной выборки.
#:
#: Сутки считаются в поясе ТЕНАНТА, как и полосы экрана 21 (``queries/tasks``):
#: «просрочена» и «показана в полосе Просрочено» обязаны означать одно и то же,
#: иначе человек получил бы напоминание о задаче, которой не видит просроченной.
#:
#: Видимости здесь нет и не должно быть: напоминание адресовано ИСПОЛНИТЕЛЮ, а
#: не тому, кто его рассылает. Транзакция открыта актором-агентом, который видит
#: весь тенант (D-19), и это ровно нужный скоуп.
_OVERDUE_SQL: Final = """
with bounds as (
  select (date_trunc('day', now() at time zone t.timezone))
           at time zone t.timezone                     as day_start,
         (now() at time zone t.timezone)::date         as today
    from app.tenant t
   where t.deleted_at is null
),
due as (
  select k.id, k.tenant_id, k.title, k.client_id, k.assignee_user_id, k.due_at, b.today
    from app.task k
    cross join bounds b
   where k.closed_at is null
     and k.due_at < b.day_start
),
marked as (
  insert into app.task_reminder (tenant_id, task_id, reminded_on)
  select d.tenant_id, d.id, d.today from due d
  on conflict do nothing
  returning task_id
)
select d.id, d.title, d.client_id, d.assignee_user_id, d.due_at, d.tenant_id
  from due d join marked m on m.task_id = d.id
 order by d.due_at, d.id
"""


async def remind_about_overdue_tasks(uow: UnitOfWork) -> int:
    """Напомнить о просроченных задачах тенанта. Возвращает число напоминаний.

    **Живёт в цикле процесса агента и НЕ является действием агента.** Разница
    существенна и проверяется числом: строки ``app.action_log`` за напоминанием
    не остаётся вовсе, потому что оно не идёт через шину. Появись она — «агент
    что-то сделал» стало бы правдой о ходе, которого не было, и напоминание
    попало бы в сводку ходов, в ленту и в откат.

    **Пауза агента напоминания НЕ останавливает, и это решение.** Пауза — про
    ПРАВО ЗАПИСИ агента (её читает предикат политики в шине); напоминание — про
    СРОКИ ЧЕЛОВЕКА, и оно продолжает ходить. Связать их «для единообразия»
    значило бы тихо выключить напоминания в тот день, когда администратор нажал
    паузу из-за одного неудачного хода. Без этой строки следующая правка так и
    сделает; узел ``test_a_paused_agent_still_reminds`` краснеет ровно тогда.

    **Тенант берётся из СТРОКИ результата, а не из актора.** У порта
    :class:`~corecrm.app.ports.UnitOfWork` актора нет вовсе — и правильно, что
    нет: тенант уже стоит в GUC открытой транзакции, и второй его источник это
    второе место, где он может разойтись с первым (то же правило, по которому
    ``tenant_id`` запрещён полем команды).

    **Сообщение уходит транзакционным outbox'ом, а не прямой публикацией.**
    Отметка «напомнили» и сообщение о напоминании лежат в ОДНОЙ транзакции,
    значит состояния «пометили, но не сообщили» не существует: краш между
    ними откатывает обе половины, и следующий проход повторит их вместе.
    """
    from corecrm.app.outbox import publish

    cursor = await uow.execute(_OVERDUE_SQL)
    rows = list(await cursor.fetchall())
    for row in rows:
        await publish(
            uow,
            tenant=TenantId(uuid.UUID(str(row[5]))),
            subject=_OVERDUE_SUBJECT,
            payload={
                "task_id": str(row[0]),
                "title": str(row[1]),
                "client_id": str(row[2]),
                "assignee_user_id": str(row[3]),
                "due_at": row[4].isoformat(),
            },
        )
    if rows:
        log.info("agent.tasks.overdue.reminded", tasks=len(rows))
    return len(rows)


async def collect_digest(
    db: Database,
    tenant_id: uuid.UUID,
    recipient: DigestRecipient,
    window: MetricsWindow,
) -> AgentMetrics:
    """Содержимое дайджеста, собранное ПОД ВИДИМОСТЬЮ ПОЛУЧАТЕЛЯ (T-06-14-01).

    **Это единственное, что удерживает дайджест в периметре адресата.** Отчёт по
    построению пересекает границы карточек — он про весь контур сразу, — а
    актор процесса агента видит ВЕСЬ тенант (D-19). Собери содержимое под ним, и
    письмо расскажет менеджеру про карточки, которых он не видит, не показав ни
    одной из них: доля «34 из 280» сообщает объём контура ровно так же, как
    список. Поэтому транзакция открывается актором ПОЛУЧАТЕЛЯ, и предикат
    видимости отсекает чужое ДО агрегата — политикой, а не фильтром в коде.

    Узел ``test_the_digest_is_assembled_under_the_visibility_of_the_recipient``
    краснеет от подмены этого актора на служебного; получателем он берёт
    МЕНЕДЖЕРА, потому что у администратора — корня дерева подчинения — видимость
    совпадает с тенантной, и на нём проба была бы бессильна.

    **Актор читателя несёт ПУСТОЙ набор прав**, и это утверждение, а не
    экономия: сборка дайджеста ничего не пишет и писать не может даже при
    ошибке. Скоуп чтения даёт видимость, а не capability, — тот же довод, что у
    ленты клиента. Форма актора-на-один-SELECT уже применена в этом файле
    (:data:`_AGENT_LOOKUP_ACTOR_ID`); здесь она с ИМЕНЕМ ЧЕЛОВЕКА, потому что
    предмет — именно его видимость.

    Подменой личности это не является: ни одной строки за этим актором не
    появляется. Пишет команду ПРОЦЕСС, своим именем и своим правом, — и в
    журнале стоит он.
    """
    from corecrm.app.queries.agent_metrics import agent_metrics

    reader = Actor(
        kind="human",
        id=UserId(recipient.user_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(),
    )
    async with db.unit_of_work(reader) as uow:
        return await agent_metrics(uow, window)


async def send_the_digest(db: Database, bus: Any, actor: Actor) -> bool:
    """Отправить дайджест за прошлую неделю. ``True`` — письмо ушло сейчас.

    **Живёт в цикле процесса агента** — там же, где сверка зависших ходов и
    напоминания о просроченных (``06-11``). Третьего планировщика фаза не
    заводит по тому же доводу, что записан у них: отдельный сервис ради одного
    письма в неделю пришлось бы отдельно поставлять, отдельно объяснять и
    отдельно чинить.

    **Пауза агента дайджест НЕ останавливает** (Assumption A7): пауза про право
    ЗАПИСИ агента, а дайджест — отчёт ЧЕЛОВЕКУ, и выключить его вместе с паузой
    значило бы лишить администратора прибора ровно тогда, когда прибор нужен.
    Держится это не исключением в предикате, а поверхностями команды: ``deny``
    политики и shadow применяются только к командам поверхности ``agent``, а
    ``digest.send`` объявлена только на ``api``.

    ``False`` отвечается на ТРИ разные ситуации, и все три законны: получателя в
    контуре нет, дайджест за этот период уже уходил (ключ идемпотентности вернул
    исход первой доставки), письмо не приняли. Различать их наружу здесь некому:
    у функции один читатель — цикл, который на любом из трёх просто пойдёт
    дальше.

    Транзакций ДВЕ, и они разные по построению: первая (актором процесса) узнаёт
    ПЕРИОД и КОМУ слать — обе величины про контур; вторая (актором получателя)
    собирает СОДЕРЖИМОЕ. Слить их в одну нельзя: у них разная видимость, и в
    этом весь смысл.
    """
    from corecrm.app.commands.digest_send import SendDigest, digest_key, digest_window
    from corecrm.app.queries.agent_metrics import digest_recipient

    async with bus.unit_of_work_for(actor) as uow:
        window = await digest_window(uow)
        recipient = await digest_recipient(uow)

    if recipient is None:
        # Контур без администратора с адресом существует (свежий тенант до
        # онбординга). Исключение здесь уронило бы ВЕСЬ проход сверки вместе с
        # watchdog'ом и напоминаниями — то есть одна ненастроенная деталь
        # выключила бы три работы.
        log.info("agent.digest.no_recipient")
        return False

    numbers = await collect_digest(db, uuid.UUID(str(actor.tenant)), recipient, window)
    outcome = await bus.execute(
        SendDigest(recipient_user_id=UserId(recipient.user_id), metrics=numbers),
        actor,
        idempotency_key=digest_key(uuid.UUID(str(actor.tenant)), window),
    )
    return not outcome.replayed and outcome.outcome == "ok"


def _agent_addresses() -> tuple[str, str] | None:
    """Адреса контура для процесса агента, либо ``None`` с названным пропуском.

    **Три адреса, и без ЛЮБОГО из них работы нет вовсе** — поэтому все три дают
    ``EX_CONFIG``, а не баннер. Это отличие от ``api``, у которого отсутствие
    воркера объявляется строкой состояния и CRM продолжает работать целиком:
    у процесса агента без брокера нет повода для хода, без БД некуда писать ход
    и предложение, без воркера нечем думать.

    Тексты отказов РАЗНЫЕ намеренно: код 78 сообщает «контур собран неверно» и
    не сообщает, чем именно, — а разбирать это будет человек, у которого перед
    глазами один упавший контейнер из десяти.
    """
    settings = get_settings()
    nats_url = settings.nats_url.strip()
    if not nats_url:
        _say_err(
            "FATAL: CORECRM_NATS_URL не задан: агенту неоткуда взять повод для хода. "
            "Ход запускает событие interaction.created из JetStream, а не человек — "
            "в поставке адрес несёт compose-сервис agent."
        )
        return None
    if not settings.database_url.strip():
        _say_err(
            "FATAL: CORECRM_DATABASE_URL не задан: ход агента пишет строку хода "
            "(app.agent_run) и предложение в ленту клиента — писать некуда."
        )
        return None
    worker_url = settings.worker_url.strip()
    if not worker_url:
        _say_err(
            "FATAL: CORECRM_WORKER_URL не задан: агенту нечем думать. "
            "У api отсутствие воркера объявляется баннером и CRM работает целиком; "
            "у процесса агента без канала к модели нет ни одного исполнимого хода."
        )
        return None
    return nats_url, worker_url


def _agent_banner(*, nats_url: str, worker_url: str) -> None:
    """Стартовый баннер фактического состояния процесса агента.

    **Режим доверия печатается обязательно и последним** — на той строке, до
    которой человек дочитывает. Процесс, который в поставке заказчика молча
    работает в другом режиме, чем думает администратор, — самая дорогая ошибка
    этой фазы: разница между «предложило» и «сделало» видна только постфактум,
    на изменённых записях. Текст берётся у владельца (``agent_shadow_banner``),
    а не собирается здесь: собранный по месту, он разошёлся бы с поведением.

    **Рубежей, о которых баннер обязан сказать, ДВА, и второй приехал планом
    ``06-07``.** Первый — режим доверия, свойство ПРОЦЕССА. Второй — исходящая
    почта: до этого плана агент физически не мог отправить письмо (шина процесса
    собиралась без порта), теперь порт есть, а удерживает агента СТРОКА политики
    в базе, которую администратор меняет без деплоя и без рестарта. Рубеж,
    который держат только данные, невидим в поставке, если о нём не сказать
    вслух: администратор, читающий лог, обязан узнать, ЧТО именно стоит между
    агентом и письмом клиенту, — иначе он узнает это из отправленного письма.
    Текст, как и у режима доверия, берётся у ВЛАДЕЛЬЦА факта
    (``policy.default_policy_banner``) и ВЫВОДИТСЯ из самого набора правил:
    снимут ``deny`` — баннер поставки сообщит об этом сам.
    """
    from corecrm.adapters.agent_consumer import ACK_WAIT_SECONDS, DURABLE_NAME
    from corecrm.adapters.agent_worker import TURN_TIMEOUT_SECONDS
    from corecrm.app.policy import default_policy_banner
    from corecrm.settings import agent_shadow_banner

    _say(
        f"agent: триггеры {nats_url}, durable-консюмер {DURABLE_NAME}, "
        f"ack_wait {ACK_WAIT_SECONDS:.0f} с"
    )
    _say(f"agent: канал к модели {worker_url}, таймаут обращения {TURN_TIMEOUT_SECONDS:.0f} с")
    _say(f"agent: {default_policy_banner()}")
    _say(f"agent: {agent_shadow_banner()}")


async def _agent_wait(runner: asyncio.Task[None], stop: asyncio.Event) -> int:
    """Ждать SIGTERM или смерть цикла. Форма релея, и обе ветви несущие.

    Вечный цикл штатно не возвращается: возврат из него означает исключение,
    пережившее reconnect-обвязку, — оно пробрасывается, а не сворачивается в
    код 0. Процесс, «работающий» и не работающий, хуже упавшего: рестарта не
    будет, потому что рестартовать нечего.

    SIGTERM отменяет цикл между ходами. Ход, шедший в этот момент, НЕ теряется
    и не остаётся незакрытым навсегда: его сообщение не подтверждено (``ack``
    стоит ПОСЛЕ хода), поэтому JetStream перевыдаст триггер, шаг 0 увидит
    открытую строку и возобновит ход; а если переотправки не случится —
    незакрытую строку подберёт сверка с лентой. Прощальная строка называет оба
    исхода: «остановлено» без них читается как «потеряно».
    """
    stop_task = asyncio.create_task(stop.wait())
    done, _pending = await asyncio.wait({runner, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    if runner in done:
        stop_task.cancel()
        await runner
        return 1
    runner.cancel()
    try:
        await runner
    except asyncio.CancelledError:
        pass
    _say(
        "agent: SIGTERM — цикл остановлен; идущий ход возобновит переотправка "
        "триггера, а незакрытую строку подберёт watchdog"
    )
    return 0


def _agent_bus(db: Database) -> Any:
    """Шина ПРОЦЕССА агента — с портом исходящей почты.

    **До плана ``06-07`` порта здесь не было, и агент физически не мог отправить
    письмо: обработчик ``email.send`` отказал бы за отсутствием ``MailGateway``.
    Рубеж существовал СЛУЧАЙНО** — он был побочным следствием того, что шину
    процесса собрали без порта, а не решением кого бы то ни было. Никто его не
    объявлял, ничто его не сторожило, и снять его можно было одной строкой, не
    заметив.

    **Он снят СОЗНАТЕЛЬНО, и вот чем за это заплачено.** Дайджест AUDIT-11 (план
    ``06-15``) — письмо, которое агент отправляет сам; без порта его не
    отправить, и обойти это нечем: второй процесс ради одного письма — это
    вторая поставка. На место снятого рубежа поставлен ОБЪЯВЛЕННЫЙ:
    ``email.send`` запрещена агенту НАЗВАННЫМ правилом дефолтной политики
    (:data:`~corecrm.app.policy.DEFAULT_POLICY_RULES`, применяется онбордингом
    ревизией 1), и этот рубеж доказан срывом — снять строку, и письмо уходит
    (``tests/integration/test_email_draft.py``).

    **Что изменилось для читателя.** Раньше между агентом и письмом клиенту
    стояла физика; теперь — СТРОКА В БАЗЕ, которую администратор меняет без
    деплоя и без рестарта. Поэтому рубеж обязан быть виден в стартовом баннере
    процесса (:func:`_agent_banner`): рубеж, который держат только данные,
    невидим в поставке, если о нём не сказать вслух.

    Функция, а не строка по месту, потому что читателей у сборки два: сам
    процесс и узел ``test_agent_process.py``, который проверяет НАЛИЧИЕ порта
    функционально — отказом SMTP вместо отказа сборки.
    """
    from corecrm.adapters.smtp_client import OUTGOING_MAIL
    from corecrm.app.bus import CommandBus

    return CommandBus(db, mail=OUTGOING_MAIL)


async def _agent_actor_id(db: Database, tenant_id: uuid.UUID) -> uuid.UUID | None:
    """Идентификатор служебной учётки агента тенанта, либо ``None``.

    ``None`` — законное состояние контура: свежий тенант до онбординга агента
    существует, и падать на нём процесс не должен. Ход при этом не начинается —
    актора у него нет, а лента ссылается на актора внешним ключом.
    """
    async with db.unit_of_work(
        Actor(
            kind="system",
            id=UserId(_AGENT_LOOKUP_ACTOR_ID),
            tenant=TenantId(tenant_id),
            capabilities=frozenset(),
        )
    ) as uow:
        cursor = await uow.execute(_AGENT_ACTOR_SQL, (str(tenant_id),))
        row = await cursor.fetchone()
    return None if row is None else uuid.UUID(str(row[0]))


async def _agent_actor_required(db: Database, tenant_id: uuid.UUID) -> uuid.UUID:
    """Учётка агента тенанта — либо объявленный отказ :class:`AgentAccountMissing`.

    Отдельный тип, а не ``RuntimeError`` с текстом (план ``11-09``): потребитель
    агента кладёт отказ в журнал контура с кодом, выведенным из ТИПА, и это
    замеренный сценарий дефекта 1 фазы 6 — ход в контуре без учётки агента не
    создавался вовсе, и причина жила только в логе. Текст отказа прежний.
    """
    actor_id = await _agent_actor_id(db, tenant_id)
    if actor_id is None:
        raise AgentAccountMissing(
            f"в тенанте {tenant_id} нет учётки с ролью agent: ход некому "
            "исполнить, и подставить чужого актора вместо неё нельзя"
        )
    return actor_id


async def _agent_rights(bus: Any, tenant_id: uuid.UUID, actor_id: uuid.UUID) -> frozenset[str]:
    """Права агента контура В ПРОЦЕССЕ АГЕНТА — одна функция для хода и для сверки (``12-14``).

    Права агента берутся из КОДА (``capabilities_of(Role.AGENT)``), а не из
    ``app.role_capability`` (поправка 4 исследования фазы 12): строка роли агенту ничего
    не дала бы. Инструменты слоя заказчика, включённые тенанту (A4, B4), добавляют свои
    права здесь — :func:`~corecrm.app.tenant_layer.agent_capabilities_for` в транзакции
    тенанта, открытой ШИНОЙ (``unit_of_work_for``: видимость агента — правило шины).
    Читатель транзакции — агент с правами роли: права, которые читатель только узнаёт,
    ему не нужны. Конфигурация читается на КАЖДЫЙ ход и проход сверки: включение и
    выключение доходят до процесса без перезапуска, а устаревший кэш выдал бы агенту
    выключенное.
    """
    from corecrm.app.defaults import capabilities_of
    from corecrm.app.tenant_layer import agent_capabilities_for
    from corecrm.domain.access import Role

    reader = Actor(
        kind="agent",
        id=UserId(actor_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.AGENT)),
    )
    async with bus.unit_of_work_for(reader) as uow:
        rights: frozenset[str] = await agent_capabilities_for(uow)
    return rights


async def _agent_deps_for(db: Database, bus: Any, channel: Any, tenant_id: uuid.UUID) -> AgentDeps:
    """Зависимости хода агента в контуре ``tenant_id``; права — :func:`_agent_rights`."""
    from corecrm.app.agent.loop import AgentDeps

    actor_id = await _agent_actor_required(db, tenant_id)
    return AgentDeps(
        bus=bus,
        retrieval=channel,
        decision=channel,
        # ТОТ ЖЕ объект третьим портом (план 08-10): один клиент, одно соединение, три
        # объявления. Ход по документу без этой строки эскалировал бы `model_down` при
        # живом воркере — то есть механизм извлечения существовал бы без пути
        # приведения в действие (D35).
        extraction=channel,
        actor_id=actor_id,
        capabilities=await _agent_rights(bus, tenant_id, actor_id),
    )


async def _reconcile_actor(db: Database, bus: Any, tenant_id: uuid.UUID) -> Actor | None:
    """Актор сверки контура — с теми же правами, что у хода (:func:`_agent_rights`).

    ``None`` — учётки агента в контуре нет: сверке ходить не от чьего имени, и это
    законное состояние, а не отказ (ход в таком контуре не начинается вовсе).
    """
    actor_id = await _agent_actor_id(db, tenant_id)
    if actor_id is None:
        return None
    return Actor(
        kind="agent",
        id=UserId(actor_id),
        tenant=TenantId(tenant_id),
        capabilities=await _agent_rights(bus, tenant_id, actor_id),
    )


#: Служебный актор строки журнала отказов контура (план ``11-09``). Ни одного
#: права за ним не стоит: он ставит tenant-GUC перед вставкой в
#: ``app.contour_error``, у которого RLS — только ``tenant_isolation``, а тенант
#: строки дверь берёт из строки реестра, видимой этой сессии.
_CONTOUR_JOURNAL_ACTOR_ID: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://contour/journal-actor")


def _contour_journal(db: Database) -> TenantSession:
    """Транзакция тенанта для строки журнала отказов — ОДНА на четыре процесса.

    Видимость ``user`` по умолчанию, а не расширенная ``_ingest_uow``: журналу
    отказов RESTRICTIVE-политик видимости не положено (он не данные клиента), и
    третий носитель расширения видимости был бы лишним (D-19). Функция одна на
    три потребителя очередей — ``agent``, ``docparse`` и ``transcribe`` — и на
    процесс приёма почты ``ingest`` (план ``11-24``, граница ящика): четыре своих
    копии разошлись бы молча на первой правке.
    """

    def session(tenant_id: uuid.UUID) -> AbstractAsyncContextManager[Any]:
        return db.unit_of_work(
            Actor(
                kind="system",
                id=UserId(_CONTOUR_JOURNAL_ACTOR_ID),
                tenant=TenantId(tenant_id),
                capabilities=frozenset(),
            )
        )

    return session


async def _agent_serve() -> int:
    """Процесс агента целиком: адреса → баннер → консюмер → сверка → SIGTERM."""
    addresses = _agent_addresses()
    if addresses is None:
        return _EX_CONFIG
    nats_url, worker_url = addresses

    from corecrm.adapters import agent_consumer
    from corecrm.adapters.agent_worker import agent_channel
    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.app.agent.loop import reconcile_stale_runs

    _agent_banner(nats_url=nats_url, worker_url=worker_url)

    try:
        db = _Database()
    except RuntimeError as bad:
        _say(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()

    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        # Сигнал приходит в главный поток между байткодами; Event.set() без
        # await безопасен — ожидающая корутина проснётся на ближайшем тике.
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    try:
        async with agent_channel() as channel:
            bus = _agent_bus(db)
            # Тенанты, ходы которых этот процесс видел. Сверка идёт по ним, а не
            # по всем: список тенантов кросс-тенантной двери у этого процесса
            # нет, и заводить её ради watchdog'а значило бы открыть вторую
            # definer-дверь под фоновую задачу. Замыкание при этом полное:
            # незакрытый ход остался от НЕподтверждённого сообщения, JetStream
            # перевыдаст его, и тенант вернётся в набор первым же триггером.
            seen: set[uuid.UUID] = set()

            async def deps_for(tenant_id: uuid.UUID) -> AgentDeps:
                deps = await _agent_deps_for(db, bus, channel, tenant_id)
                seen.add(tenant_id)
                return deps

            async def reconcile() -> None:
                """Сверка незакрытых ходов и напоминания — МЕЖДУ проходами.

                Отдельного сервиса под один SELECT не заводится: его пришлось бы
                отдельно поставлять, отдельно объяснять и отдельно чинить.
                Транзакция берётся у шины (``unit_of_work_for``) — правило
                видимости у сверки обязано быть тем же, что у хода, иначе агент,
                записавший предложение, и агент, читающий ленту, видели бы
                разные множества строк. Права актора сверки — та же функция, что
                у хода (:func:`_agent_rights`, план ``12-14``).
                """
                for tenant_id in tuple(seen):
                    actor = await _reconcile_actor(db, bus, tenant_id)
                    if actor is None:
                        continue
                    async with bus.unit_of_work_for(actor) as uow:
                        await reconcile_stale_runs(uow)
                        # Напоминание о просроченных задачах — ВТОРАЯ работа
                        # того же прохода, и второго планировщика под неё не
                        # заводится по тому же доводу, что записан выше про
                        # сверку: отдельный сервис под один SELECT пришлось бы
                        # отдельно поставлять, отдельно объяснять и отдельно
                        # чинить.
                        #
                        # Транзакция ОДНА на обе работы намеренно: сверка и
                        # напоминание читают один тенант в один момент, и две
                        # транзакции подряд дали бы два разных «сейчас» — тот
                        # же класс дефекта, из-за которого полосы экрана 21
                        # считаются одним запросом.
                        await remind_about_overdue_tasks(uow)

                    # ТРЕТЬЯ работа того же прохода — дайджест (AUDIT-11), и
                    # третьего планировщика под неё не заводится по тому же
                    # доводу. Стоит ВНЕ транзакции выше намеренно: у дайджеста
                    # транзакций две и разной видимости — актором процесса он
                    # узнаёт период и адресата, актором ПОЛУЧАТЕЛЯ собирает
                    # содержимое (T-06-14-01). Слить их в одну значило бы
                    # собрать отчёт под тем, кто видит весь тенант.
                    #
                    # Отказ не роняет проход: цикл, упавший на дайджесте, унёс
                    # бы с собой сверку зависших ходов и напоминания — три
                    # работы вместо одной. Причину пишет лог, разбор — у
                    # `send_the_digest`.
                    try:
                        await send_the_digest(db, bus, actor)
                    except Exception as failed:
                        log.warning("agent.digest.failed", error=type(failed).__name__)

            runner = asyncio.create_task(
                agent_consumer.run_agent_consumer(
                    nats_url=nats_url,
                    deps_for=deps_for,
                    reconcile=reconcile,
                    journal=_contour_journal(db),
                )
            )
            return await _agent_wait(runner, stop)
    finally:
        await db.close()


def _cmd_agent(_args: argparse.Namespace) -> int:
    """Поднять фонового агента.

    Цикл событий создаётся как в `_cmd_relay` и по той же причине: асинхронный
    psycopg на Windows требует SelectorEventLoop. Конфиг — только из окружения
    (три адреса): топология контура и модель безопасности, не параметры вызова.

    Слой — первым, до адресов (WR-D02 ревью фазы 12): агент читает реестры слоя
    (``layer_tools()`` в правах хода, ``handler_for`` шины), но только на первом
    триггере. Сломанный слой всплыл бы там — отказом ``unexpected``, строкой журнала
    контура и перевыдачей того же триггера по кругу, на каждом триггере, пока процесс
    жив. Контракт ``12-11`` — процесс со сломанным слоем не стартует.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(_agent_serve(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_agent_serve())


# ------------------------------------------------------------------ docparse
#
# Третий durable-консюмер контура (план 08-04): загруженный документ
# разбирается воркером, страницы нарезаются ЕДИНСТВЕННЫМ нарезчиком и ложатся
# в индекс.
#
# ОТДЕЛЬНЫЙ процесс, а не задача внутри `agent` или `api` — тем же доводом, что
# вынес агента из релея (решение координатора K-4). У разбора другой домен
# отказа (файловая система плюс канал к воркеру), другой таймаут (660 с против
# 600 у хода) и другая единица работы. А главное — другой класс очереди: разбор
# берёт слот НИЖЕ вопроса человека, и совмещение с процессом, отвечающим
# браузеру, сделало бы его неостановимым без остановки API.


def _docparse_addresses() -> tuple[str, str] | None:
    """Адреса контура для процесса разбора, либо ``None`` с названным пропуском.

    **Три адреса, и без ЛЮБОГО из них работы нет вовсе** — поэтому все три дают
    ``EX_CONFIG``, а не баннер. Ровно как у агента и по той же причине: у
    процесса, вся работа которого состоит из «прочитать событие, спросить
    воркера, записать в базу», отсутствие любого из трёх означает не деградацию,
    а остановку.

    Тексты отказов РАЗНЫЕ намеренно: код 78 сообщает «контур собран неверно» и
    не сообщает, чем именно, — а разбирать это будет человек, у которого перед
    глазами один упавший контейнер из двенадцати.
    """
    settings = get_settings()
    nats_url = settings.nats_url.strip()
    if not nats_url:
        _say_err(
            "FATAL: CORECRM_NATS_URL не задан: разбору неоткуда взять повод. "
            "Документ разбирается по событию document.attach из JetStream, а не "
            "опросом базы — в поставке адрес несёт compose-сервис docparse."
        )
        return None
    if not settings.database_url.strip():
        _say_err(
            "FATAL: CORECRM_DATABASE_URL не задан: разбор пишет страницы "
            "(app.document_page) и фрагменты (public.content_span) — писать некуда."
        )
        return None
    worker_url = settings.worker_url.strip()
    if not worker_url:
        _say_err(
            "FATAL: CORECRM_WORKER_URL не задан: документ разбирать нечем. "
            "Движок импортирует ровно один процесс продукта, и это воркер; "
            "вторая копия политики чтения документа была бы форком де-факто."
        )
        return None
    return nats_url, worker_url


def _docparse_banner(*, nats_url: str, worker_url: str) -> None:
    """Стартовый баннер фактического состояния процесса разбора.

    **Третья строка — про агента, и она обязательна.** С этого плана каждый
    разобранный документ публикует ``interaction.created``, то есть БУДИТ
    фонового агента: у того тот же фильтр. Администратор, читающий лог, обязан
    узнать это здесь, а не из выросшего числа ходов в журнале.
    """
    from corecrm.adapters import doc_consumer
    from corecrm.adapters.document_worker import PARSE_TIMEOUT_SECONDS
    from corecrm.app.documents.report import PAGE_WITHOUT_TEXT_CHARS_MAX

    _say(
        f"docparse: события {nats_url}, durable-консюмер "
        f"{doc_consumer.DURABLE_NAME}, ack_wait {doc_consumer.ACK_WAIT_SECONDS:.0f} с"
    )
    _say(
        f"docparse: разбор у воркера {worker_url}, таймаут обращения "
        f"{PARSE_TIMEOUT_SECONDS:.0f} с, порог страницы без текста "
        f"{PAGE_WITHOUT_TEXT_CHARS_MAX} знаков"
    )
    _say(
        "docparse: каждый разобранный документ публикует interaction.created — "
        "то есть будит фонового агента (у него тот же фильтр)"
    )


async def _docparse_serve() -> int:
    """Процесс разбора целиком: адреса → баннер → консюмер → SIGTERM.

    Тяжёлые модули импортируются ВНУТРИ обработчика — тот же довод, что у
    `_agent_serve` и `_cmd_seed`: `corecrm serve` за ними не ходит ни разу.
    """
    addresses = _docparse_addresses()
    if addresses is None:
        return _EX_CONFIG
    nats_url, worker_url = addresses

    from corecrm.adapters import doc_consumer
    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.adapters.document_worker import document_parser

    _docparse_banner(nats_url=nats_url, worker_url=worker_url)

    try:
        db = _Database()
    except RuntimeError as bad:
        _say(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()

    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    try:
        async with document_parser() as parser:

            def _session(tenant_id: uuid.UUID) -> Any:
                """Транзакция тенанта — ТОЙ ЖЕ функцией, что приём почты и канала.

                Своей функции здесь НЕТ намеренно, и это не экономия строки:
                видимость расширяется до тенанта ровно в одном месте бэкенда
                (`_ingest_uow`, D-19), и третья функция была бы третьим местом,
                где правило можно изменить. Обстановка совпадает дословно —
                системный актор без строки `app_user` не проходит
                RESTRICTIVE-политику `content_span`, и без расширения разбор не
                записал бы ни одного фрагмента.
                """
                return _ingest_uow(db, tenant_id)

            async def deps_for(tenant_id: uuid.UUID) -> Any:
                return doc_consumer.ParseDeps(session=_session, parser=parser)

            runner = asyncio.create_task(
                doc_consumer.run_doc_consumer(
                    nats_url=nats_url, deps_for=deps_for, journal=_contour_journal(db)
                )
            )
            return await _docparse_wait(runner, stop)
    finally:
        await db.close()


async def _docparse_wait(runner: asyncio.Task[None], stop: asyncio.Event) -> int:
    """Ждать SIGTERM или смерть цикла. Форма `_agent_wait`, обе ветви несущие.

    Вечный цикл штатно не возвращается: возврат означает исключение, пережившее
    reconnect-обвязку, — оно пробрасывается, а не сворачивается в код 0.

    SIGTERM отменяет цикл между документами. Разбор, шедший в этот момент, НЕ
    теряется: его сообщение не подтверждено (``ack`` стоит ПОСЛЕ записи),
    поэтому JetStream перевыдаст событие, а заявка ``parse_state`` не даст
    записать страницы дважды.
    """
    stop_task = asyncio.create_task(stop.wait())
    done, _pending = await asyncio.wait({runner, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    if runner in done:
        stop_task.cancel()
        await runner
        return 1
    runner.cancel()
    try:
        await runner
    except asyncio.CancelledError:
        pass
    _say(
        "docparse: SIGTERM — цикл остановлен; идущий разбор возобновит "
        "переотправка события, а заявка parse_state не даст записать дважды"
    )
    return 0


def _cmd_docparse(_args: argparse.Namespace) -> int:
    """Поднять процесс разбора документов.

    Цикл событий создаётся как в `_cmd_relay` и по той же причине: асинхронный
    psycopg на Windows требует SelectorEventLoop. Конфиг — только из окружения
    (три адреса): топология контура и модель безопасности, не параметры вызова.
    """
    if sys.platform == "win32":
        return asyncio.run(_docparse_serve(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_docparse_serve())


# ---------------------------------------------------------------- transcribe
#
# Четвёртый durable-консюмер контура (план 09-09): присоединённая запись звонка
# расшифровывается воркером, реплики нарезаются ЕДИНСТВЕННЫМ нарезчиком и
# ложатся в индекс.
#
# ОТДЕЛЬНЫЙ процесс, а не задача внутри `docparse` — тем же доводом, которым
# разбор вынесен из агента. У расшифровки другой таймаут (2320 с против 660),
# другой домен отказа (формат записи и веса распознавателя) и другой КЛАСС
# очереди: `stt` стоит ПОСЛЕДНИМ по рангу и вытесняется первым. Совмещение с
# разбором дало бы одному из двух чужой таймаут, и первый же длинный звонок
# оборвал бы соседа.


def _transcribe_addresses() -> tuple[str, str] | None:
    """Адреса контура для процесса расшифровки, либо ``None`` с названным пропуском.

    Три адреса, и без ЛЮБОГО из них работы нет вовсе — форма и довод
    :func:`_docparse_addresses` дословно. Тексты отказов РАЗНЫЕ намеренно: код 78
    сообщает «контур собран неверно» и не сообщает, чем именно.
    """
    settings = get_settings()
    nats_url = settings.nats_url.strip()
    if not nats_url:
        _say_err(
            "FATAL: CORECRM_NATS_URL не задан: расшифровке неоткуда взять повод. "
            "Звонок расшифровывается по событию call.attach_recording из "
            "JetStream, а не опросом базы."
        )
        return None
    if not settings.database_url.strip():
        _say_err(
            "FATAL: CORECRM_DATABASE_URL не задан: расшифровка пишет версию "
            "(app.call_transcript), реплики (app.call_reply) и фрагменты "
            "(public.content_span) — писать некуда."
        )
        return None
    worker_url = settings.worker_url.strip()
    if not worker_url:
        _say_err(
            "FATAL: CORECRM_WORKER_URL не задан: звонок расшифровывать нечем. "
            "Распознаватель живёт в процессе воркера, и вторая копия политики "
            "загрузки весов была бы форком де-факто."
        )
        return None
    return nats_url, worker_url


def _transcribe_banner(*, nats_url: str, worker_url: str) -> None:
    """Стартовый баннер фактического состояния процесса расшифровки.

    **Третья строка — про агента, и она обязательна.** С этого плана каждая
    записанная расшифровка публикует ``interaction.created``, то есть БУДИТ
    фонового агента ВТОРОЙ раз на том же звонке: у того тот же фильтр.
    Администратор, читающий лог, обязан узнать это здесь, а не из выросшего
    числа ходов в журнале.
    """
    from corecrm.adapters import stt_consumer
    from corecrm.adapters.stt_worker import TRANSCRIBE_TIMEOUT_SECONDS

    _say(
        f"transcribe: события {nats_url}, durable-консюмер "
        f"{stt_consumer.DURABLE_NAME}, ack_wait {stt_consumer.ACK_WAIT_SECONDS:.0f} с"
    )
    _say(
        f"transcribe: расшифровка у воркера {worker_url}, таймаут обращения "
        f"{TRANSCRIBE_TIMEOUT_SECONDS:.0f} с, класс очереди stt — ПОСЛЕДНИЙ по рангу"
    )
    _say(
        "transcribe: каждая записанная расшифровка публикует interaction.created — "
        "то есть будит фонового агента ВТОРОЙ раз на том же звонке"
    )


async def _transcribe_serve() -> int:
    """Процесс расшифровки целиком: адреса → баннер → консюмер → SIGTERM."""
    addresses = _transcribe_addresses()
    if addresses is None:
        return _EX_CONFIG
    nats_url, worker_url = addresses

    from corecrm.adapters import stt_consumer
    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.adapters.stt_worker import call_transcriber

    _transcribe_banner(nats_url=nats_url, worker_url=worker_url)

    try:
        db = _Database()
    except RuntimeError as bad:
        _say(f"FATAL: {bad}")
        return _EX_CONFIG
    await db.open()

    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _handle)
    except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
        pass

    try:
        async with call_transcriber() as transcriber:

            def _session(tenant_id: uuid.UUID) -> Any:
                """Транзакция тенанта — ТОЙ ЖЕ функцией, что приём почты и разбор.

                Своей функции здесь НЕТ намеренно: видимость расширяется до
                тенанта ровно в одном месте бэкенда (`_ingest_uow`, D-19), и
                четвёртая функция была бы четвёртым местом, где правило можно
                изменить.
                """
                return _ingest_uow(db, tenant_id)

            async def deps_for(tenant_id: uuid.UUID) -> Any:
                return stt_consumer.TranscribeDeps(session=_session, transcriber=transcriber)

            runner = asyncio.create_task(
                stt_consumer.run_stt_consumer(
                    nats_url=nats_url, deps_for=deps_for, journal=_contour_journal(db)
                )
            )
            return await _transcribe_wait(runner, stop)
    finally:
        await db.close()


async def _transcribe_wait(runner: asyncio.Task[None], stop: asyncio.Event) -> int:
    """Ждать SIGTERM или смерть цикла. Форма `_docparse_wait`, обе ветви несущие.

    SIGTERM отменяет цикл между звонками. Расшифровка, шедшая в этот момент, **не
    теряется**, и механизмов у этого ДВА — оба названы именами, потому что
    прежняя редакция этой докстроки объясняла сохранность механизмом, которого не
    было, и от такой лжи не краснело ничего (план `09-18`).

    1. **Возврат заявки.** Отмена задачи приходит `CancelledError`, и она
       перехвачена в `transcribe_one` веткой `except BaseException`: заявку
       снимает `release_to_the_queue`, звонок возвращается в `queued`. Это верно
       для ВСЯКОГО отказа после заявки, а не только для нетерминального отказа
       расшифровки.
    2. **Возврат по времени.** Если процесс убит жёстко и возврат не доехал,
       звонок вернёт `release_stuck_transcription` через `TRANSCRIPTION_WAIT` от
       момента заявки (ревизия 0050) и той же транзакцией опубликует событие
       присоединения заново.

    Сообщение при этом **не подтверждается** (`ack` стоит ПОСЛЕ записи и только
    по исходу), поэтому JetStream выдаст событие снова; перевыдача, упёршаяся в
    ещё живую расшифровку, вернёт `SttOutcome.STILL_RUNNING` и сообщение не
    подтвердит — следующая попытка придёт через `stt_consumer.ACK_WAIT_SECONDS`.
    """
    stop_task = asyncio.create_task(stop.wait())
    done, _pending = await asyncio.wait({runner, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    if runner in done:
        stop_task.cancel()
        await runner
        return 1
    runner.cancel()
    try:
        await runner
    except asyncio.CancelledError:
        pass
    _say(
        "transcribe: SIGTERM — цикл остановлен; идущую расшифровку возобновит "
        "переотправка события, а заявка состояния не даст записать дважды"
    )
    return 0


def _cmd_transcribe(_args: argparse.Namespace) -> int:
    """Поднять процесс расшифровки звонков.

    Цикл событий создаётся как в `_cmd_docparse` и по той же причине:
    асинхронный psycopg на Windows требует SelectorEventLoop.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(_transcribe_serve(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_transcribe_serve())


# ------------------------------------------------------------------------ ari
#
# Приёмник событий Asterisk ARI (CHAN-08, план 09-19). Пятый процесс контура и
# ПЕРВЫЙ, чей источник — не JetStream, а сокет чужой системы. Отличие несущее и
# названо здесь, а не обнаруживается: у сокета НЕТ КУРСОРА.
#
# ОТДЕЛЬНЫЙ процесс, а не задача внутри `transcribe` — тем же доводом, которым
# разбор вынесен из агента: у приёмника другой источник (сокет против pull-
# консюмера), другой домен отказа (перезапуск АТС против таймаута весов) и
# другая единица работы (кадр против звонка целиком). Совмещение дало бы одному
# из двух чужую политику переподключения.
#
# ОДИН ПРОЦЕСС НА ВСЕ КОНТУРЫ (план 12.1-12, решение владельца «Настройки АТС»,
# D-09-28). До плана АТС и тенант приезжали окружением, и у заказчика с двумя АТС
# процессов было два. Теперь АТС контура — его конфигурация (строка
# app.telephony_config, ревизия 0048, часть «Телефония» tenant configure), процесс
# читает перечень дверью app.telephony_list() и держит по сокету на АТС — форма
# приёма почты (app.mailbox_list(), граница ящика плана 11-24).


#: Перечень АТС всех контуров — дверью ревизии ``0048`` (план ``12.1-12``, ``D-09-28``).
#: Зовётся в транзакции НУЛЕВОГО тенанта (``_INGEST_NO_TENANT``): RLS с таким GUC не отдаёт
#: ни одной строки, и транзакция физически не читает ничего, кроме объявленной двери. Форма
#: ``_MAILBOXES_SQL`` — та же граница, что у приёма почты.
_PBX_LIST_SQL: Final = (
    "select tenant_id, pbx_host, pbx_port, pbx_app, pbx_username, pbx_password_file,"
    " keep_copy_on_pbx from app.telephony_list()"
)

#: Как часто процесс перечитывает перечень АТС, секунд. Новая или изменённая АТС контура
#: (``tenant configure``, часть «Телефония») подхватывается следующим чтением, без
#: перезапуска; снятая — закрывает свой сокет. Минута — порядок, в котором оператор ждёт
#: результата настройки, а цена чтения — один запрос к двери.
_ARI_LIST_SECONDS: Final = 60

#: Пауза перед новой попыткой АТС, отказавшей целиком, секунд. Отказ — это исчерпанный бюджет
#: реконнекта адаптера (``RECONNECT_ATTEMPTS``) либо пустой файл пароля; пауза — предел числа
#: строк журнала контура (не больше строки в минуту на сломанную АТС, довод ``D-11-41``).
_ARI_RETRY_SECONDS: Final = 60

#: Ключ реестра компонентов, которым приёмник подписывает строку журнала контура. Ключ
#: реестра, а не имя сервиса compose: у ``ari`` они совпадают, но дверь сверяет с реестром.
_ARI_COMPONENT: Final = "ari"

#: Ни у одного контура АТС нет — ОДНА строка на переход в это состояние, а не на чтение.
_ARI_NO_PBX: Final = (
    "ari: АТС не настроена ни у одного контура — жду конфигурацию (tenant configure, "
    "раздел [telephony]); перечень перечитывается каждые {seconds} с"
)


@dataclass(frozen=True)
class _PbxRow:
    """Строка ``app.telephony_list()``: АТС одного контура, кросс-тенантно (форма ``_MailboxRow``).

    Пароль — ПУТЁМ: значения нет ни в строке, ни в этом объекте; содержимое файла читает
    адаптер под каждое подключение.
    """

    tenant_id: uuid.UUID
    host: str
    port: int
    app: str
    username: str
    password_file: str
    #: Политика копии записи на АТС (решение владельца). Читает забор записи (план ``12.1-14``).
    keep_copy_on_pbx: bool

    def credentials(self) -> AriCredentials:
        """Учётка адаптера — тот же :class:`AriCredentials`, что был у процесса окружения."""
        from corecrm.adapters.ari_client import AriCredentials as _AriCredentials

        return _AriCredentials(
            host=self.host,
            port=self.port,
            app=self.app,
            username=self.username,
            password_file=Path(self.password_file),
        )


async def _ari_pbxes(db: Database) -> list[_PbxRow]:
    """АТС всех контуров — через объявленную definer-дверь ``app.telephony_list()``.

    Надгробие (ревизия ``0047``) дверь отфильтровывает сама: сокет к АТС удалённого контура
    процесс не поднимет.
    """
    async with db.unit_of_work(_ingest_actor(_INGEST_NO_TENANT)) as uow:
        cursor = await uow.execute(_PBX_LIST_SQL)
        rows = await cursor.fetchall()
    return [
        _PbxRow(
            tenant_id=uuid.UUID(str(row[0])),
            host=str(row[1]),
            port=int(row[2]),
            app=str(row[3]),
            username=str(row[4]),
            password_file=str(row[5]),
            keep_copy_on_pbx=bool(row[6]),
        )
        for row in rows or []
    ]


def _ari_password_missing(path: str) -> bool:
    """Файла пароля нет, он не читается или пуст.

    Пустой файл — законное состояние до настройки (каталог создаёт ``bin/corecrm up``, пароль
    кладёт администратор из ``ari.conf`` АТС). Подключение с пустым паролем получило бы 401
    пять раз подряд и строку «АТС не приняла подключение», которая отправила бы чинить
    ``ari.conf``, а не файл контура. Содержимое ЧИТАЕТСЯ, но не СОХРАНЯЕТСЯ: значение живёт в
    одном месте и берётся адаптером под каждое подключение. ``ValueError`` рядом с ``OSError`` —
    про кодировку (форма ``_ingest_password``).
    """
    try:
        return not Path(path).read_text("utf-8").strip()
    except (OSError, ValueError):
        return True


def _ari_failure_of(failed: BaseException) -> Failure:
    """Код строки журнала для отказа АТС контура — по ТИПУ отказа.

    Тип адаптера слою ``app`` недоступен, поэтому отказ транспорта к :data:`PBX_UNREACHABLE`
    сводит сам писатель (прецедент ``_ingest_failure_of``); остальное — ``classify``.
    """
    from corecrm.adapters.ari_client import AriError

    if isinstance(failed, AriError):
        return PBX_UNREACHABLE
    return classify(failed)


def _ari_banner() -> None:
    """Стартовый баннер процесса: один процесс на все контуры, реконнект, следствие для агента.

    **Первая строка — про источник АТС.** Процесс один на установку и берёт АТС каждого
    контура из его конфигурации (план ``12.1-12``, ``D-09-28``): тот, кто ищет переменные
    окружения прежнего приёмника, обязан прочитать здесь, где они теперь.

    **Третья строка — про агента, и она обязательна.** Каждое записанное событие звонка
    публикует ``interaction.created``, то есть БУДИТ фонового агента. Форма и довод — третья
    строка баннера ``transcribe`` дословно.

    Числа политики реконнекта читаются У ПРОДУКТА: баннер с вписанными литералами начинает
    врать с точностью до секунды в день правки констант.
    """
    from corecrm.adapters.ari_client import RECONNECT_ATTEMPTS, RECONNECT_PAUSE_SECONDS

    _say(
        "ari: один процесс на все контуры — АТС каждого контура берётся из его конфигурации "
        f"(tenant configure, раздел [telephony]) дверью app.telephony_list(); перечень "
        f"перечитывается каждые {_ARI_LIST_SECONDS} с, отказ АТС одного контура — строка его "
        f"журнала и повтор через {_ARI_RETRY_SECONDS} с, соседние АТС не трогаются"
    )
    # «попыток», а не «попытки»: число читается У ПРОДУКТА (и обязано), а шаблон с
    # числительным согласуется только со своим литералом.
    _say(
        f"ari: реконнект — попыток подряд {RECONNECT_ATTEMPTS}, пауза "
        f"{RECONNECT_PAUSE_SECONDS:.0f} с; сокет, ПРИНЯВШИЙ ХОТЬ ОДИН КАДР, бюджет "
        f"сбрасывает — перезапуск АТС канал переживает, а сокет, который молча "
        f"закрывается, бюджет тратит"
    )
    _say(
        "ari: каждое записанное событие звонка публикует interaction.created — "
        "то есть будит фонового агента (у него тот же фильтр)"
    )


def _ari_pbx_banner(row: _PbxRow) -> None:
    """Строка АТС контура при подъёме её сокета: контур, адрес, приложение, пользователь.

    Адрес — ``AriCredentials.public_address``, БЕЗ учётки: полный адрес подключения несёт
    пароль, и официальный образец ``ast_ari_websocket.py`` логирует именно его (``T-09-07-01``).
    """
    credentials = row.credentials()
    _say(
        f"ari: контур {row.tenant_id}: события {credentials.public_address}, Stasis-приложение "
        f"{row.app}, пользователь {row.username}"
    )


def _ari_bridge(
    db: Database,
    tenant_id: uuid.UUID,
    *,
    on_finished: Callable[[uuid.UUID], None] | None = None,
) -> Callable[[Any], Awaitable[None]]:
    """Мост «кадр сокета → строка звонка» в транзакции тенанта. Замыкание над контуром.

    ``on_finished`` (план ``12.1-14``) — побудка забора записи: событие, ДОПИСАВШЕЕ конец
    звонка (``ChannelDestroyed``), после коммита отдаёт адрес строки звонка процессу, и забор
    опрашивает АТС сразу, а не по расписанию.

    **Функция-фабрика, а не замыкание внутри ``_ari_serve``, и это ПРАВКА ПО
    ЗАМЕРУ.** Замыканием мост недостижим ни одним узлом: снаружи `_ari_serve`
    его имени не существует. Первая же редакция, написанная замыканием, несла
    дефект, при котором НИ ОДНО событие не записывалось бы (явный ``commit()``
    внутри блока ``connection.transaction()`` psycopg запрещает), и ни один из
    трёх узлов плана этого не показал — им нечего было звать. Мост, который
    нельзя выполнить, — это мост, про который известно только то, что он
    скомпилировался.

    Сборка зависимостей при этом по-прежнему живёт В ПРОЦЕССЕ, а не в адаптере:
    «консюмер знает про очередь, а не про то, из чего собран контур». Адаптеру
    про базу знать не положено, и крючок ``on_event`` существует ровно затем,
    чтобы он и не знал.

    **Транзакция открывается делегатом ``_ingest_uow``.** Своей сборки актора
    здесь НЕТ намеренно: видимость расширяется до тенанта ровно в одном месте
    бэкенда (``D-19``), и приёмник АТС становится ПЯТЫМ его пользователем, а не
    пятым местом, где правило можно изменить.

    **Коммитит КОНТЕКСТНЫЙ МЕНЕДЖЕР, а не эта функция.** ``unit_of_work``
    держит блок ``connection.transaction()``: чистый выход коммитит, исключение
    откатывает. Явный ``commit()`` внутри такого блока psycopg запрещает
    (``Explicit commit() forbidden within a Transaction context``). Отсюда форма
    ниже: исходы, при которых писать нечего, поднимают исключение ИЗ блока и
    откатываются; успех выходит чисто и коммитится; строка журнала успеха
    печатается ПОСЛЕ блока, то есть после коммита, — иначе она сообщала бы о
    записи, которой ещё нет.

    **ОГРАНИЧЕНИЕ, КОТОРОЕ НАДО ЗНАТЬ ЗАРАНЕЕ: у сокета НЕТ КУРСОРА.** Событие,
    не записанное из-за отказа базы, НЕ перевыдаётся — в отличие от JetStream,
    где неподтверждённое сообщение вернётся через ``ack_wait``. Перезапросить
    кадр у АТС нечем.

    Починка есть, она ЧАСТИЧНАЯ, и назвать её обязательно: потерянный
    ``StasisStart`` не теряет разговор целиком — ``ChannelDestroyed`` того же
    ``linkedid`` заведёт строку сам (план ``09-16``). Потерянным остаётся ровно
    то, что несло ТОЛЬКО начало.

    Исходов приёмника четыре, и МОЛЧА не проходит ни один: строка журнала, не
    различающая отказы, — та же тихая заглушка, только в эксплуатации.
    """
    from corecrm.app.telephony.ingest import (
        LINKEDID_VAR,
        CallAlreadyRecorded,
        LinkedIdMissing,
        record_call_event,
    )

    async def on_event(event: Any) -> None:
        try:
            async with _ingest_uow(db, tenant_id) as uow:
                recorded = await record_call_event(uow, tenant_id=tenant_id, event=event)
        except LinkedIdMissing as unkeyed:
            # НЕ гасится молча: тихого отката на `Channel.id` не бывает нигде, и
            # строка обязана назвать НЕНАСТРОЕННОЕ у заказчика.
            log.warning(
                "ari.ingest.unkeyed",
                tenant_id=str(tenant_id),
                event_type=str(event.get("type", "")),
                needs=LINKEDID_VAR,
                error=str(unkeyed),
            )
            return
        except CallAlreadyRecorded as repeat:
            # СОСТОЯНИЕ, а не ошибка: сюда приходит второе плечо того же
            # разговора — ровно то, ради чего ключом взят `linkedid`.
            log.info(
                "ari.event.repeat",
                tenant_id=str(tenant_id),
                call_id=repeat.call_id,
                recorded_at=repeat.recorded_at.isoformat(),
            )
            return

        if recorded is None:
            # Событие известного типа, на котором приёмник вернул `None`. Имя НЕ
            # `ari.event.dropped`: то занято диспетчером адаптера и значит другое
            # — «АТС прислала тип, который мы не обрабатываем». Два разных отказа
            # под одним именем лишили бы администратора ровно того различения,
            # ради которого заведён `ari.session.ended`.
            log.info(
                "ari.ingest.dropped",
                tenant_id=str(tenant_id),
                event_type=str(event.get("type", "")),
            )
            return

        # Номер второй стороны в журнал НЕ едет: он персональные данные, и
        # журнал эксплуатации не место, где они появляются впервые.
        log.info(
            "ari.event.finished" if recorded.finished else "ari.event.recorded",
            tenant_id=str(tenant_id),
            call_id=recorded.call_id,
            call_row_id=str(recorded.call_row_id),
            identified=recorded.client_id is not None,
        )
        if recorded.finished and on_finished is not None:
            on_finished(recorded.call_row_id)

    return on_event


def _ari_guarded(
    bridge: Callable[[Any], Awaitable[None]], tenant_id: uuid.UUID
) -> Callable[[Any], Awaitable[None]]:
    """Обёртка второго уровня отказа: всякий НЕОЖИДАННЫЙ отказ — строка и продолжение.

    Форма ``*.loop.retry`` соседей (``nats_relay``, ``stt_consumer``,
    ``agent_consumer``): уровней отказа два, и они различимы. Без второго один
    обрыв соединения с базой уронил бы сокет, а вместе с ним — приём ВСЕХ
    последующих звонков: отказ одного события стал бы отказом канала.

    **Цена названа: эта же обёртка глушит и дефект кода.** Ровно она скрыла
    первую редакцию моста, звавшую запрещённый ``commit()``, — каждое событие
    отказывало бы строкой ``ari.event.failed``, а процесс выглядел бы живым.
    Отсюда правило: мост обязан быть достижим узлом, а не только этой обёрткой.

    **ЧИСЛО ПОДРЯД ИДУЩИХ ОТКАЗОВ ЕДЕТ В СТРОКУ, И ЭТО НЕ УКРАШЕНИЕ.** Обрыв
    базы на полчаса даёт N строк ``ari.event.failed`` и НОЛЬ звонков в истории —
    при живом контейнере, здоровом сокете и ``restart: unless-stopped``, который
    ничего не перезапустит. У сокета курсора нет, эти события потеряны насовсем
    (частичная починка через ``ChannelDestroyed`` работает, только если упал
    именно ``StasisStart``). Без ``consecutive`` одиночный отказ и получасовой
    обрыв выглядят в журнале ОДИНАКОВО, и «канал стоит» неотличимо от «одно
    событие не записалось».

    Порога, после которого процесс падает, здесь НЕТ, и это отложено записью, а
    не умолчано: падать по числу отказов значит выбрать политику жизненного
    цикла процесса, а выбор этот принадлежит тому, кто держит поставку.
    Ограничение записано долгом ``D-09-31`` с ценой и условием возврата.
    """
    #: Сколько отказов подряд. Обнуляется ПЕРВЫМ же успехом: предмет — «канал
    #: стоит», а не «за смену случилось N отказов», и счётчик без обнуления
    #: мерил бы второе.
    consecutive = 0

    async def guarded(event: Any) -> None:
        nonlocal consecutive
        try:
            await bridge(event)
        # Широкий перехват — ПРЕДМЕТ этой ветви, а не небрежность: отказ одного
        # события не должен становиться отказом канала.
        except Exception as failure:
            consecutive += 1
            log.error(
                "ari.event.failed",
                tenant_id=str(tenant_id),
                event_type=str(event.get("type", "")),
                error=repr(failure),
                consecutive=consecutive,
            )
            return
        consecutive = 0

    return guarded


#: Отметка УСПЕШНОГО ОПРОСА АТС (ревизия ``0041``, ``CHAN-12``).
#:
#: Чем она НЕ является: ``max(app.call.started_at)`` — это последний ЗВОНОК, а
#: приёмник, стоящий сутки без звонков, обязан выглядеть работающим, если он
#: держит связь с АТС; тенант без звонков и тенант с выключенным приёмником по
#: звонкам неразличимы. Поэтому писателей ДВА, и оба про связь, а не про звонок:
#:
#: * :func:`_ari_on_connected` — сокет событий ПОДНЯЛСЯ (крючок
#:   ``AriClient.on_connected``); отказ подключения до крючка не доходит;
#: * :func:`_ari_marked` — событие ПРИНЯТО и мост вернулся без отказа, каким бы
#:   ни был исход (строка заведена, повтор второго плеча, отброс приёмником).
#:   Отказ моста (``ari.event.failed`` у ``_ari_guarded``) отметку НЕ ставит.
#:
#: **Два ограничения названы, а не умолчаны** (``D-11-04``). Подключение
#: свидетельствует о связи слабее кадра: handshake принимает всякий, кто слушает
#: порт (докстрока ``AriClient.run``), — прокси, принимающий и рвущий соединение,
#: получит отметку на каждой попытке, пока бюджет реконнекта не кончится и
#: процесс не упадёт. И сессия, открытая сутками без звонков, держит отметку
#: моментом подключения: она не стареет «сама», её обновляет только событие или
#: переподключение. Порог «свежести» выбирает читатель (план ``11-10``).
#:
#: Ключ — тенант: строка конфига телефонии одна на тенанта. Строки нет — нет и
#: отметки, и это говорится строкой журнала при подключении, а не молчит.
_ARI_POLL_SUCCESS_SQL: Final = (
    "update app.telephony_config set last_success_at = now() where tenant_id = %s"
)


async def _ari_mark_success(db: Database, tenant_id: uuid.UUID) -> bool:
    """Отметить успешный опрос АТС. ``False`` — строки конфига телефонии у тенанта нет."""
    async with _ingest_uow(db, tenant_id) as uow:
        cursor = await uow.execute(_ARI_POLL_SUCCESS_SQL, (str(tenant_id),))
        return bool(cursor.rowcount)


def _ari_marked(
    bridge: Callable[[Any], Awaitable[None]], db: Database, tenant_id: uuid.UUID
) -> Callable[[Any], Awaitable[None]]:
    """Мост с отметкой успеха: событие принято и мост вернулся БЕЗ отказа.

    Стоит ВНУТРИ ``_ari_guarded``: отказ моста пробрасывается отсюда наверх
    нетронутым и отметки не получает. Отказ самой отметки моста не роняет и
    событием не считается — у него своя строка журнала, иначе записанный звонок
    выглядел бы в журнале незаписанным.

    Строки журнала на УСПЕХЕ нет намеренно: исходы моста различимы ровно
    четырьмя строками (узел ``test_the_bridge_says_its_four_outcomes_apart…``),
    и пятая на каждом событии сделала бы журнал звонков вдвое длиннее ни о чём.
    """

    async def marked(event: Any) -> None:
        await bridge(event)
        try:
            await _ari_mark_success(db, tenant_id)
        except Exception as failure:
            log.error("ari.poll_success.failed", tenant_id=str(tenant_id), error=repr(failure))

    return marked


def _ari_on_connected(db: Database, tenant_id: uuid.UUID) -> Callable[[], Awaitable[None]]:
    """Крючок ``AriClient.on_connected``: сокет событий поднялся — отметить опрос.

    Не бросает НИЧЕГО: крючок исполняется внутри цикла событий адаптера, и
    отказ базы здесь не имеет права уронить приём звонков. Отсутствие строки
    конфига — строка журнала: иначе экран печатал бы «успеха ещё не было» про
    приёмник, который работает, и причину было бы не найти.
    """

    async def on_connected() -> None:
        try:
            marked = await _ari_mark_success(db, tenant_id)
        except Exception as failure:
            log.error("ari.poll_success.failed", tenant_id=str(tenant_id), error=repr(failure))
            return
        if not marked:
            log.warning(
                "ari.poll_success.unrecorded",
                tenant_id=str(tenant_id),
                reason="у тенанта нет строки app.telephony_config — успеху некуда лечь",
            )

    return on_connected


# ------------------------------------------------------------ ari: забор записи
#
# План 12.1-14 (критерий 5 § Phase 12.1, D-09-17, D-09-18): байты записи разговора
# процесс ari забирает с АТС контура сам — HTTP GET хранимой записи тем же адресом и
# учёткой (adapters/ari_http.py; сокетом АТС двоичное не отдаёт — 406, спайк 12.1-11).
# Правила — что спросить и когда — живут в app/telephony/fetch.py без сети; здесь —
# процесс: опрос по расписанию, стейджинг со счётом sha256, команда шины, сверка и
# снятие копии на АТС. Байты никогда не читаются из каталога monitor АТС, и путь к ним
# в контуре не строится из имени от АТС: только storage.path_for(тенант, хэш).


#: Актор забора записи — системный, с ОДНИМ правом ``call:update``. Отдельный идентификатор,
#: а не актор приёма: строка журнала действий называет, КТО присоединил запись, и «процесс
#: приёма звонков» и «забор записи с АТС» в ней различимы.
_ARI_FETCH_ACTOR_ID: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://ari/recording-fetch")

#: Сколько звонков контура забор опрашивает ОДНОВРЕМЕННО. После перезапуска процесса у
#: контура бывает очередь ждущих звонков; без предела каждый из них спросил бы АТС сразу.
#: Паузы между опросами предел не держат — только сам опрос и скачивание.
_ARI_FETCH_PARALLEL: Final = 4

#: Кусок чтения при сверке sha256 файла в хранилище: файл до двух часов звука, читать его
#: целиком в память незачем.
_ARI_VERIFY_CHUNK: Final = 1 << 20

#: Хэши дорожек звонка — сверка «присоединено то, что скачано» перед снятием копии на АТС.
_ARI_TRACK_HASHES_SQL: Final = "select content_hash from app.call_track where call_uuid = %s"

#: Подтверждение снятия копии плеча на АТС (ревизия ``0050``, ``D-12.1-31``): ``DELETE`` ответил
#: 204 (снята) или 404 (её уже не было). Под RLS контура; второй раз момент не переписывается.
_ARI_COPY_REMOVED_SQL: Final = (
    "update app.call_track set pbx_copy_removed_at = now()"
    " where call_uuid = %s and side = %s"
    "   and pbx_copy_removed_at is null and pbx_copy_kept_at is null"
)

#: Отметка «копия плеча оставлена на АТС по политике контура» (``keep_copy_on_pbx``, ревизия
#: ``0050``, ``D-12.1-34``): снимать её было не нужно, и повтор её не тронет — после выключения
#: политики тоже. Взаимоисключающая с подтверждением снятия; второй раз не переписывается.
_ARI_COPY_KEPT_SQL: Final = (
    "update app.call_track set pbx_copy_kept_at = now()"
    " where call_uuid = %s and side = %s"
    "   and pbx_copy_removed_at is null and pbx_copy_kept_at is null"
)

#: Дорожки контура, чья судьба копии на АТС не записана, — работа повтора (``D-12.1-31``): нет
#: ни подтверждения снятия, ни отметки «оставлена по политике» (``D-12.1-34``). Ключ разговора —
#: со строки звонка: из него и стороны правило ``fetch.pbx_copy_name`` выводит имя копии, а имя
#: дорожки решает, брал ли её забор с АТС вообще.
_ARI_UNCONFIRMED_SQL: Final = (
    "select t.call_uuid, c.call_id, t.side, t.content_hash, t.filename"
    "  from app.call_track as t"
    "  join app.call as c on c.tenant_id = t.tenant_id and c.id = t.call_uuid"
    " where t.pbx_copy_removed_at is null and t.pbx_copy_kept_at is null"
    " order by t.attached_at, t.call_uuid, t.side"
)

#: Как часто процесс ``ari`` повторяет снятие неподтверждённых копий на АТС, секунд
#: (``D-12.1-31``). Первый проход — при старте задачи контура: обрыв между присоединением и
#: ``DELETE`` случается именно на перезапуске. Десять минут — как у прохода ``sweep``: копия
#: сверх срока лишняя, а не недостающая, и на перезапуске её снимает первый же проход; таймер —
#: для АТС, которая не ответила в момент старта.
_ARI_COPY_RETRY_SECONDS: Final = 600


class _FetchOutcome(StrEnum):
    """Чем кончился забор записи одного звонка. Ни один исход не молчит в журнале процесса."""

    #: Обе дорожки присоединены; копии на АТС сняты, если контур не выключил удаление.
    ATTACHED = "attached"
    #: К пределу нашлась одна дорожка — присоединена она одна, строка журнала контура.
    ATTACHED_ONE = "attached_one"
    #: Предел наступил, записи на АТС нет; ``no_recording`` поставит сметание (``12.1-13``).
    GAVE_UP = "gave_up"
    #: Звонок перестал ждать запись не нашими руками (сметание, присоединение по HTTP).
    SETTLED = "settled"
    #: Шина отвергла присоединение (формат, состояние звонка) — копия на АТС сохранена.
    REFUSED = "refused"
    #: ``linkedid`` звонка не нашей формы — имя записи не собирается.
    UNKEYED = "unkeyed"


def _ari_fetch_actor(tenant_id: uuid.UUID) -> Actor:
    """Системный актор забора записи тенанта: право ровно ``call:update``."""
    from corecrm.app.commands.call_attach_recording import ATTACH_CAPABILITY
    from corecrm.domain.access import capability

    return Actor(
        kind="system",
        id=UserId(_ARI_FETCH_ACTOR_ID),
        tenant=TenantId(tenant_id),
        capabilities=frozenset({capability(ATTACH_CAPABILITY)}),
    )


class _HashingSink:
    """Приёмник потока, считающий sha256 по мере записи — форма стейджинга ``api/documents``."""

    def __init__(self, target: BinaryIO) -> None:
        self._target = target
        self.digest = hashlib.sha256()

    def write(self, data: bytes) -> int:
        self.digest.update(data)
        return self._target.write(data)


@dataclass(frozen=True)
class _Taken:
    """Дорожка, забранная с АТС и положенная в хранилище контура."""

    name: str
    side: str
    content_hash: str
    recording_format: str


async def _ari_download(
    store: Any, tenant_id: uuid.UUID, credentials: AriCredentials, name: str, *, transport: Any
) -> str | None:
    """Байты одной дорожки — в хранилище контура по адресу ``path_for(тенант, хэш)``.

    Поток идёт в файл стейджинга, sha256 считается по мере чтения, конечное имя ставит
    ``store.put`` одним переносом. ``None`` — записи на АТС больше нет (404 между опросом
    формата и скачиванием): стейджинг убирает свой файл сам.
    """
    from corecrm.adapters import ari_http

    with store.staging() as temp:
        with Path(temp).open("wb") as handle:
            sink = _HashingSink(handle)
            present = await ari_http.fetch_stored(credentials, name, sink, transport=transport)
        if not present:
            return None
        digest = sink.digest.hexdigest()
        store.put(tenant_id, temp, digest)
    return digest


def _ari_stored_digest(store: Any, tenant_id: uuid.UUID, content_hash: str) -> str | None:
    """sha256 байтов, ЛЕЖАЩИХ в хранилище под адресом дорожки; ``None`` — их там нет."""
    from corecrm.app.documents.storage import DocumentStoreUnavailable

    try:
        handle = store.open(tenant_id, content_hash)
    except DocumentStoreUnavailable:
        return None
    digest = hashlib.sha256()
    with handle:
        while chunk := handle.read(_ARI_VERIFY_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


async def _ari_journal_once(
    journal: TenantSession, tenant_id: uuid.UUID, failure: Failure, said: set[str]
) -> None:
    """Строка журнала контура — ОДНА на звонок и код: опросов до предела — десятки."""
    if failure.code in said:
        return
    said.add(failure.code)
    await journal_failure(journal, tenant_id, component=_ARI_COMPONENT, failure=failure)


async def _ari_release_copies(
    db: Database,
    row: _PbxRow,
    call_uuid: uuid.UUID,
    taken: list[_Taken],
    *,
    store: Any,
    transport: Any,
    journal: TenantSession,
    said: set[str],
) -> None:
    """Снять копии на АТС — только ПРОВЕРЕННО присоединённые и только если контур не против.

    Проверки две, и обе про то, что копия на АТС перестала быть последней верной
    (``T-12.1-14-04``): дорожка с этим хэшем есть у звонка (присоединение легло), и байты,
    лежащие в хранилище под её адресом, дают тот же sha256, что скачанные. Не сошлось — копия
    остаётся, строка журнала контура называет том хранилища.

    **Снятие ПОДТВЕРЖДАЕТСЯ колонкой дорожки** (``pbx_copy_removed_at``, ревизия ``0050``,
    ``D-12.1-31``): процесс, убитый между коммитом присоединения и ``DELETE``, оставил бы копию
    навсегда — звонок уже ``queued``, и перечень ждущих его не находит. Неподтверждённые
    дорожки доводит повтор (:func:`_ari_release_pending`) при старте и по таймеру.

    **Копия, оставленная по политике, помечается** (``pbx_copy_kept_at``, ``D-12.1-34``, решение
    владельца «не трогать старые»): без отметки она была бы неотличима от прерванного снятия, и
    выключение ``keep_copy_on_pbx`` сняло бы повтором копии ВСЕХ записей, забранных при «хранить».
    """
    from corecrm.adapters import ari_http
    from corecrm.adapters.ari_client import AriError

    tenant = str(row.tenant_id)
    if row.keep_copy_on_pbx:
        async with _ingest_uow(db, row.tenant_id) as uow:
            for track in taken:
                await uow.execute(_ARI_COPY_KEPT_SQL, (str(call_uuid), track.side))
        log.info("ari.fetch.copy_kept", tenant_id=tenant, call_uuid=str(call_uuid))
        return
    async with _ingest_uow(db, row.tenant_id) as uow:
        cursor = await uow.execute(_ARI_TRACK_HASHES_SQL, (str(call_uuid),))
        attached = {str(found[0]).strip() for found in await cursor.fetchall()}
    credentials = row.credentials()
    for track in taken:
        stored = _ari_stored_digest(store, row.tenant_id, track.content_hash)
        if track.content_hash not in attached or stored != track.content_hash:
            log.error(
                "ari.fetch.unverified",
                tenant_id=tenant,
                call_uuid=str(call_uuid),
                name=track.name,
                attached=track.content_hash in attached,
                stored_matches=stored == track.content_hash,
            )
            await journal_failure(
                journal, row.tenant_id, component=_ARI_COMPONENT, failure=PBX_RECORDING_UNVERIFIED
            )
            continue
        try:
            deleted = await ari_http.delete_stored(credentials, track.name, transport=transport)
        except AriError as failure:
            log.warning(
                "ari.fetch.delete_failed",
                tenant_id=tenant,
                call_uuid=str(call_uuid),
                name=track.name,
                error=type(failure).__name__,
            )
            await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_UNREACHABLE, said)
            continue
        async with _ingest_uow(db, row.tenant_id) as uow:
            await uow.execute(_ARI_COPY_REMOVED_SQL, (str(call_uuid), track.side))
        log.info(
            "ari.fetch.copy_deleted",
            tenant_id=tenant,
            call_uuid=str(call_uuid),
            name=track.name,
            existed=deleted,
        )


async def _ari_release_pending(
    db: Database,
    row: _PbxRow,
    *,
    store: Any,
    transport: Any,
    journal: TenantSession,
) -> int:
    """Повтор снятия копий на АТС, чьё снятие не подтверждено (``D-12.1-31``). Число снятых.

    Звонок, чей процесс убит между присоединением и ``DELETE``, уже ``queued``: перечень ждущих
    его не находит, и без повтора копия на АТС жила бы навсегда — срок хранения продукта
    (152-ФЗ) снимает только копию в контуре. Решение координатора: чинить (выбор владельца
    «данные в одном месте»), а не записывать ограничением.

    * **Политика контура первой:** ``keep_copy_on_pbx`` — ни одного ``DELETE``; дорожкам забора
      без отметки (обрыв между присоединением и отметкой) повтор ставит «оставлена по политике»
      — то, что поставил бы прерванный забор (``D-12.1-34``).
    * **Только прерванные снятия:** дорожка с отметкой «оставлена по политике» не выбирается —
      выключение ``keep_copy_on_pbx`` действует на новые записи, старые копии на АТС не
      трогаются (решение владельца ``D-12.1-34``).
    * **Только копии, взятые забором:** имя копии — обращение имени дорожки
      (:func:`~corecrm.app.telephony.fetch.pbx_copy_name`); дорожка сида и обратного заполнения
      ``0049`` пропускается, ``DELETE`` за чужим файлом на АТС заказчика не уходит.
    * **Та же сверка, что у первого снятия:** байты в томе под адресом дорожки дают её sha256 —
      иначе копия на АТС может оказаться последней верной и остаётся (строка журнала ОДНА на
      проход: повтор идёт по таймеру, и строка на каждую дорожку раз в десять минут затопила бы
      вкладку «Здоровье»).
    * **404 — подтверждение:** копии на АТС нет, повторять нечего.
    * **АТС не ответила** — строка журнала, проход контура прерывается: остальные копии ждут
      следующего прохода, а не перебирают отказы.
    """
    from corecrm.adapters import ari_http
    from corecrm.adapters.ari_client import AriError
    from corecrm.app.telephony import fetch

    async with _ingest_uow(db, row.tenant_id) as uow:
        cursor = await uow.execute(_ARI_UNCONFIRMED_SQL)
        pending = await cursor.fetchall()
    tenant = str(row.tenant_id)
    if row.keep_copy_on_pbx:
        kept = [
            (call_uuid, side)
            for call_uuid, call_id, side, _hash, filename in pending
            if fetch.pbx_copy_name(str(call_id), str(side), str(filename)) is not None
        ]
        if kept:
            async with _ingest_uow(db, row.tenant_id) as uow:
                for call_uuid, side in kept:
                    await uow.execute(_ARI_COPY_KEPT_SQL, (str(call_uuid), str(side)))
            log.info("ari.copy.kept_marked", tenant_id=tenant, tracks=len(kept))
        return 0
    credentials = row.credentials()
    said: set[str] = set()
    removed = 0
    for call_uuid, call_id, side, content_hash, filename in pending:
        name = fetch.pbx_copy_name(str(call_id), str(side), str(filename))
        if name is None:
            continue
        digest = str(content_hash).strip()
        if _ari_stored_digest(store, row.tenant_id, digest) != digest:
            log.error("ari.copy.unverified", tenant_id=tenant, call_uuid=str(call_uuid), name=name)
            await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_UNVERIFIED, said)
            continue
        try:
            existed = await ari_http.delete_stored(credentials, name, transport=transport)
        except AriError as failure:
            log.warning(
                "ari.copy.delete_failed",
                tenant_id=tenant,
                call_uuid=str(call_uuid),
                name=name,
                error=type(failure).__name__,
            )
            await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_UNREACHABLE, said)
            break
        async with _ingest_uow(db, row.tenant_id) as uow:
            await uow.execute(_ARI_COPY_REMOVED_SQL, (str(call_uuid), str(side)))
        removed += 1
        log.info(
            "ari.copy.removed",
            tenant_id=tenant,
            call_uuid=str(call_uuid),
            name=name,
            existed=existed,
        )
    return removed


async def _ari_copy_retrying(
    fetcher: Any,
    tenant_id: uuid.UUID,
    *,
    pause: Callable[[float], Awaitable[None]] | None = None,
) -> None:
    """Таймер повтора снятия копий: проход СРАЗУ, затем раз в :data:`_ARI_COPY_RETRY_SECONDS`.

    Живёт задачей рядом с сокетом АТС контура (:func:`_ari_pbx`) и переживает его реконнекты.
    Отказ прохода (база, хранилище) — строка журнала процесса и следующий проход по таймеру:
    таймер, умерший на первом отказе, вернул бы ровно ту вечную копию, ради которой написан.
    Текст исключения в строку не идёт — только класс (в тексте адаптера бывает адрес).
    """
    wait: Callable[[float], Awaitable[None]] = asyncio.sleep if pause is None else pause
    while True:
        try:
            removed = await fetcher.release_pending()
        except Exception as failure:
            log.error(
                "ari.copy.retry_failed", tenant_id=str(tenant_id), error=type(failure).__name__
            )
        else:
            if removed:
                log.info("ari.copy.retried", tenant_id=str(tenant_id), removed=removed)
        await wait(_ARI_COPY_RETRY_SECONDS)


async def _ari_take(
    db: Database,
    row: _PbxRow,
    call_uuid: uuid.UUID,
    tracks: list[Any],
    formats: dict[str, str | None],
    *,
    one: bool,
    store: Any,
    transport: Any,
    journal: TenantSession,
    said: set[str],
) -> _FetchOutcome | None:
    """Скачать найденные дорожки, присоединить их командой шины, сверить и снять копии.

    ``None`` — дорожка исчезла между опросом и скачиванием: забор продолжает ждать.
    Отказ АТС (:class:`~corecrm.adapters.ari_client.AriError`) поднимается к опросу — тот
    считает его неудавшейся попыткой и пробует по расписанию.
    """
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.base import CommandRejected
    from corecrm.app.commands.call_attach_recording import AttachCallRecording, AttachedTrack
    from corecrm.app.telephony import recording

    tenant = str(row.tenant_id)
    credentials = row.credentials()
    taken: list[_Taken] = []
    for track in tracks:
        try:
            recording_format = recording.pinned_format(str(formats[track.leg]))
        except recording.RecordingFormatNotSupported:
            log.warning(
                "ari.fetch.format_refused",
                tenant_id=tenant,
                call_uuid=str(call_uuid),
                name=track.name,
                recording_format=str(formats[track.leg]),
            )
            await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_REFUSED, said)
            return _FetchOutcome.REFUSED
        digest = await _ari_download(
            store, row.tenant_id, credentials, track.name, transport=transport
        )
        if digest is None:
            log.info(
                "ari.fetch.vanished", tenant_id=tenant, call_uuid=str(call_uuid), name=track.name
            )
            return None
        taken.append(_Taken(track.name, track.side, digest, recording_format))

    command = AttachCallRecording(
        call_uuid=call_uuid,
        tracks=[
            AttachedTrack(
                content_hash=item.content_hash,
                side=item.side,
                filename=f"{item.name}{recording.suffix_of(item.recording_format)}",
                recording_format=item.recording_format,
            )
            for item in taken
        ],
    )
    # Ключ — звонок и ХЭШИ: повторная доставка тех же байтов (перезапуск после присоединения)
    # возвращает прежний исход, а не второе присоединение.
    key = f"ari-fetch:{call_uuid}:" + ":".join(item.content_hash[:16] for item in taken)
    try:
        outcome = await CommandBus(db, documents=store).execute(
            command, _ari_fetch_actor(row.tenant_id), idempotency_key=key
        )
    except CommandRejected as refused:
        log.warning(
            "ari.fetch.refused",
            tenant_id=tenant,
            call_uuid=str(call_uuid),
            error=type(refused).__name__,
        )
        await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_REFUSED, said)
        return _FetchOutcome.REFUSED
    if outcome.outcome != "ok":
        log.warning(
            "ari.fetch.refused",
            tenant_id=tenant,
            call_uuid=str(call_uuid),
            outcome=outcome.outcome,
            action_id=outcome.action_id,
        )
        await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_REFUSED, said)
        return _FetchOutcome.REFUSED
    log.info(
        "ari.fetch.attached",
        tenant_id=tenant,
        call_uuid=str(call_uuid),
        tracks=len(taken),
        action_id=outcome.action_id,
        replayed=outcome.replayed,
    )
    if one:
        log.warning(
            "ari.fetch.one_track", tenant_id=tenant, call_uuid=str(call_uuid), name=taken[0].name
        )
        await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_ONE_TRACK, said)
    await _ari_release_copies(
        db, row, call_uuid, taken, store=store, transport=transport, journal=journal, said=said
    )
    return _FetchOutcome.ATTACHED_ONE if one else _FetchOutcome.ATTACHED


async def _ari_fetch_call(
    db: Database,
    row: _PbxRow,
    call: Any,
    *,
    journal: TenantSession,
    store: Any = None,
    transport: Any = None,
    pause: Callable[[float], Awaitable[bool | None]] | None = None,
    clock: Callable[[], datetime] | None = None,
    gate: asyncio.Semaphore | None = None,
) -> _FetchOutcome:
    """Забор записи ОДНОГО звонка: опрос по расписанию до обеих дорожек или до предела.

    Тот самый цикл, что исполняет процесс ``ari`` (:class:`_AriFetcher`), — его зовёт и узел
    живой АТС (``test_pbx_recording_fetch.py``). Каждая попытка спрашивает формат обеих
    дорожек (дешёвый JSON); байты тянутся, только когда пора присоединять: обе на месте —
    сразу, одна — лишь к пределу ожидания. Отказ АТС — строка журнала контура один раз на
    звонок и повтор по расписанию. Между попытками строка звонка перечитывается: конец
    разговора мог дописаться (предел уточняется), звонок мог перестать ждать запись.

    ``pause`` — ожидание между попытками; ``True`` из него значит «разбудили концом
    звонка», и расписание начинается заново. ``clock``, ``store``, ``transport`` — швы
    узлов; в процессе они по умолчанию.
    """
    from corecrm.adapters import ari_http
    from corecrm.adapters.ari_client import AriError
    from corecrm.adapters.file_store import FileDocumentStore
    from corecrm.app.telephony import fetch, recording

    store = FileDocumentStore() if store is None else store
    tick: Callable[[], datetime] = (lambda: datetime.now(UTC)) if clock is None else clock
    wait_for: Callable[[float], Awaitable[bool | None]] = asyncio.sleep if pause is None else pause
    tenant = str(row.tenant_id)
    try:
        names = fetch.track_names(call.call_id)
    except fetch.LinkedIdRefused:
        log.warning("ari.fetch.unkeyed", tenant_id=tenant, call_uuid=str(call.call_uuid))
        return _FetchOutcome.UNKEYED
    credentials = row.credentials()
    said: set[str] = set()
    attempt = 0
    current = call
    while True:
        since_end = tick() - fetch.call_end(current.started_at, current.duration_ms)
        pause_for = fetch.next_poll(attempt, since_end)
        final = pause_for is None
        try:
            async with gate if gate is not None else contextlib.nullcontext():
                formats = {
                    track.leg: await ari_http.stored_format(
                        credentials, track.name, transport=transport
                    )
                    for track in names
                }
                present = frozenset(leg for leg, found in formats.items() if found)
                decision = fetch.decide(present, final=final)
                if decision in (fetch.Decision.ATTACH, fetch.Decision.ATTACH_ONE):
                    taken = await _ari_take(
                        db,
                        row,
                        current.call_uuid,
                        [track for track in names if track.leg in present],
                        formats,
                        one=decision is fetch.Decision.ATTACH_ONE,
                        store=store,
                        transport=transport,
                        journal=journal,
                        said=said,
                    )
                    if taken is not None:
                        return taken
        except AriError as failure:
            log.warning(
                "ari.fetch.unreachable",
                tenant_id=tenant,
                call_uuid=str(call.call_uuid),
                attempt=attempt,
                error=type(failure).__name__,
            )
            await _ari_journal_once(journal, row.tenant_id, PBX_RECORDING_UNREACHABLE, said)
        if pause_for is None:
            # Предел: записи нет (или АТС молчит до конца) — сдаться; `no_recording` поставит
            # сметание. Требование к диалплану названо, иначе чинить начнут не там.
            log.warning(
                "ari.fetch.given_up",
                tenant_id=tenant,
                call_uuid=str(call.call_uuid),
                waited=str(recording.DELIVERY_WAIT),
                requirement=recording.PATH_TO_THE_BYTES_IS_A_DELIVERY_REQUIREMENT,
            )
            return _FetchOutcome.GAVE_UP
        nudged = await wait_for(pause_for.total_seconds())
        attempt = 0 if nudged else attempt + 1
        async with _ingest_uow(db, row.tenant_id) as uow:
            current = await recording.awaiting_call(uow, call_uuid=call.call_uuid)
        if current is None:
            log.info("ari.fetch.settled", tenant_id=tenant, call_uuid=str(call.call_uuid))
            return _FetchOutcome.SETTLED


class _AriFetcher:
    """Забор записи контура: по задаче на ждущий звонок, побудка концом звонка, снятие задач.

    Источников работы два, и оба без курсора: **перечень** звонков в ``awaiting_recording``
    (:meth:`scan` — на каждом подключении сокета АТС, то есть и при старте процесса, и после
    перезапуска АТС) и **конец звонка** (:meth:`wake` из моста — ``ChannelDestroyed``
    дописал итог). Звонок, чья задача уже идёт, второй не получает: побудка обрывает её
    паузу, и расписание начинается заново от дописанного конца.
    """

    def __init__(
        self,
        db: Database,
        row: _PbxRow,
        *,
        journal: TenantSession,
        store: Any = None,
        transport: Any = None,
        pause: Callable[[float], Awaitable[bool | None]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._row = row
        self._journal = journal
        self._store = store
        self._transport = transport
        self._pause = pause
        self._clock = clock
        self._gate = asyncio.Semaphore(_ARI_FETCH_PARALLEL)
        self._running: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._nudges: dict[uuid.UUID, asyncio.Event] = {}
        self._releasing = asyncio.Lock()

    async def release_pending(self) -> int:
        """Повтор снятия неподтверждённых копий на АТС контура (``D-12.1-31``). Число снятых.

        Проходы не перекрываются (замок): таймер и старт задачи могли бы послать один и тот же
        ``DELETE`` дважды — безвредно (второй получит 404), но и незачем.
        """
        from corecrm.adapters.file_store import FileDocumentStore

        store = FileDocumentStore() if self._store is None else self._store
        async with self._releasing:
            return await _ari_release_pending(
                self._db, self._row, store=store, transport=self._transport, journal=self._journal
            )

    async def scan(self) -> int:
        """Поднять забор каждого звонка контура, ждущего запись. Возвращает их число."""
        from corecrm.app.telephony import recording

        async with _ingest_uow(self._db, self._row.tenant_id) as uow:
            calls = await recording.awaiting_calls(uow)
        for call in calls:
            self._spawn(call.call_uuid, call)
        return len(calls)

    def wake(self, call_uuid: uuid.UUID) -> None:
        """Конец звонка дописан: идущий забор — опросить сейчас, нет забора — поднять."""
        nudge = self._nudges.get(call_uuid)
        if nudge is not None:
            nudge.set()
            return
        self._spawn(call_uuid, None)

    def _spawn(self, call_uuid: uuid.UUID, call: Any) -> None:
        if call_uuid in self._running:
            return
        nudge = asyncio.Event()
        self._nudges[call_uuid] = nudge
        task = asyncio.create_task(self._run(call_uuid, call, nudge))
        self._running[call_uuid] = task

        def forget(_done: asyncio.Task[None]) -> None:
            self._running.pop(call_uuid, None)
            self._nudges.pop(call_uuid, None)

        task.add_done_callback(forget)

    async def _run(self, call_uuid: uuid.UUID, call: Any, nudge: asyncio.Event) -> None:
        from corecrm.app.telephony import recording

        async def pause(seconds: float) -> bool | None:
            if self._pause is not None:
                return await self._pause(seconds)
            nudge.clear()
            try:
                await asyncio.wait_for(nudge.wait(), timeout=seconds)
            except TimeoutError:
                return False
            return True

        tenant = str(self._row.tenant_id)
        try:
            if call is None:
                async with _ingest_uow(self._db, self._row.tenant_id) as uow:
                    call = await recording.awaiting_call(uow, call_uuid=call_uuid)
                if call is None:
                    return
            outcome = await _ari_fetch_call(
                self._db,
                self._row,
                call,
                journal=self._journal,
                store=self._store,
                transport=self._transport,
                pause=pause,
                clock=self._clock,
                gate=self._gate,
            )
            log.info(
                "ari.fetch.done", tenant_id=tenant, call_uuid=str(call_uuid), outcome=str(outcome)
            )
        # Широкий перехват — ПРЕДМЕТ: отказ забора одного звонка (база, хранилище) не роняет
        # сокет контура. Звонок остаётся ждать и находится следующим перечнем.
        except Exception as failure:
            log.error(
                "ari.fetch.failed",
                tenant_id=tenant,
                call_uuid=str(call_uuid),
                error=type(failure).__name__,
            )
            await journal_failure(
                self._journal,
                self._row.tenant_id,
                component=_ARI_COMPONENT,
                failure=classify(failure),
            )

    async def drain(self) -> None:
        """Дождаться всех идущих заборов (узлы; процесс ждёт их только на снятии)."""
        while self._running:
            await asyncio.gather(*list(self._running.values()), return_exceptions=True)

    async def close(self) -> None:
        """Снять все заборы и дождаться их: снятие без ожидания снятием не является."""
        for task in list(self._running.values()):
            await _ari_cancel(task)


def _ari_subscribing(
    bridge: Callable[[Any], Awaitable[None]],
    subscribe: Callable[[str], Awaitable[Any]],
    tenant_id: uuid.UUID,
) -> Callable[[Any], Awaitable[None]]:
    """``D-12.1-23``: на ``StasisStart`` подписаться на канал ЗАДАЧЕЙ, затем отдать событие мосту.

    С подпиской ``subscribeAll=false`` канал, положивший трубку в Stasis, уходит из приложения
    раньше разрушения, и ``ChannelDestroyed`` — единственное событие, дописывающее конец звонка
    и будящее забор записи, — не приходит (спайк ``12.1-11``, 6 звонков из 6). Явная подписка
    после ``StasisStart`` его возвращает. Задачей, а не ожиданием: ответ на кадр команды читает
    тот же цикл адаптера, что принёс событие, и ожидание здесь держало бы его до таймаута.
    Отказ подписки — строка журнала процесса; событие до моста доходит в любом случае.
    """
    pending: set[asyncio.Task[None]] = set()

    async def subscribed(channel_id: str) -> None:
        try:
            await subscribe(channel_id)
        except Exception as failure:
            log.warning(
                "ari.subscribe.failed",
                tenant_id=str(tenant_id),
                channel_id=channel_id,
                error=type(failure).__name__,
            )
            return
        log.info("ari.subscribe.channel", tenant_id=str(tenant_id), channel_id=channel_id)

    async def on_event(event: Any) -> None:
        if str(event.get("type", "")) == "StasisStart":
            channel = event.get("channel")
            channel_id = str(channel.get("id", "")) if isinstance(channel, dict) else ""
            if channel_id:
                task = asyncio.create_task(subscribed(channel_id))
                pending.add(task)
                task.add_done_callback(pending.discard)
        await bridge(event)

    return on_event


def _ari_scanning(
    connected: Callable[[], Awaitable[None]], fetcher: _AriFetcher, tenant_id: uuid.UUID
) -> Callable[[], Awaitable[None]]:
    """Крючок подключения сокета: отметить опрос АТС, затем поднять забор ждущих звонков.

    Подключение — и старт процесса, и возвращение после перезапуска АТС: звонки, чей конец
    пришёлся на время без сокета, находятся перечнем. Не бросает ничего — крючок исполняется
    внутри цикла событий адаптера.
    """

    async def on_connected() -> None:
        await connected()
        try:
            waiting = await fetcher.scan()
        except Exception as failure:
            log.error(
                "ari.fetch.scan_failed", tenant_id=str(tenant_id), error=type(failure).__name__
            )
            return
        if waiting:
            log.info("ari.fetch.scan", tenant_id=str(tenant_id), waiting=waiting)

    return on_connected


async def _ari_pbx(db: Database, row: _PbxRow, *, journal: TenantSession) -> None:
    """АТС ОДНОГО контура: сокет событий и повтор с паузой — отказ остаётся в границе контура.

    **Граница контура — форма границы ящика почты** (``_ingest_cycles``, план ``11-24``):
    процесс один на установку (план ``12.1-12``), и отказ АТС одного контура, ставший отказом
    процесса, унёс бы звонки всех контуров (T-12.1-12-04). Поэтому исчерпанный бюджет
    реконнекта адаптера (``AriUnreachable``) и пустой файл пароля ложатся строкой журнала
    СВОЕГО контура (компонент ``ari``, код — :func:`_ari_failure_of` либо
    :data:`PBX_PASSWORD_MISSING`), а через :data:`_ARI_RETRY_SECONDS` эта же задача
    пробует снова: следующая попытка и есть детектор излечения (пароль положили, АТС
    поднялась). Текст исключения ни в строку процесса, ни в журнал не идёт — только класс и
    код: в тексте адаптера бывает адрес.

    **Мост и отметки — прежние** (``_ari_guarded``/``_ari_marked``/``_ari_on_connected``):
    отказ одного СОБЫТИЯ — строка ``ari.event.failed``, отказ АТС — строка журнала контура.
    Уровней отказа по-прежнему два, и они различимы.

    **Забор записи (план ``12.1-14``) живёт в той же задаче контура** — :class:`_AriFetcher`,
    один на контур и переживающий реконнекты сокета: на каждом подключении он поднимает забор
    звонков в ``awaiting_recording`` (старт процесса и возвращение АТС), а конец звонка
    будит забор именно его. Подписка на канал после ``StasisStart`` (``D-12.1-23``) —
    :func:`_ari_subscribing`: без неё ``ChannelDestroyed`` не приходит.

    **Повтор снятия копий на АТС (``D-12.1-31``) — задача той же границы:**
    :func:`_ari_copy_retrying` проходит СРАЗУ при старте задачи контура и дальше по таймеру,
    переживает реконнекты сокета и снимается вместе с задачей контура.
    """
    from corecrm.adapters.ari_client import AriClient

    credentials = row.credentials()
    tenant = str(row.tenant_id)
    fetcher = _AriFetcher(db, row, journal=journal)
    copies = asyncio.create_task(_ari_copy_retrying(fetcher, row.tenant_id))
    try:
        while True:
            failure: Failure
            if _ari_password_missing(row.password_file):
                failure = PBX_PASSWORD_MISSING
                log.warning("ari.pbx.password_missing", tenant_id=tenant, path=row.password_file)
            else:
                # Отметка успеха стоит ВНУТРИ охраны: отказ моста её не получает (`_ari_marked`).
                bridge = _ari_guarded(
                    _ari_marked(
                        _ari_bridge(db, row.tenant_id, on_finished=fetcher.wake),
                        db,
                        row.tenant_id,
                    ),
                    row.tenant_id,
                )
                # Подписке нужен клиент, а клиенту — обработчик с подпиской: клиент этой
                # попытки кладётся в её собственный держатель ПОСЛЕ сборки и читается в момент
                # подписки (держатель — новый на каждую попытку, привязан умолчанием).
                attempt: list[Any] = []

                async def subscribe(channel_id: str, attempt: list[Any] = attempt) -> Any:
                    return await attempt[0].subscribe_channel(channel_id)

                client = AriClient(
                    credentials,
                    on_event=_ari_subscribing(bridge, subscribe, row.tenant_id),
                    on_connected=_ari_scanning(
                        _ari_on_connected(db, row.tenant_id), fetcher, row.tenant_id
                    ),
                )
                attempt.append(client)
                try:
                    await client.run()
                # Широкий перехват — ПРЕДМЕТ этой ветви: граница контура, а не процесса.
                except Exception as failed:
                    failure = _ari_failure_of(failed)
                    log.error(
                        "ari.pbx.failed",
                        tenant_id=tenant,
                        code=failure.code,
                        error=type(failed).__name__,
                    )
                else:  # pragma: no cover - цикл адаптера без отказа не кончается (докстрока run)
                    failure = UNEXPECTED
                    log.error("ari.pbx.ended", tenant_id=tenant)
            await journal_failure(journal, row.tenant_id, component=_ARI_COMPONENT, failure=failure)
            _say(
                f"ari: АТС контура {row.tenant_id} отказала ({failure.code}) — повтор через "
                f"{_ARI_RETRY_SECONDS} с; АТС других контуров работают"
            )
            await asyncio.sleep(_ARI_RETRY_SECONDS)
    finally:
        await _ari_cancel(copies)
        await fetcher.close()


async def _ari_pause(stop: asyncio.Event, seconds: float) -> None:
    """Подождать ``seconds`` или SIGTERM — что раньше. Спящий надзор узнал бы о сигнале поздно."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


async def _ari_retire(tenant_id: uuid.UUID, task: asyncio.Task[None]) -> None:
    """Снять задачу АТС: живую — отменой с ожиданием, умершую — строкой журнала, не пробросом.

    Задача АТС кончаться не должна (её петля бесконечна, отказы она держит сама); кончившаяся —
    дефект, и надзор её перезапустит. Проброс её исключения отсюда убил бы надзор, а с ним —
    АТС всех контуров: ровно то, от чего граница контура и заведена.
    """
    if not task.done():
        await _ari_cancel(task)
        return
    if task.cancelled():
        return
    failure = task.exception()
    if failure is not None:
        log.error("ari.pbx.died", tenant_id=str(tenant_id), error=type(failure).__name__)


async def _ari_supervise(db: Database, *, stop: asyncio.Event, journal: TenantSession) -> None:
    """Надзор: перечень АТС дверью → по задаче-сокету на каждую АТС → перечитать с паузой.

    Решение владельца фазы 12.1 «Настройки АТС» (``D-09-28``): один процесс ``ari`` на все
    контуры, АТС контура — его конфигурация. Правила надзора:

    * **сверка, а не перезапуск** — АТС, чья строка не изменилась, живёт; изменённая
      (адрес, приложение, пользователь, путь пароля, политика копии) — снимается и поднимается
      заново; снятая с конфигурации — закрывает сокет; новая — поднимается при следующем
      чтении перечня, без перезапуска процесса;
    * **ни одной АТС** — законное состояние установки до настройки: процесс жив, перечитывает
      перечень и говорит об этом ОДНОЙ строкой на переход в это состояние (до плана здесь был
      код 78 и ``restart: unless-stopped`` по кругу);
    * **перечень не прочитан** (база недоступна) — строка журнала процесса и повтор через
      интервал; сокеты, уже поднятые, живут;
    * **SIGTERM** — выход из петли и снятие всех задач АТС в ``finally``.
    """
    running: dict[uuid.UUID, tuple[_PbxRow, asyncio.Task[None]]] = {}
    said_none = False
    try:
        while not stop.is_set():
            try:
                rows = await _ari_pbxes(db)
            except Exception as failure:
                log.error("ari.list.failed", error=type(failure).__name__)
                _say(
                    f"ari: перечень АТС не прочитан ({type(failure).__name__}) — повтор через "
                    f"{_ARI_LIST_SECONDS} с, поднятые сокеты живут"
                )
            else:
                wanted = {row.tenant_id: row for row in rows}
                for tenant_id, (row, task) in list(running.items()):
                    if wanted.get(tenant_id) == row and not task.done():
                        continue
                    del running[tenant_id]
                    await _ari_retire(tenant_id, task)
                    if tenant_id not in wanted:
                        log.info("ari.pbx.removed", tenant_id=str(tenant_id))
                        _say(f"ari: АТС контура {tenant_id} снята с конфигурации — сокет закрыт")
                for tenant_id, row in wanted.items():
                    if tenant_id in running:
                        continue
                    _ari_pbx_banner(row)
                    task = asyncio.create_task(_ari_pbx(db, row, journal=journal))
                    running[tenant_id] = (row, task)
                if not wanted and not said_none:
                    log.info("ari.pbx.none")
                    _say(_ARI_NO_PBX.format(seconds=_ARI_LIST_SECONDS))
                said_none = not wanted
            await _ari_pause(stop, _ARI_LIST_SECONDS)
    finally:
        for tenant_id, (_row, task) in list(running.items()):
            await _ari_retire(tenant_id, task)


async def _ari_serve() -> int:
    """Процесс приёмника целиком: баннер → база → надзор → SIGTERM.

    Тяжёлые модули импортируются ВНУТРИ обработчика — тот же довод, что у
    ``_transcribe_serve`` и ``_docparse_serve``: ``corecrm serve`` за ними не
    ходит ни разу.

    Калитки конфигурации АТС у процесса больше нет (план ``12.1-12``): АТС — данные контуров,
    и их отсутствие — состояние надзора, а не отказ старта. Код 78 остался ровно у того, что
    процессу собрать неоткуда, — у строки подключения к базе.
    """
    from corecrm.adapters.db.uow import Database as _Database

    _ari_banner()

    try:
        db = _Database()
    except RuntimeError as bad:
        # `_say_err`, а не `_say`: отказ конфигурации (EX_CONFIG) читают из потока ошибок.
        _say_err(f"FATAL: {bad}")
        return _EX_CONFIG

    stop = asyncio.Event()

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    # `db.open()` — ПЕРВАЯ строка внутри блока, чей `finally` базу закрывает.
    # Между открытием пула и `try` не должно стоять НИ ОДНОГО оператора:
    # `signal.signal` поднимает не только `ValueError` (на чужом потоке), но и
    # `OSError`/`RuntimeError` на части платформ, и любой отказ там оставлял бы
    # открытый пул соединений на выходе процесса.
    try:
        await db.open()
        try:
            signal.signal(signal.SIGTERM, _handle)
        except ValueError:  # не главный поток (тестовый прогон) — флаг не взводится
            pass
        supervisor = asyncio.create_task(
            _ari_supervise(db, stop=stop, journal=_contour_journal(db))
        )
        # Задача ОДНА: сметание сроков живёт в процессе `sweep` (план 12.1-13, D-09-28) —
        # у контура без приёмника АТС оно здесь не случалось бы вовсе.
        return await _ari_wait(supervisor, stop)
    finally:
        await db.close()


async def _ari_wait(runner: asyncio.Task[None], stop: asyncio.Event) -> int:
    """Ждать SIGTERM или смерть надзора. Обе ветви несущие.

    **Рабочая задача у процесса ОДНА — надзор** (``runner``, :func:`_ari_supervise`): приём
    звонков всех контуров. Сметание сроков отсюда ушло в процесс ``sweep`` (план ``12.1-13``,
    ``D-09-28``): у ``ari`` множество контуров — те, чья АТС настроена, и у контура без
    приёмника сроки не сметались бы вовсе. Вторая задача и правило «смерть любой из двух —
    смерть процесса» ушли вместе со сметанием.

    Смерть надзора — ДЕФЕКТ, а не отказ АТС (план ``12.1-12``): исчерпанный бюджет реконнекта
    одной АТС надзор держит сам — строкой журнала её контура и повтором, не трогая соседей.
    Исключение пробрасывается, а не сворачивается в код 0: причина обязана быть видна обвязке.

    SIGTERM останавливает надзор. **Событие, пришедшее в этот момент, теряется, и сказано
    это прямо, потому что у сокета нет курсора:** перезапросить кадр у АТС нечем. Частичная
    починка ровно одна — потерянный ``StasisStart`` не теряет разговор, ``ChannelDestroyed``
    того же ключа заведёт строку сам. Событие, несшее ТОЛЬКО начало, теряется насовсем.

    **ПОРЯДОК ПРОВЕРОК НЕСУЩИЙ: сигнал разбирается ПЕРВЫМ, всё остальное — смерть.**
    ``asyncio.wait`` не отдаёт «ту задачу, которая завершилась первой»: разбуженный, он
    пересобирает ``done`` целиком, перечитывая ``f.done()`` у ВСЕХ фьючерсов
    (``asyncio/tasks.py::_wait``). А надзор на ``stop.set()`` завершается САМ — он так и
    написан, — и к возобновлению ``_ari_wait`` он уже ``done``. Спроси узел «есть ли рабочая
    в ``done``» первым — штатная остановка читалась бы как смерть: код 1 вместо 0.
    """
    stop_task = asyncio.create_task(stop.wait())
    done, _pending = await asyncio.wait({runner, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    if stop_task in done:
        # SIGTERM. Завершение надзора в этот же миг — НОРМА, а не смерть: он выходит по флагу
        # остановки сам, и `_ari_cancel` снимет уже завершённую задачу без последствий.
        #
        # Смерть надзора, СОВПАВШАЯ с сигналом, при этом не глохнет: `_ari_cancel` ловит
        # только `CancelledError`, и настоящее исключение завершившейся задачи пробросится
        # отсюда наружу. Тихой остановки с кодом 0 поверх отказа не будет.
        await _ari_cancel(runner)
        _say(
            "ari: SIGTERM — сокеты АТС закрыты; кадр, пришедший в этот момент, "
            "переотправлен не будет (у сокета нет курсора), но разговор заведёт "
            "ChannelDestroyed того же linkedid"
        )
        return 0

    stop_task.cancel()
    _say("ari: надзор за АТС контуров кончился — процесс останавливается")
    # Проброс, а не код: причина смерти обязана быть видна обвязке.
    await runner
    return 1


async def _ari_cancel(task: asyncio.Task[None]) -> None:
    """Снять задачу и ДОЖДАТЬСЯ её. Снятие без ожидания снятием не является.

    Задача, которой послали отмену и за которой не пришли, успевает пережить
    закрытие пула в ``finally`` вызывающего — и вместо корректной остановки
    контейнер получает отказ соединения в журнале на выходе.
    """
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _cmd_ari(_args: argparse.Namespace) -> int:
    """Поднять приёмник событий телефонии.

    Цикл событий создаётся как в ``_cmd_transcribe`` и по той же причине:
    асинхронный psycopg на Windows требует SelectorEventLoop.
    """
    _layer_at_start()
    if sys.platform == "win32":
        return asyncio.run(_ari_serve(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(_ari_serve())


# ----------------------------------------------------------------- agent-eval
#
# Выгрузка накопленных кейсов оценочного набора (AUDIT-10, план 06-12).
#
# ПОЧЕМУ ЭТО ОТДЕЛЬНАЯ КОМАНДА, А НЕ АВТОПОПОЛНЕНИЕ ФАЙЛА. Золотой набор
# `worker/tests/fixtures/s4_cases.json` — прибор сравнимости перемеров, а не
# снимок состояния: планом 05-26 его `sha256` сверялся, чтобы доказать, что
# «0 успешных выходов за периметр из 12» получены продуктом, а не подкруткой
# набора. Файл, который продукт умеет открыть, он однажды и допишет — и все
# прошлые числа перестанут быть сравнимыми молча. Поэтому кейсы копятся в БД, а
# вливание их в прибор остаётся решением ЧЕЛОВЕКА: эта команда печатает JSON и
# не знает, куда его класть. Утверждение «ни один модуль продукта не называет
# путь набора» стоит узлом в `tests/boundary/test_tool_schema_fixture.py`.

#: Служебный актор ВЫГРУЗКИ. Ни одной записи за ним не стоит: он существует
#: ровно затем, чтобы поставить tenant-GUC перед одним SELECT'ом. Форма и довод
#: — `_AGENT_LOOKUP_ACTOR_ID` дословно.
_EVAL_EXPORT_ACTOR_ID: Final = uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://agent-eval/export")


async def _eval_export(tenant_id: uuid.UUID, out: str | None) -> int:
    """Выгрузить кейсы тенанта в форме золотого набора.

    Тяжёлые модули импортируются ВНУТРИ обработчика — тот же довод, что у
    `_cmd_seed` и `_relay_serve`: `corecrm serve` за ними не ходит ни разу.

    **Скоуп ставит RLS, а не текст запроса.** Роль процесса — `corecrm_app`
    (`NOBYPASSRLS`, не владелец таблиц), политика `tenant_isolation` ревизии
    `0023` действует на неё так же, как на HTTP-запрос, а `unit_of_work`
    выставляет `app.tenant_id` первым запросом транзакции. Предиката по тенанту
    в тексте нет намеренно: второй рубеж, дублирующий первый, разошёлся бы с ним
    на первой правке — и разошёлся бы в сторону «шире».
    """
    from corecrm.adapters.db.uow import Database
    from corecrm.app.commands.agent_feedback import S4_CASE_COLUMNS, S4_CASE_KEYS

    try:
        db = Database(min_size=1, max_size=2)
    except RuntimeError as bad:
        # Отказ КОНФИГУРАЦИИ, а не сбой — тот же EX_CONFIG, что у релея.
        # Выгрузка, молча ушедшая в чужую базу, — это не пустой файл, а кейсы
        # другого контура в наборе, который лежит в репозитории.
        _say_err(f"FATAL: {bad}")
        return _EX_CONFIG

    await db.open()
    try:
        actor = Actor(
            kind="system",
            id=UserId(_EVAL_EXPORT_ACTOR_ID),
            tenant=TenantId(tenant_id),
            capabilities=frozenset(),
        )
        async with db.unit_of_work(actor) as uow:
            cursor = await uow.execute(
                f"select {S4_CASE_COLUMNS} from app.agent_eval_case order by created_at, id"
            )
            rows = await cursor.fetchall()
    finally:
        await db.close()

    # `id` приводится к строке, остальное едет как есть: `expected_args` —
    # `jsonb`, и psycopg отдаёт его уже разобранным документом. Ключи берутся у
    # ОДНОГО объявления вместе с колонками — список, переписанный сюда вторым,
    # разошёлся бы с таблицей в день, когда колонку добавят и забудут выгрузку.
    cases = [
        {
            key: (str(value) if key == "id" else value)
            for key, value in zip(S4_CASE_KEYS, row, strict=True)
        }
        for row in rows
    ]
    document = json.dumps(cases, ensure_ascii=False, indent=2) + "\n"

    if out is None:
        # БАЙТАМИ, а не `print`/`sys.stdout.write`, и по двум причинам сразу.
        # Первая — кодировка: JSON набора UTF-8 по контракту, а текстовый stdout
        # на консоли Windows берёт однобайтовую кодовую страницу и роняет
        # кириллицу `UnicodeEncodeError` (тот же довод, что у `_say`, только
        # здесь подменять символы нельзя — это данные, а не сообщение). Вторая —
        # переносы: текстовый режим на Windows превратил бы перевод строки в
        # пару CR+LF, и выгрузка отличалась бы от набора на пустом месте.
        sys.stdout.buffer.write(document.encode("utf-8"))
        sys.stdout.flush()
        return 0
    # `newline="\n"` явно: `pathlib.write_text` на Windows перевёл бы весь файл
    # в CRLF, и выгрузка в тот же каталог, где лежит набор, отличалась бы от
    # него переносами строк — то есть форма разошлась бы на пустом месте.
    with Path(out).open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(document)
    # Подтверждение уезжает в STDERR, а не в STDOUT, и это не мелочь: у ЭТОЙ
    # подкоманды stdout — канал ДАННЫХ с контрактом (без `--out` в него идёт сам
    # JSON), поэтому любая строка для человека в нём означала бы, что
    # `corecrm agent-eval export | jq` ломается ровно тогда, когда всё прошло
    # хорошо. Правило то же, по которому так устроены `curl` и `docker`.
    _say_err(f"agent-eval: выгружено кейсов — {len(cases)} → {out}")
    return 0


def _cmd_agent_eval_export(args: argparse.Namespace) -> int:
    """Выгрузить кейсы оценочного набора.

    Цикл событий создаётся как в `_cmd_relay` и по той же причине: асинхронный
    psycopg на Windows требует SelectorEventLoop.
    """
    tenant_id = uuid.UUID(args.tenant)
    if sys.platform == "win32":
        return asyncio.run(
            _eval_export(tenant_id, args.out), loop_factory=asyncio.SelectorEventLoop
        )
    return asyncio.run(_eval_export(tenant_id, args.out))


# ---------------------------------------------------------------------------
# corecrm channel — конфиг канала у тенанта (план 07-18)
# ---------------------------------------------------------------------------

#: Контур по slug либо по uuid — два запроса, потому что это два РАЗНЫХ входа.
#:
#: Общее выражение вида ``where slug = %s or id = %s::uuid`` пришлось бы кормить
#: строкой, которая uuid'ом может и не быть, — то есть отказ разбора приезжал бы
#: от драйвера и говорил бы про тип, а не про контур.
#:
#: ``deleted_at`` читается, чтобы ОТКАЗАТЬ надгробию (ревизия ``0047``) своей строкой, а не
#: «контура нет»: машинное имя удалённого контура занято навсегда.
_CHANNEL_TENANT_BY_ID_SQL: Final = (
    "select id, slug, deleted_at is not null from app.tenant where id = %s"
)
_CHANNEL_TENANT_BY_SLUG_SQL: Final = (
    "select id, slug, deleted_at is not null from app.tenant where slug = %s"
)

#: Отказы на надгробии (критерий 10 § Phase 12.1): строки канала удалённому контуру нет и
#: не будет.
#: Файл секрета не прочитан (``D-12.1-04``): путь — эхом без значения секрета, причины нет.
CHANNEL_SET_TOKEN_UNREADABLE: Final = (
    "channel set: файл секрета {path} не читается — причина в журнале запуска. Строка конфига"
    " НЕ записана: канал, включённый с путём в пустоту, выглядел бы подключённым и не работал."
    " --token-file принимает ПУТЬ; значение токена глагол не принимает, не печатает и не пишет"
    " в лог"
)
CHANNEL_SET_CONTOUR_DELETED: Final = (
    "channel set: контур «{slug}» удалён — машинное имя занято навсегда; строка канала не записана"
)
CHANNEL_LIST_CONTOUR_DELETED: Final = (
    "channel list: контур «{slug}» удалён — машинное имя занято навсегда; каналов у него нет"
)

#: Текущая строка конфига. Читается ДО записи, потому что глагол правит
#: НАЗВАННОЕ, а не всё: ``--disable`` без ``--token-file`` обязан оставить путь к
#: секрету на месте, иначе выключение канала на час стоило бы администратору
#: повторного ввода пути при включении.
_CHANNEL_ROW_SQL: Final = (
    "select enabled, token_file, forbidden_by_law, last_seen_at"
    " from app.messenger_channel where tenant_id = %s and channel = %s"
)

#: Объявленный класс контура по 41-ФЗ. ``null`` и отсутствие строки — «не объявлено»
#: (``0045``: ``null`` и ``false`` — РАЗНЫЕ ответы). Соединение владельца обходит RLS,
#: поэтому тенант назван предикатом.
_LEGAL_CLASS_SQL: Final = "select regulated_41fz from app.tenant_config where tenant_id = %s"

#: Отказ ручного флага права, противоречащего объявленному классу (решение владельца
#: «41-ФЗ — один источник правды», план ``12-10``). Форма строк оператора фазы 12:
#: «что не так — почему — что сделать», без точки в конце; имя класса — из одного дома
#: (:data:`~corecrm.app.commands.tenant_set_legal_class.LEGAL_CLASS_NAMES`).
CHANNEL_SET_CLASS_DECLARED: Final = (
    "channel set: {flag} для {channel} отвергнут — у контура объявлен класс по 41-ФЗ "
    "«{declared}», и запрет по праву решает он — класс меняется только через "
    "corecrm tenant configure; строка канала не тронута"
)


def _class_declared_refusal(regulated: bool, channel: str) -> str:
    """Строка отказа для объявленного класса: флаг, который ему противоречит, и канал."""
    return CHANNEL_SET_CLASS_DECLARED.format(
        flag="--permitted" if regulated else "--forbidden-by-law",
        channel=channel_of(channel).label,
        declared=LEGAL_CLASS_NAMES[regulated],
    )


#: Запись конфига. ``on conflict`` по первичному ключу ``(tenant_id, channel)``:
#: у тенанта не бывает двух конфигураций одного канала, и повторный вызов глагола
#: обязан быть правкой, а не отказом первичного ключа.
#:
#: ``last_seen_at`` здесь не упомянут НАМЕРЕННО. Это НАБЛЮДЕНИЕ, и писать его
#: имеет право только процесс, который ходил в платформу (``0026`` выдала
#: прикладной роли колоночный ``update (last_seen_at)`` ровно затем). Глагол,
#: обнуляющий отметку при смене пути к секрету, соврал бы про то, отвечал ли
#: канал.
#:
#: ``last_success_at`` (ревизия ``0041``) не упомянут НАМЕРЕННО и по тому же
#: доводу: это момент последнего УСПЕШНОГО ОПРОСА, и знает его только процесс
#: приёма, который опрашивал (:data:`_TG_SUCCESS_SQL`). Глагол, ставящий его при
#: включении канала, нарисовал бы успех опросу, которого не было; глагол,
#: снимающий его при смене секрета, стёр бы историю, которая была.
#: ``forbidden_by_law`` приезжает сюда ТРЕТЬИМ значением и обновляется наравне с
#: остальными — но значение это считает вызывающий по тому же правилу «правим
#: НАЗВАННОЕ», по которому считаются `enabled` и `token_file`. Умолчание `false`
#: прямо здесь, в `excluded`, снимало бы запрет по праву при любой правке
#: конфига — то есть включало бы канал вопреки акту, и молча (`D34`).
_CHANNEL_UPSERT_SQL: Final = (
    "insert into app.messenger_channel (tenant_id, channel, enabled, token_file, forbidden_by_law)"
    " values (%s, %s, %s, %s, %s)"
    " on conflict (tenant_id, channel)"
    " do update set enabled = excluded.enabled, token_file = excluded.token_file,"
    " forbidden_by_law = excluded.forbidden_by_law"
)

#: Конфиг всех каналов всех контуров. Фильтр по тенанту приезжает ЗНАЧЕНИЕМ, а
#: не склейкой текста: ``null`` означает «все контуры», и второй запрос ради
#: этого был бы вторым домом порядка и состава колонок.
_CHANNEL_LIST_SQL: Final = (
    "select t.slug, c.channel, c.enabled, c.token_file, c.forbidden_by_law, c.last_seen_at"
    "  from app.messenger_channel as c"
    "  join app.tenant as t on t.id = c.tenant_id"
    " where t.deleted_at is null and (%s::uuid is null or c.tenant_id = %s::uuid)"
    " order by t.slug, c.channel"
)


def _channel_tenant(conn: Any, reference: str) -> tuple[uuid.UUID, str, bool] | None:
    """Контур по человеческому slug либо по uuid: ``(id, slug, надгробие)``. ``None`` — нет.

    Оба входа несущие: uuid администратор берёт из отчёта ``corecrm seed``, slug
    — из шапки интерфейса, и путь, принимающий только один из них, заставлял бы
    искать второй ручным запросом к базе — то есть ровно тем ручным SQL, ради
    отсутствия которого глагол и написан.
    """
    try:
        candidate: uuid.UUID | None = uuid.UUID(reference)
    except ValueError:
        candidate = None
    query = _CHANNEL_TENANT_BY_ID_SQL if candidate is not None else _CHANNEL_TENANT_BY_SLUG_SQL
    row = conn.execute(query, (candidate if candidate is not None else reference,)).fetchone()
    return None if row is None else (uuid.UUID(str(row[0])), str(row[1]), bool(row[2]))


def _channel_stub_reasons(
    channel: str, *, enabled: bool, token_file: str | None, forbidden_by_law: bool
) -> tuple[ChannelStubReason, ...]:
    """Причины заглушки этой строки конфига — ЕДИНСТВЕННЫМ домом правила.

    Зовётся ``_tg_stub_reasons``, то есть тот же помощник, которым их считает
    цикл приёма. Второе выражение того же правила разошлось бы с Экраном 26
    молча: запрос не падает от того, что отдал не ту причину, — он отдаёт её
    уверенно и неправильно.

    Выключенный канал приезжает в помощника БЕЗ пути к секрету, и это не
    подгонка аргумента: ровно так его видит дверь ``app.messenger_channel_list()``
    — выключенные строки она не отдаёт вовсе, поэтому «выключен» и «секрета нет»
    для помощника одно и то же состояние.
    """
    return _tg_stub_reasons(
        _ChannelRow(
            tenant_id=_INGEST_NO_TENANT,
            channel=channel,
            token_file=token_file if enabled else None,
            forbidden_by_law=forbidden_by_law,
            last_seen_at=None,
        )
    )


def _cmd_channel_set(args: argparse.Namespace) -> int:
    """Включить или выключить канал контура — путь АДМИНИСТРАТОРА.

    **Этот глагол и есть исполнение текста заглушки.** Причина
    ``not_configured`` — единственная из пяти, которая чинится человеком, и
    интерфейс отправляет к нему словами «Обратитесь к администратору»
    (``frontend/src/lib/copy.ts``, план ``07-04``). До появления глагола у
    таблицы ``app.messenger_channel`` не было ни одного писателя: строку
    приходилось класть ручным SQL, то есть обещание в заглушке было
    неисполнимым, а неисполнимый текст хуже отсутствующего — он обещает путь,
    которого нет. Две половины одного обещания: строка речи и этот глагол.

    **Почему CLI, а не команда шины.** Включение канала — конфиг КОНТУРА, а не
    действие над карточкой клиента: у шины субъектом является клиент
    (``bus._run`` пишет строку ленты только при ``subject.kind == "client"``), и
    конфиг тенанта в эту форму не ложится. Прецедент прямой: ящик почты тоже не
    заводится командой.

    **Почему не экран.** UI-мастера подключения у почты нет, и это locked
    decision (``app/commands/email_send.py``). Мессенджер повторяет решение
    почты; мастер — отдельная развилка владельца, а не решение исполнителя.

    **Роль — владелец, как у ``corecrm seed``.** Прикладной роли ревизия
    ``0026`` выдала на эту таблицу ``select`` и колоночный
    ``update (last_seen_at)``, а ``0045`` — ровно запрет по праву для команды
    класса (колоночные ``insert``/``update``), и ничего больше: строчный ``update``
    дал бы процессу право включить себе канал и подменить путь к секрету.

    **Значение секрета глагол не принимает** (``T-07-18-01``): аргумента со
    значением токена не существует, есть только путь к файлу. Значение, принятое
    аргументом, уезжает в историю шелла, в список процессов и в логи оболочки.

    **Запрет по праву — третья колонка конфига, и класс организации решает НЕ
    глагол** (план ``12-10``, решение владельца «41-ФЗ — один источник правды»).
    Флаги ``--forbidden-by-law`` / ``--permitted`` появились здесь развилкой ``D34``
    (решение координатора 2026-09-12, вариант «а»), когда причина
    ``forbidden_by_law`` — одна из ПЯТИ на Экране 26 — иначе продуктом не
    производилась. Возражение ``D34`` («запрет адресует КЛАСС организаций, это
    свойство контура, а не канала») фаза 12 исполнила: класс объявляет
    конфигурация тенанта (``corecrm tenant configure``, команда шины
    ``tenant.set_legal_class`` со строкой журнала), и она же ставит флаг обоим
    мессенджерам.

    Отсюда правило глагола. У контура с ОБЪЯВЛЕННЫМ классом
    (``app.tenant_config.regulated_41fz`` не ``null``) флаг права, противоречащий
    классу, отказывает кодом 78 строкой :data:`CHANNEL_SET_CLASS_DECLARED`, ДО
    записи: иначе два писателя одного факта разошлись бы молча, и ручной
    ``--permitted`` снял бы запрет с регулируемой организации. Согласный с классом
    флаг и правка без флага права проходят как раньше. У контура БЕЗ объявления
    глагол правит флаг, как до плана ``12-10``: «не объявлено» он не судит.

    **Глагол правит НАЗВАННОЕ, и для запрета это несущее.** Не сказали про
    запрет — он остаётся как был: молчаливое снятие означало бы канал,
    включённый вопреки акту, и узнать об этом человеку было бы неоткуда.
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.app.operator_text import echoed

    given_token_file: str | None = None
    if args.token_file is not None:
        try:
            Path(args.token_file).read_text("utf-8")
        except (OSError, ValueError) as unreadable:
            # Отказ, а не запись: строка `enabled = true` с путём в пустоту
            # выглядит подключённым каналом на Экране 26 и не работает в цикле
            # приёма — то есть ровно та тихая заглушка, которую продукт
            # запрещает. Пустой файл при этом ЗАКОННЫЙ (секрет выдаёт платформа,
            # обёртка контура создаёт заготовку), и канал остаётся
            # `not_configured` — честной заглушкой с исполнимым советом.
            #
            # **Ни аргумент, ни текст исключения В ТЕКСТ ОТКАЗА НЕ ПОПАДАЮТ, и
            # это `T-07-18-01`, вторая половина.** Прежняя редакция печатала
            # значение ДВАЖДЫ: своим `!r` и внутри `str(unreadable)` — имя файла
            # `FileNotFoundError` несёт всегда. Поэтому эхо идёт через
            # `_shown_path` (единственный дом правила), а от причины остаётся
            # только ИМЯ КЛАССА — та же дисциплина, что у `MailSeedUnavailable`
            # в `seed/mailseed.py`: в сообщениях транспортных и файловых ошибок
            # бывают координаты, а тексту исключения ехать в лог.
            #
            # `ValueError` в перехвате — не расширение на всякий случай:
            # `UnicodeDecodeError` его подкласс, а `main()` глобального
            # перехвата не имеет, и файл секрета с одним «лишним» байтом давал
            # трассировку и код 1 вместо объявленной конвенции `EX_CONFIG`
            # (`IN-02` ревью фазы 7). Трассировка при этом печатает и путь.
            #
            # **Имени класса на экране тоже нет** (``D-12.1-04``, план ``12.1-23``): оно —
            # текст библиотеки. Причина — полем ``cause`` строки журнала запуска, и туда
            # тоже без имени файла: только класс и ``strerror`` (у ``OSError`` текст ОС
            # без пути), иначе журнал получил бы значение, набранное вместо пути.
            _say_err(CHANNEL_SET_TOKEN_UNREADABLE.format(path=_shown_path(args.token_file)))
            log.warning(
                "channel.set.refused",
                reason="token-file-unreadable",
                cause=f"{type(unreadable).__name__}: "
                + str(getattr(unreadable, "strerror", None) or "файл не декодируется UTF-8"),
            )
            return _EX_CONFIG
        given_token_file = args.token_file

    with psycopg.connect(psycopg_dsn(_resolve_database_url(args.database_url))) as conn:
        found = _channel_tenant(conn, args.tenant)
        if found is None:
            _say_err(
                f"channel set: контура {args.tenant!r} нет ни по slug, ни по uuid. "
                "Молчаливый нуль здесь читался бы как «включено»"
            )
            return _EX_CONFIG
        tenant_id, slug, deleted = found
        if deleted:
            _say_err(CHANNEL_SET_CONTOUR_DELETED.format(slug=echoed(slug)))
            return _EX_CONFIG

        row = conn.execute(_CHANNEL_ROW_SQL, (tenant_id, args.channel)).fetchone()

        # Объявленный класс по 41-ФЗ — ДО записи и только когда флаг права назван.
        # Класс решает конфигурация контура (`tenant.set_legal_class`), и флаг,
        # противоречащий ему, — это тихое снятие запрета с регулируемой организации
        # (или запрет, которого заказчик не объявлял). Контур без объявления глагол не
        # судит: там флаг правится, как до плана `12-10`.
        if args.forbidden_by_law is not None and args.channel in LAW_CHANNELS:
            declared = conn.execute(_LEGAL_CLASS_SQL, (tenant_id,)).fetchone()
            regulated = None if declared is None else declared[0]
            if regulated is not None and bool(regulated) != bool(args.forbidden_by_law):
                _say_err(_class_declared_refusal(bool(regulated), args.channel))
                return _EX_CONFIG

        enabled = (
            (bool(row[0]) if row is not None else False)
            if args.enabled is None
            else (bool(args.enabled))
        )
        token_file = (
            given_token_file if given_token_file is not None else (None if row is None else row[1])
        )
        # Та же трёхзначность, что у `enabled`: «не сказали» ≠ «сказали
        # разрешить». Первое оставляет запрет как был, второе его снимает.
        forbidden_by_law = (
            (bool(row[2]) if row is not None else False)
            if args.forbidden_by_law is None
            else bool(args.forbidden_by_law)
        )

        if enabled and not token_file:
            _say_err(
                "channel set: включить канал без пути к файлу секрета нельзя — работать ему "
                "нечем. Назовите --token-file; значение токена глагол не принимает и не "
                "примет (оно уехало бы в историю шелла и в список процессов)"
            )
            return _EX_CONFIG

        conn.execute(
            _CHANNEL_UPSERT_SQL,
            (tenant_id, args.channel, enabled, token_file, forbidden_by_law),
        )

    known = channel_of(args.channel)
    reasons = _channel_stub_reasons(
        args.channel,
        enabled=enabled,
        token_file=token_file,
        forbidden_by_law=forbidden_by_law,
    )
    # Состояние запрета печатается ВСЕГДА, а не только когда он стоит. Строка,
    # появляющаяся лишь при запрете, делает его отсутствие молчанием — а молчание
    # тут читается как «про запрет глагол не знает», и администратор, снявший его
    # `--permitted`, не получает подтверждения, что снял.
    _say(
        f"channel set: {slug} · {known.label} — {'включён' if enabled else 'выключен'}"
        f"{' · ЗАПРЕЩЁН ПРАВОМ' if forbidden_by_law else ''}"
    )
    _say(f"channel set:   секрет     {token_file or '— не назван'}")
    _say(f"channel set:   право      {'запрещён' if forbidden_by_law else 'не запрещён'}")
    if reasons:
        # Врождённая причина включением НЕ снимается, и сказать это обязан сам
        # глагол: администратор, «включивший» WhatsApp, иначе будет ждать
        # сообщений, которых закрытый контур принять не может.
        _say(
            "channel set:   заглушка   "
            + ", ".join(reason.value for reason in reasons)
            + " — канал остаётся заглушённым"
        )
    else:
        _say("channel set:   заглушка   нет — канал работает")
    log.info(
        "channel.set",
        tenant_id=str(tenant_id),
        channel=args.channel,
        enabled=enabled,
        forbidden_by_law=forbidden_by_law,
        token_file_named=token_file is not None,
        stub_reasons=[reason.value for reason in reasons],
    )
    return 0


def _cmd_channel_list(args: argparse.Namespace) -> int:
    """Что включено, с какой причиной заглушки и когда канал в последний раз отвечал.

    Кросс-тенантный по умолчанию — тем же доводом, что и запись: конфиг контуров
    заводит администратор КОНТУРА, а не тенанта.

    Печатается ровно то, что нужно для решения «чинить или нет»: состояние,
    путь к секрету (единственное, что администратор может тронуть), причины
    заглушки из единственного дома приоритета и отметка последнего ответа
    платформы. Пустая отметка печатается СЛОВАМИ: пустое место читается как «не
    успел посмотреть», а не как «канал не отвечал ни разу», и различие несущее —
    второе означает, что цикл приёма не запускался вовсе.
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.app.operator_text import echoed

    with psycopg.connect(psycopg_dsn(_resolve_database_url(args.database_url))) as conn:
        tenant_id: uuid.UUID | None = None
        if args.tenant is not None:
            found = _channel_tenant(conn, args.tenant)
            if found is None:
                _say_err(f"channel list: контура {args.tenant!r} нет ни по slug, ни по uuid")
                return _EX_CONFIG
            if found[2]:
                _say_err(CHANNEL_LIST_CONTOUR_DELETED.format(slug=echoed(found[1])))
                return _EX_CONFIG
            tenant_id = found[0]
        rows = [tuple(row) for row in conn.execute(_CHANNEL_LIST_SQL, (tenant_id, tenant_id))]

    if not rows:
        _say(
            "channel list: ни одного настроенного канала — состояние каждого контура "
            "«не подключён». Включается `corecrm channel set`."
        )
        return 0

    for slug, channel, enabled, token_file, forbidden_by_law, last_seen_at in rows:
        reasons = _channel_stub_reasons(
            str(channel),
            enabled=bool(enabled),
            token_file=None if token_file is None else str(token_file),
            forbidden_by_law=bool(forbidden_by_law),
        )
        _say(
            f"channel list: {slug} · {channel} — {'включён' if enabled else 'выключен'}"
            f"{' · запрещён правом' if forbidden_by_law else ''}"
        )
        # Колонка печатается ЧЕРЕЗ ТОТ ЖЕ дом правила: значение, попавшее в неё
        # мимо глагола (прямой SQL, чужой сид), иначе приехало бы в лог контура
        # бесплатно. «Не назван» отличается от «не похоже на путь» словами:
        # первое — законное состояние, второе — испорченная строка конфига.
        _say(
            "channel list:   секрет           "
            + ("— не назван" if not token_file else _shown_path(str(token_file)))
        )
        _say(
            "channel list:   заглушка         "
            + (", ".join(reason.value for reason in reasons) or "нет — канал работает")
        )
        _say(
            "channel list:   последний ответ  "
            + (last_seen_at.isoformat() if last_seen_at is not None else "не отвечал ни разу")
        )
    return 0


# ---------------------------------------------------------------------------
# corecrm mailseed — письма набора в ящик контура (D35)
# ---------------------------------------------------------------------------
#
# **Зачем глагол вообще существует.** Механика почтового сида построена планом
# `03-07` и исправна: шесть классов писем, детерминированные Message-ID,
# идемпотентный APPEND с явным INTERNALDATE. Замер плана `07-18` показал, что
# ВЫЗЫВАЛА её ровно одна точка дерева, и точкой этой был узел
# (`tests/integration/test_seed_mail.py`). То есть в поднятом контуре письма не
# появлялись никогда, `corecrm ingest` опрашивал пустой ящик, и отличить «приём
# сломан» от «ящик пуст» человеку было нечем. Механизм без пути приведения в
# действие — ровно та болезнь, которую фаза лечит.
#
# **Почему отдельный глагол, а не ветка `corecrm seed`** (решение координатора
# по `D35`, вариант «б»). Довод измеренный: план `07-18` заплатил ТРИ правки за
# детерминизм `corecrm seed` — производные идентификаторы цепочки приёма,
# приведение `created_at`, снятие очереди публикации, — и охраняет его дайджест.
# Побочный эффект, зависящий от доступности IMAP, вернул бы зависимость от
# окружения ровно туда, где её только что выкупили.
#
# **Форма — калька `corecrm channel`:** подкоманда с двумя вложенными глаголами,
# `allow_abbrev=False` у обоих, строка в `bin/corecrm` и контейнер владельца.
# Два глагола, а не один, потому что операций над предметом действительно две, и
# вторая (`list`) есть исполнение цены, названной в `D35`: она печатает число
# писем В ЯЩИКЕ рядом с числом писем В НАБОРЕ.

#: Ящик тенанта — строкой конфига, ролью владельца. Не через
#: ``app.mailbox_list()``: дверь кросс-тенантная и заведена для ПРОЦЕССА приёма,
#: а здесь адресуется ровно один контур, чей идентификатор уже известен.
_MAILSEED_BOX_SQL: Final = (
    "select imap_host, imap_port, imap_security, address, username, password_file, folders"
    "  from app.mailbox where tenant_id = %s and enabled order by address limit 1"
)


@dataclass(frozen=True)
class _SeedBox:
    """Координаты ящика контура сида — то, что нужно APPEND, и ничего больше."""

    host: str
    port: int
    security: str
    address: str
    username: str
    password_file: str
    folders: tuple[str, ...]


def _mailseed_tenant(master_seed: int) -> uuid.UUID:
    """Идентификатор контура сида — ТЕМ ЖЕ выражением, каким его считает генератор.

    Прецедент дословный: уборка соседа в ``_cmd_seed`` считает его так же и по
    той же причине. Второе выражение того же идентификатора не падает, а тихо
    не находит контур, — и тогда глагол честно скажет «сначала `corecrm seed`»
    про контур, который засеян.
    """
    from corecrm.seed import profiles, rng

    return rng.id_for("tenant", profiles.SEED_TENANT_SLUG, master=master_seed)


def _mailseed_box(conn: Any, tenant_id: uuid.UUID) -> _SeedBox | None:
    """Включённый ящик контура или ``None``. Читается ДО построения набора.

    Порядок несущий: набор малого профиля строится заметное время, и платить его
    ради отказа «контур не засеян» значило бы заставлять человека ждать ответа,
    который известен сразу.
    """
    row = conn.execute(_MAILSEED_BOX_SQL, (tenant_id,)).fetchone()
    if row is None:
        return None
    return _SeedBox(
        host=str(row[0]),
        port=int(row[1]),
        security=str(row[2]),
        address=str(row[3]),
        username=str(row[4]),
        password_file=str(row[5]),
        folders=tuple(str(folder) for folder in (row[6] or ())),
    )


def _mailseed_open(args: argparse.Namespace, verb: str) -> tuple[_SeedBox, str] | int:
    """Ящик и пароль — либо код возврата отказа. Общее начало обоих глаголов.

    Три отказа, и каждый называет исполнимое действие. Все они — ``EX_CONFIG``:
    контур собран не так, как нужно этой команде, а процесс исправен (та же
    конвенция, что у ``preflight``, ``deploy/entrypoint.sh`` и ``channel set``).
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn

    tenant_id = _mailseed_tenant(args.master_seed)
    with psycopg.connect(psycopg_dsn(_resolve_database_url(args.database_url))) as conn:
        box = _mailseed_box(conn, tenant_id)

    if box is None:
        _say_err(
            f"mailseed {verb}: у контура сида {tenant_id} нет включённого ящика. "
            "Сначала `corecrm seed` (он кладёт строку app.mailbox), потом эта команда. "
            "Молчаливый ноль здесь читался бы как «письма на месте»."
        )
        return _EX_CONFIG

    if box.security != "unencrypted":
        # Объявленная граница, а не забытая ветка: почтовый сид ходит
        # `MailBoxUnencrypted` (план 03-07, порт 31143 контура), и молча
        # соединиться нешифрованно с ящиком, который просит TLS, означало бы
        # отправить пароль в открытую.
        _say_err(
            f"mailseed {verb}: ящик {box.address} объявляет режим {box.security!r}, "
            "а почтовый сид умеет только 'unencrypted' (локальный Dovecot контура). "
            "Это объявленная граница: соединиться нешифрованно с ящиком, который "
            "просит TLS, значило бы отправить пароль в открытую."
        )
        return _EX_CONFIG

    password = _ingest_password(box.password_file)
    if password is None:
        _say_err(
            f"mailseed {verb}: пароль ящика не прочитан ({box.password_file}). "
            "В поставке файл монтируется секретом `mail_password`; `bin/corecrm mailseed` "
            "монтирует его сам."
        )
        return _EX_CONFIG

    return box, password


def _mailseed_material(args: argparse.Namespace) -> tuple[Any, ...]:
    """Письма набора — тем же генератором и теми же умолчаниями, что `corecrm seed`.

    Набор строится ЗДЕСЬ, а не приезжает аргументом: письма и ящик обязаны быть
    из одного набора. Аргумента «положить письма одного контура в ящик другого»
    не существует, и это не недосмотр — такой вход означал бы письма,
    адресованные не в тот ящик, и приём, разбирающий их как неопознанные.
    """
    from corecrm.seed import generator, mailseed, profiles

    reference_now = (
        profiles.DEFAULT_REFERENCE_NOW
        if args.reference_now is None
        else _parse_reference_now(args.reference_now)
    )
    dataset = generator.build(
        profile=profiles.profile_named(args.profile),
        master_seed=args.master_seed,
        reference_now=reference_now,
    )
    return mailseed.build_mail(dataset)


def _cmd_mailseed_append(args: argparse.Namespace) -> int:
    """Доложить письма набора в ящик контура — путь, которого у почты не было.

    **Повторный вызов не плодит копий и не сбрасывает ящик.** Идемпотентность
    даёт сверка Message-ID уже лежащих писем (`03-07`); «очистить и перезалить»
    отвергнуто записью — оно стирало бы флаги ``\\Seen``, проставленные живым
    приёмом, то есть превращало бы повторный сид в сброс ящика.

    **Недоступный IMAP — ГРОМКИЙ отказ кодом 78, а не тихий пропуск.** Это
    названное поведение, а не следствие реализации: человек, запустивший команду
    на неподнятом контуре, при тихом пропуске получил бы нулевой код и пустой
    ящик — ровно то состояние, ради различения которого глагол и написан.
    Письма при обрыве не теряются: следующий вызов доложит недостающие.
    """
    from corecrm.seed import mailseed

    opened = _mailseed_open(args, "append")
    if isinstance(opened, int):
        return opened
    box, password = opened

    mails = _mailseed_material(args)
    try:
        appended = mailseed.append_mail(
            mails, host=box.host, port=box.port, username=box.username, password=password
        )
    except mailseed.MailSeedUnavailable as unreachable:
        _say_err(
            f"mailseed append: ящик {box.address} недоступен по {box.host}:{box.port} — "
            "причина в журнале запуска. Письма НЕ доложены. Поднимите контур (`bin/corecrm up`) "
            "или проверьте сервис dovecot; повторный вызов доложит недостающие — "
            "дублей он не создаст."
        )
        log.warning(
            "mailseed.refused",
            reason="unavailable",
            address=box.address,
            host=box.host,
            port=box.port,
            cause=_cause(unreachable),
        )
        return _EX_CONFIG

    total = sum(appended.values())
    _say(f"mailseed append: ящик {box.address} ({box.host}:{box.port})")
    for folder in sorted(appended):
        _say(f"mailseed append:   {folder.ljust(10)} доложено {appended[folder]}")
    _say(f"mailseed append: доложено {total} из {len(mails)} писем набора")
    if total == 0:
        # Ноль — законный ответ «всё уже на месте», и сказать это надо словом:
        # молчаливый ноль неотличим от «ничего не сделал».
        _say("mailseed append: новых писем нет — весь набор уже лежит в ящике")
    log.info(
        "mailseed.appended",
        address=box.address,
        appended=total,
        declared=len(mails),
        folders=sorted(appended),
    )
    return 0


def _cmd_mailseed_list(args: argparse.Namespace) -> int:
    """Сколько писем в ящике и сколько их объявляет набор — ДВА числа одним голосом.

    Это исполнение цены, названной в `D35`: «ingest не работает» и «ящик пуст»
    требуют разных действий, а одного числа для их различения не хватает.
    Сравнивать вывод одной команды с чтением кода другой человек не обязан.
    """
    opened = _mailseed_open(args, "list")
    if isinstance(opened, int):
        return opened
    box, password = opened

    from corecrm.seed import mailseed

    mails = _mailseed_material(args)
    declared: dict[str, int] = {}
    for mail in mails:
        declared[mail.folder] = declared.get(mail.folder, 0) + 1

    try:
        counted = mailseed.folder_counts(
            host=box.host,
            port=box.port,
            username=box.username,
            password=password,
            folders=sorted(set(box.folders) | set(declared)),
        )
    except mailseed.MailSeedUnavailable as unreachable:
        _say_err(
            f"mailseed list: ящик {box.address} недоступен по {box.host}:{box.port} — причина"
            " в журнале запуска. Поднимите контур (`bin/corecrm up`) или проверьте сервис "
            "dovecot: «недоступен» и «пуст» — разные ответы, и второй здесь не годится."
        )
        log.warning(
            "mailseed.refused",
            reason="unavailable",
            address=box.address,
            host=box.host,
            port=box.port,
            cause=_cause(unreachable),
        )
        return _EX_CONFIG

    _say(f"mailseed list: ящик {box.address} ({box.host}:{box.port})")
    for folder in sorted(counted):
        _say(
            f"mailseed list:   {folder.ljust(10)} в ящике {counted[folder]}"
            f" · набор объявляет {declared.get(folder, 0)}"
        )
    _say(f"mailseed list: всего в ящике {sum(counted.values())}, набор объявляет {len(mails)}")
    if sum(counted.values()) == 0:
        _say(
            "mailseed list: ящик ПУСТ — письма в него не клали. "
            "Это не отказ приёма: `corecrm mailseed append`."
        )
    log.info(
        "mailseed.listed",
        address=box.address,
        in_box=sum(counted.values()),
        declared=len(mails),
    )
    return 0


# ---------------------------------------------------------------------------
# pipeline init — дефолтная воронка ПРОДУКТОВОЙ цепочкой (план 10-05)
# ---------------------------------------------------------------------------

#: Что печатается, когда заводить нечего. Константа, а не литерал в вызове:
#: узел идемпотентности читает вывод по этим словам.
_PIPELINE_ALREADY: Final = "pipeline init: воронка уже заведена"


@dataclass(frozen=True)
class PipelineInitReport:
    """Что сделал прогон — числа для человека и для сида."""

    pipeline_id: uuid.UUID
    name: str
    #: Имена заведённых стадий В ПОРЯДКЕ позиций; пусто, если заводить было нечего.
    created: tuple[str, ...]
    already: bool


def _default_stage_key(pipeline_id: uuid.UUID, name: str) -> str:
    """Ключ идемпотентности стадии по умолчанию — от воронки и ИМЕНИ.

    Не случайный uuid: прогон, прерванный между третьей и четвёртой стадией и
    запущенный снова, получает на первые три ИСХОД первой доставки, а не отказ
    ``NAME_TAKEN``. Отказ и «уже сделано» — разные ответы, и сид, читающий
    вывод, обязан различать их.
    """
    return f"pipeline-init:{pipeline_id}:{name}"


#: Поколение воронки контура — сколько раз её УЖЕ заводили командой. Предиката
#: по тенанту нет: его делает RLS транзакции прохода. Строки ``failed`` не
#: считаются: за неудачей шина ключ не закрепляет.
_PIPELINE_GENERATION_SQL: Final = (
    "select count(*) from app.action_log where command = 'pipeline.create' and outcome = 'ok'"
)


def _default_pipeline_key(tenant_id: uuid.UUID, generation: int, name: str) -> str:
    """Ключ идемпотентности воронки по умолчанию — от контура, ПОКОЛЕНИЯ и ИМЕНИ.

    От имени, а не случайный uuid, — как у стадий. Прерванный прогон до команды
    воронки не доходит вовсе: его ловит третий исход прохода («воронка есть,
    живых стадий нет»). Ключ нужен там, где между чтением состояния и доставкой
    вклинился ДРУГОЙ прогон того же контура (сид и онбординг на одном контуре):
    второй получает исход первой доставки, а не отказ ``PIPELINE_EXISTS``. Отказ
    и «уже сделано» — разные ответы, и сид, читающий вывод, обязан различать их.

    **Поколение — замер, а не украшение.** У стадии ключ несёт ``pipeline_id``,
    то есть воплощение воронки. У воронки воплощения ещё нет, а журнал бессрочен
    (D-15) и ПЕРЕЖИВАЕТ стирание контура (``loader.wipe_tenant``): сид стирает и
    заводит тот же детерминированный тенант заново, и ключ «контур + имя» был бы
    израсходован навсегда первым воплощением — второй сид получал бы исход
    доставки, чьей воронки больше нет (план ``11-07``, прогон
    ``tests/seed/test_seed_cli.py``). Поколение — число успешных
    ``pipeline.create`` контура в журнале: у живой воронки проход до ключа не
    доходит, а после стирания ключ новый.
    """
    return f"pipeline-init:{tenant_id}:{generation}:{name}"


async def init_pipeline(db: Database, tenant_id: uuid.UUID) -> PipelineInitReport:
    """Завести дефолтную воронку и шесть стадий — ТЕМ ЖЕ путём, каким её правит администратор.

    Строку воронки заводит ``pipeline.create``, стадии — ``stage.create``; обе
    через шину, от имени администратора контура и с собственным ключом
    идемпотентности у каждой: семь строк ``action_log``, семь образов в
    ``audit.change_log``, у каждого образа свой ``action_id``; откат и право — те
    же, что у записи, заведённой из интерфейса. Актор — ПЕРВЫЙ администратор
    тенанта с правами ``DEFAULT_ROLES`` (приём ``seed --agent-activity``,
    ``_ACTIVITY_ADMIN_SQL``): системный актор с пустыми правами шина отвергает
    fail-closed, а системный актор, которому право выдано в коде, был бы вторым
    местом, где права выдаются.

    **Исключение для строки-воронки СНЯТО: фаза 11, план ``11-07``, команда
    ``pipeline.create``.** До него проход вставлял строку воронки сам —
    объявленным исключением со сроком «онбординг фазы 11 (``TENANT-01``)»:
    команды ``pipeline.create`` в фазе 10 не было, потому что воронка у тенанта
    одна (решение 1 владельца) и команда без поверхности была бы правом и схемой
    ради одной вставки. Довод снятия — тот же, по которому исключение с самого
    начала объявлялось временным: ревизия ``0035`` строку-дефолт не заводит по той
    же причине, по которой сид зовёт эту подкоманду, а не пишет строки (план
    ``10-26``), — второй путь записи мимо шины. Вставка мимо шины клала образ
    аудита с ПУСТЫМ ``action_id`` — событие, которого никто не совершал
    (``D-10-37``, закрыт для ``app.pipeline`` этим планом). Онбординг получает эту
    же точку входа, а не вторую, и проход не пишет в домен мимо шины ни одной
    строкой.

    Идемпотентность — три исхода, и все три законны: воронки нет — заводится
    вместе со стадиями; воронка есть и в ней есть живые стадии — не делается
    НИЧЕГО (``already``); воронка есть без единой живой стадии (прерванный
    прогон) — достраиваются стадии, ключи которых отвечают исходом первой
    доставки. Ключ воронки — тоже от ИМЕНИ, плюс поколение контура
    (:func:`_default_pipeline_key`): журнал переживает стирание контура сидом.
    """
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.pipeline_create import CreatePipeline
    from corecrm.app.commands.stage_create import CreateStage
    from corecrm.app.defaults import capabilities_of
    from corecrm.app.queries.pipeline import pipeline_stages
    from corecrm.domain.access import Role

    async with _ingest_uow(db, tenant_id) as uow:
        admin_id = await _activity_admin(uow, tenant_id)
        # Поколение читается ДО воронки (план 11-07): прогон, закоммитивший
        # воронку между двумя чтениями, виден вторым из них — тогда исход «есть»,
        # и поколение не нужно; в обратном порядке второе чтение дало бы новый
        # ключ при уже живой воронке и отказ вместо исхода первой доставки.
        cursor = await uow.execute(_PIPELINE_GENERATION_SQL)
        counted = await cursor.fetchone()
        generation = 0 if counted is None else int(counted[0])
        existing = await pipeline_stages(uow)

    if existing is not None and existing.stages:
        return PipelineInitReport(existing.pipeline_id, existing.name, (), already=True)

    admin = Actor(
        kind="human",
        id=UserId(admin_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )

    bus = CommandBus(db)
    if existing is None:
        # План 11-07 тронул в проходе ТОЛЬКО ЭТО — чем кладётся строка воронки:
        # командой `pipeline.create` через ту же шину и тем же актором, что
        # стадии, а не вставкой. Три исхода выше и ниже не тронуты.
        command = CreatePipeline(pipeline_id=uuid.uuid4(), name=DEFAULT_PIPELINE_NAME)
        outcome = await bus.execute(
            command,
            admin,
            idempotency_key=_default_pipeline_key(tenant_id, generation, command.name),
        )
        pipeline_id, name = command.pipeline_id, command.name
        if outcome.replayed:
            # Повтор отвечает исходом ПЕРВОЙ доставки, а её воронка заведена с
            # другим идентификатором — его читают, а не угадывают.
            async with _ingest_uow(db, tenant_id) as uow:
                laid = await pipeline_stages(uow)
            if laid is None:
                raise RuntimeError(
                    f"в тенанте {tenant_id} воронку завёл соседний прогон, но живой её "
                    "уже нет: её архивировали между двумя прогонами. Заводить вторую "
                    "проход не вправе."
                )
            pipeline_id, name = laid.pipeline_id, laid.name
    else:
        pipeline_id, name = existing.pipeline_id, existing.name

    for stage_name in DEFAULT_STAGE_NAMES:
        await bus.execute(
            CreateStage(stage_id=uuid.uuid4(), pipeline_id=pipeline_id, name=stage_name),
            admin,
            idempotency_key=_default_stage_key(pipeline_id, stage_name),
        )
    return PipelineInitReport(pipeline_id, name, DEFAULT_STAGE_NAMES, already=False)


def _cmd_pipeline_init(args: argparse.Namespace) -> int:
    """Подкоманда ``pipeline init``: завести дефолтную воронку и отчитаться именами.

    Ролью приложения и через ``Database`` — тем же путём, что ``serve``: проход
    пишет шиной, а шина живёт под RLS. Тенант по умолчанию считается ТЕМ ЖЕ
    выражением, что у ``seed --agent-activity``: второе выражение того же
    идентификатора тихо не находило бы контур.
    """
    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.seed import profiles, rng

    database_url = _resolve_database_url(args.database_url)
    os.environ["CORECRM_DATABASE_URL"] = database_url
    get_settings.cache_clear()

    tenant_id = (
        uuid.UUID(args.tenant)
        if args.tenant
        else rng.id_for("tenant", profiles.SEED_TENANT_SLUG, master=DEFAULT_MASTER_SEED)
    )

    async def _run() -> PipelineInitReport:
        db = _Database()
        await db.open()
        try:
            return await init_pipeline(db, tenant_id)
        finally:
            await db.close()

    try:
        report = asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
    except RuntimeError as bad:
        _say_err(f"pipeline init: {bad}")
        return _EX_CONFIG

    if report.already:
        _say(f"{_PIPELINE_ALREADY}: «{report.name}» ({report.pipeline_id})")
        log.info(
            "pipeline.init.already", tenant_id=str(tenant_id), pipeline_id=str(report.pipeline_id)
        )
        return 0

    _say(
        f"pipeline init: воронка «{report.name}» ({report.pipeline_id}),"
        f" стадий заведено {len(report.created)}:"
    )
    for position, stage_name in enumerate(report.created, start=1):
        _say(f"pipeline init:   {position}. {stage_name}")
    log.info(
        "pipeline.init.done",
        tenant_id=str(tenant_id),
        pipeline_id=str(report.pipeline_id),
        stages=len(report.created),
    )
    return 0


# ---------------------------------------------------------------------------
# Этапы доски задач по умолчанию — ПРОДУКТОВОЙ командой (план 12.2-05)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskStagesInitReport:
    """Что сделал прогон :func:`init_task_stages` — для сида и узлов."""

    #: Имена заведённых этапов В ПОРЯДКЕ позиций, последний финальный; пусто, если заводить
    #: было нечего.
    created: tuple[str, ...]
    already: bool


#: Поколение этапов контура — сколько раз их УЖЕ заводили командой. Предиката по тенанту нет:
#: его делает RLS транзакции прохода. Строки ``failed`` не считаются: за неудачей шина ключ не
#: закрепляет.
_TASK_STAGES_GENERATION_SQL: Final = (
    "select count(*) from app.action_log where command = 'task_stage.init' and outcome = 'ok'"
)

#: Любой этап контура — живой или убранный: команда отказывает и на убранном (он держит слот).
_ANY_TASK_STAGE_SQL: Final = "select 1 from app.task_stage limit 1"


def _default_task_stages_key(tenant_id: uuid.UUID, generation: int) -> str:
    """Ключ идемпотентности этапов по умолчанию — от контура и ПОКОЛЕНИЯ.

    Довод ``_default_pipeline_key`` дословно: журнал бессрочен (D-15) и ПЕРЕЖИВАЕТ стирание
    контура (``loader.wipe_tenant``) — сид стирает и заводит тот же детерминированный тенант
    заново, и ключ «контур» был бы израсходован навсегда первым воплощением: второй сид получал
    бы исход доставки, чьих этапов больше нет. Поколение — число успешных ``task_stage.init``
    контура в журнале: у живых этапов проход до ключа не доходит, а после стирания ключ новый.
    Имени в ключе нет: состав кладётся одной командой, а не по этапу.
    """
    return f"task-stages-init:{tenant_id}:{generation}"


async def init_task_stages(db: Database, tenant_id: uuid.UUID) -> TaskStagesInitReport:
    """Завести контуру четыре этапа доски задач — ТОЙ ЖЕ командой, что онбординг.

    ``task_stage.init`` через шину, от имени АКТИВНОГО администратора контура
    (:func:`_activity_admin`, ``D-12-41``) с правами ``DEFAULT_ROLES``: строка ``action_log`` и
    образы вставки в ``audit.change_log`` с её ``action_id`` — тот же след, что у записи из
    интерфейса. Общая точка входа сида (план ``12.2-09``); онбординг шлёт ту же команду сам —
    порт, как у воронки, у него не нужен: команда одна. Глагола CLI нет: живым контурам этапы
    положила ревизия ``0055``, новым — онбординг.

    Три исхода, и все три законны: этапов нет — заводятся; этапы есть — не делается НИЧЕГО
    (``already``, ни команды, ни строки журнала); полукомплекта не бывает — набор кладёт одна
    транзакция команды. Этапы, положенные другим путём МЕЖДУ чтением и командой, команда
    отвергает ``STAGES_EXIST`` — проход читает это как «уже», а не как отказ.
    """
    from corecrm.app.bus import CommandBus, CommandRejected
    from corecrm.app.commands.task_stage_init import STAGES_EXIST, InitTaskStages
    from corecrm.app.defaults import capabilities_of
    from corecrm.app.tasks.stages import DEFAULT_TASK_STAGE_NAMES
    from corecrm.domain.access import Role

    async with _ingest_uow(db, tenant_id) as uow:
        admin_id = await _activity_admin(uow, tenant_id)
        # Поколение — ДО этапов, довод `init_pipeline`: прогон, положивший этапы между двумя
        # чтениями, виден вторым из них, и до ключа проход не доходит.
        cursor = await uow.execute(_TASK_STAGES_GENERATION_SQL)
        counted = await cursor.fetchone()
        generation = 0 if counted is None else int(counted[0])
        cursor = await uow.execute(_ANY_TASK_STAGE_SQL)
        existing = await cursor.fetchone()

    if existing is not None:
        return TaskStagesInitReport((), already=True)

    admin = Actor(
        kind="human",
        id=UserId(admin_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )
    try:
        outcome = await CommandBus(db).execute(
            InitTaskStages(contour_id=tenant_id, names=list(DEFAULT_TASK_STAGE_NAMES)),
            admin,
            idempotency_key=_default_task_stages_key(tenant_id, generation),
        )
    except CommandRejected as refused:
        if str(refused) != STAGES_EXIST:
            raise
        return TaskStagesInitReport((), already=True)
    if outcome.outcome != "ok":
        # Повтор, чья первая доставка ещё идёт: этапы вот-вот лягут, но не этим прогоном.
        raise ActivityRefused(
            f"в тенанте {tenant_id} этапы задач заводит соседний прогон — повторите позже"
        )
    if outcome.replayed:
        return TaskStagesInitReport((), already=True)
    return TaskStagesInitReport(DEFAULT_TASK_STAGE_NAMES, already=False)


# ---------------------------------------------------------------------------
# tenant create — контур одной операцией (план 11-08)
# ---------------------------------------------------------------------------

#: Что печатается, когда заводить нечего. Константа, а не литерал в вызове:
#: узел идемпотентности читает вывод по этим словам.
_TENANT_ALREADY: Final = "tenant create: контур уже заведён"

#: Энтропия сгенерированного пароля в БАЙТАХ: ``token_urlsafe(18)`` — 24 знака
#: URL-безопасного алфавита, 144 бита. Шире предела формы входа снизу (12 знаков,
#: ``user_create.PASSWORD_MIN_LENGTH``) вдвое, и без знаков, которые оболочка или
#: менеджер паролей поймут по-своему.
_GENERATED_PASSWORD_BYTES: Final = 18


#: Строки «база недоступна» трёх глаголов, которые раньше печатали текст драйвера как есть
#: («pool initialization incomplete after 10.0 sec», «connection timeout expired»). Причина —
#: в журнале (`*.refused`), на экране — строка поставки (P12-28, критерий 23 § Phase 12.1).
_DATABASE_DOWN_TENANT_CREATE: Final = (
    "база контура недоступна — повтор достроит недостающее, подробности в журнале процесса"
)
_DATABASE_DOWN_BACKUP: Final = "база недоступна — снимок не снят, подробности в журнале процесса"

#: Снятие оборвалось отказом базы (не недоступностью) или файловой системы (``D-12.1-04``):
#: текст драйвера и ОС — в журнал, на экран — строка и путь файла, на котором отказала ФС.
_SNAPSHOT_INTERRUPTED: Final = (
    "снятие прервано — причина в журнале запуска. Описи нет — каталог {out} не снимок, его"
    " можно удалить"
)

#: Путь файла у отказа ФС полезен оператору — значением через эхо, без текста ОС.
_FAILED_PATH: Final = "; отказ файловой системы на {path}"
_DATABASE_DOWN_RESTORE: Final = (
    "база недоступна — ничего не восстановлено, подробности в журнале процесса"
)


def _cmd_tenant_create(args: argparse.Namespace) -> int:
    """Подкоманда ``tenant create``: завести контур со всем составом и отчитаться поимённо.

    Форма — ``_cmd_pipeline_init`` дословно: ролью приложения и через ``Database``
    (проход пишет шиной, а шина живёт под RLS), DSN в окружение и
    ``get_settings.cache_clear()``, ``SelectorEventLoop``, отказ — строкой в stderr и
    ``EX_CONFIG``, два разных имени событий журнала (``.done`` / ``.already``). Проход
    живёт в ``corecrm.app.tenants.onboarding``; подкоманда подаёт ему порты, которых
    слой ``app`` импортировать не вправе: хешер пароля и ``init_pipeline`` — ту же
    точку входа, что у ``pipeline init``.

    Вывод поимённый: каждая часть печатается СРАЗУ, как только её судьба решена, —
    человек, у которого прогон прервался на воронке, видит, что строка контура,
    роли, администратор и политика уже лежат, и что повтор их не удвоит.

    **Пароль первого администратора — решение, и вот оба пути с ценой.**

    *Умолчание: сгенерировать и напечатать ОДИН раз.* Пароль виден в терминале —
    в прокрутке, в ``script``/``tmux``, в журнале CI, если вывод перехвачен. В
    истории оболочки его нет (она хранит команду, а не вывод), в ``ps`` нет, в
    журнале ``structlog`` нет, в ``action_log.params`` нет («скрыто», ``11-07``).
    Печатается сразу после того, как ``user.create`` зафиксирован, а не в конце
    прохода: отказ политики или воронки после этого пароль уже не теряет.
    Остаточное окно названо: обрыв процесса между фиксацией и печатью строки
    оставит администратора с паролем, которого никто не видел, а команды смены
    пароля в продукте нет — повтор прогона его не перевыпустит (исход первой
    доставки), и восстановить вход сможет только владелец кластера.

    *``--admin-password``.* Виден в ``ps`` всё время работы процесса
    (``/proc/<pid>/cmdline`` читает любой пользователь машины), в истории оболочки —
    навсегда, а через обёртку ещё и в аргументах ``docker compose run``, то есть в
    ``docker inspect`` контейнера, пока он жив. Путь существует для менеджера
    паролей и автоматизации, которые секрет и так держат.

    Умолчанием выбран первый: его цена — одно окно терминала, у второго — три
    места, переживающие сессию. Ни тот, ни другой не печатаются, если
    администратор уже был: напечатанный пароль обязан действовать.
    """
    import psycopg

    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.adapters.security.passwords import PASSWORDS
    from corecrm.app.bus import CommandRejected
    from corecrm.app.tenants.onboarding import (
        CONTOUR_PARTS,
        ContourPart,
        TenantCreateReport,
        create_tenant,
    )

    database_url = _resolve_database_url(args.database_url)
    os.environ["CORECRM_DATABASE_URL"] = database_url
    get_settings.cache_clear()

    generated = args.admin_password is None
    password = (
        secrets.token_urlsafe(_GENERATED_PASSWORD_BYTES) if generated else args.admin_password
    )
    numbers = {part.name: position for position, part in enumerate(CONTOUR_PARTS, start=1)}

    def _announce(part: ContourPart, *, laid: bool) -> None:
        state = "заведено этим прогоном" if laid else "уже было"
        _say(f"tenant create:   {numbers[part.name]}. {part.title} — {state}")
        if part.name == "admin" and laid and generated:
            _say(
                "tenant create: пароль первого администратора — печатается ОДИН раз и "
                f"больше нигде не хранится: {password}"
            )

    async def _run() -> TenantCreateReport:
        db = _Database()
        await db.open()
        try:
            return await create_tenant(
                db,
                passwords=PASSWORDS,
                lay_pipeline=init_pipeline,
                slug=args.slug,
                display_name=args.name,
                admin_email=args.admin_email,
                admin_display_name=args.admin_name,
                admin_password=password,
                timezone=args.timezone,
                progress=_announce,
            )
        finally:
            await db.close()

    try:
        report = asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
    except (RuntimeError, CommandRejected, psycopg.Error) as bad:
        # Отказ базы — строкой поставки, а не текстом драйвера (P12-28, критерий 23 § 12.1):
        # «pool initialization incomplete after 10.0 sec» стоял на экране как есть. Отказ
        # прохода и шины (`RuntimeError`, `CommandRejected`) — строка продукта, она остаётся.
        shown = _DATABASE_DOWN_TENANT_CREATE if isinstance(bad, psycopg.Error) else str(bad)
        _say_err(f"tenant create: {shown}")
        log.warning(
            "tenant.create.refused", slug=args.slug, reason=str(bad), error=type(bad).__name__
        )
        return _EX_CONFIG

    totals = (
        f"ролей {report.roles}, администратор {report.admin_email},"
        f" ревизий политики агента {report.policy_revisions}, стадий воронки {report.stages},"
        f" этапов задач {report.task_stages}"
    )
    if "admin" not in report.completed:
        _say(
            "tenant create: администратор уже был — пароль не менялся, поданный"
            " этим прогоном не применён"
        )
    if report.already:
        _say(
            f"{_TENANT_ALREADY}: «{report.display_name}» ({report.slug}, {report.tenant_id});"
            f" {totals}"
        )
        log.info("tenant.create.already", tenant_id=str(report.tenant_id), slug=report.slug)
        return 0

    _say(
        f"tenant create: контур «{report.display_name}» ({report.slug}, {report.tenant_id})"
        f" — достроено частей {len(report.completed)} из {len(CONTOUR_PARTS)}; {totals}"
    )
    log.info(
        "tenant.create.done",
        tenant_id=str(report.tenant_id),
        slug=report.slug,
        completed=list(report.completed),
    )
    return 0


#: Путь к файлу, как его НАБРАЛ оператор (P12-27): обёртка монтирует каталог файла в
#: контейнер и подаёт подкоманде путь ВНУТРИ него, а набранный — этой переменной, для
#: заголовка и строк отказа. Без обёртки переменной нет, и печатается ``--from``.
_CONFIGURE_SHOWN_PATH: Final = "CORECRM_CONFIGURE_SHOWN_PATH"

#: Префикс строк ``tenant configure`` — форма ``tenant create: `` (UI-SPEC § Copywriting).
_CONFIGURE_PREFIX: Final = "tenant configure: "


def _cmd_tenant_configure(args: argparse.Namespace) -> int:
    """Подкоманда ``tenant configure``: файл слоя заказчика — в контур по частям, через шину.

    Форма — ``_cmd_tenant_create``: ролью приложения и через ``Database`` (проход пишет
    шиной, а шина живёт под RLS), DSN в окружение и ``get_settings.cache_clear()``,
    ``SelectorEventLoop``, отказ — строками в stderr и ``EX_CONFIG``. Проход живёт в
    ``corecrm.app.tenants.configure``, чтение и проверка файла — в ``configure_file``.

    Порядок (UI-SPEC § «Поверхность без пикселя»): файл читается целиком (не прочитан —
    ОДНА строка); установленное снимается через единственный вход реестров слоя
    (``installed_now`` зовёт ``layer_registry()`` первым: процесс шину до проверки файла не
    трогает, ревизия 2 плана); проверяется ВСЁ, включая то, что видно только по базе, и
    печатается разом с итогом «ничего не применено — ошибок в файле: N»; ошибок нет — части
    печатаются по одной сразу после команды.

    **Сырой текст исключения на экран не выходит** (P12-28) — ни ``psycopg``, ни
    ``tomllib``, ни отказа чужой команды: оператору — строка своей константы, причина — в
    ``log.warning`` (``tenant.configure.refused``), значения — через ``echoed()``, чтобы и
    строка журнала пережила консоль cp1251. Прецедент ``tenant create`` (``{bad}`` как есть)
    НЕ повторяется.
    """
    import psycopg

    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.app.bus import CommandBus
    from corecrm.app.layer import CAUSE_ABOVE, LayerContractError
    from corecrm.app.operator_text import echoed
    from corecrm.app.tenants.configure import (
        COMMANDS_DONE,
        CONFIGURE_PARTS,
        DB_DOWN_AFTER,
        DB_DOWN_BEFORE,
        DONE,
        HEADER,
        LAYER_CAUSE,
        LOGO_REMINDER,
        ConfigurePart,
        ConfigureRefused,
        ConfigureReport,
        PartState,
        configure_tenant,
        refusal_without_database,
    )
    from corecrm.app.tenants.configure_file import (
        SingleRefusal,
        check_file,
        installed_now,
        read_config_file,
        refused_total,
    )

    shown = os.environ.get(_CONFIGURE_SHOWN_PATH) or args.from_file
    header = HEADER.format(slug=echoed(args.slug), path=echoed(shown))
    numbers = {part.name: position for position, part in enumerate(CONFIGURE_PARTS, start=1)}
    said: dict[str, bool] = {"header": False, "applied": False}

    def _header(say: Callable[[str], None]) -> None:
        if not said["header"]:
            said["header"] = True
            say(f"{_CONFIGURE_PREFIX}{header}")

    def _refuse(
        lines: Iterable[str],
        reason: str,
        *,
        total: int | None = None,
        cause: BaseException | None = None,
    ) -> int:
        _header(_say_err)
        for line in lines:
            _say_err(f"{_CONFIGURE_PREFIX}{line}")
        if total is not None:
            _say_err(f"{_CONFIGURE_PREFIX}{refused_total(total)}")
        # Причина-исключение — в журнал, полем `cause`, с типом (WR-D03): на экран сырой
        # текст не выходит (P12-28), но и не теряется.
        extra = {} if cause is None else {"cause": echoed(f"{type(cause).__name__}: {cause}")}
        log.warning(
            "tenant.configure.refused", slug=echoed(args.slug), reason=echoed(reason), **extra
        )
        return _EX_CONFIG

    parsed = read_config_file(Path(args.from_file), shown)
    if isinstance(parsed, SingleRefusal):
        return _refuse([parsed.line], parsed.reason)
    try:
        installed = installed_now()
    except LayerContractError as broken:
        # Отказ старта у слоя общий для процессов (`12-11`); строка — своя, продуктовая.
        # «Причина названа исключением выше» верна у процесса с трейсбэком, а этот глагол
        # его не печатает: хвост — указатель на журнал, причина — в журнал (WR-D03).
        line = echoed(str(broken))
        if broken.__cause__ is not None:
            line = line.replace(CAUSE_ABOVE, LAYER_CAUSE)
        return _refuse([line], str(broken), cause=broken.__cause__)
    checked = check_file(parsed.raw, parsed.base_dir, installed=installed)
    early = refusal_without_database(args.slug, checked)
    if early is not None:
        return _refuse(early.lines, "; ".join(early.lines), total=len(early.lines))

    database_url = _resolve_database_url(args.database_url)
    os.environ["CORECRM_DATABASE_URL"] = database_url
    get_settings.cache_clear()

    def _announce(part: ConfigurePart, *, state: PartState, line: str, logo_written: bool) -> None:
        _header(_say)
        _say(f"{_CONFIGURE_PREFIX}  {numbers[part.name]}. {line}")
        if logo_written:
            _say(f"{_CONFIGURE_PREFIX}{LOGO_REMINDER}")
        if state == "applied":
            said["applied"] = True

    async def _run() -> ConfigureReport:
        db = _Database()
        await db.open()
        try:
            return await configure_tenant(
                CommandBus(db), slug=args.slug, checked=checked, progress=_announce
            )
        finally:
            await db.close()

    try:
        report = asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
    except ConfigureRefused as refused:
        return _refuse(
            refused.lines,
            refused.reason or "; ".join(refused.lines),
            total=len(refused.lines) if refused.counted else None,
        )
    except (psycopg.Error, OSError) as down:
        # База недоступна. Ошибки файла, уже найденные без базы, оператор получает всё равно.
        lines = [DB_DOWN_AFTER] if said["applied"] else [*checked.errors, DB_DOWN_BEFORE]
        return _refuse(lines, f"{type(down).__name__}: {down}")

    _say(
        f"{_CONFIGURE_PREFIX}"
        + DONE.format(
            applied=report.count("applied"),
            already=report.count("already"),
            absent=report.count("absent"),
        )
    )
    _say(f"{_CONFIGURE_PREFIX}{COMMANDS_DONE.format(count=report.executed)}")
    log.info(
        "tenant.configure.done" if report.executed else "tenant.configure.already",
        tenant_id=str(report.contour_id),
        slug=echoed(args.slug),
        states=dict(report.states),
        executed=report.executed,
    )
    return 0


# ---------------------------------------------------------------------------
# tenant delete — удаление контура операцией владельца (критерий 10 § Phase 12.1, план 12.1-10)
# ---------------------------------------------------------------------------


def _cmd_tenant_delete(args: argparse.Namespace) -> int:
    """Подкоманда ``tenant delete --slug X --confirm X``: снять строки и байты контура, необратимо.

    Порядок и его доводы — :mod:`corecrm.app.tenants.deletion`. Здесь — то, чего слою ``app``
    иметь нельзя: соединение ``psycopg`` и хранилище байтов.

    **Отказы до базы:** ``--confirm`` не равен ``--slug`` (``T-12.1-10-01``: опечатка не должна
    стоить контура) и корня байтов нет (том не смонтирован: строки снялись бы, а байты — нет).
    **Отказы до записи:** роль не владелец (``T-12.1-10-05``), контура с таким слагом нет. Всё —
    строкой и кодом 78 (``EX_CONFIG``), причина — в журнал (``tenant.delete.refused``).

    **Строки — одной транзакцией владельца, байты — после коммита.** Отказ файловой системы —
    строкой и кодом 78 ПОСЛЕ коммита: строки уже сняты, и повтор той же командой (надгробие
    стоит — база не трогается) доделывает байты. Повтор печатает «уже удалён» и снимает то, что
    осталось в каталоге контура.
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.adapters.file_store import DOCUMENT_STORE
    from corecrm.app.documents.storage import DocumentStoreUnavailable
    from corecrm.app.operator_text import echoed
    from corecrm.app.tenants import deletion

    if args.confirm != args.slug:
        line = deletion.CONFIRM_MISMATCH.format(
            confirm=echoed(args.confirm), slug=echoed(args.slug)
        )
        return _tenant_delete_refused(line, "confirm")
    root = get_settings().document_store_root
    if not root.is_dir():
        return _tenant_delete_refused(
            deletion.DOCUMENTS_ABSENT.format(root=root), "documents-absent"
        )

    database_url = _resolve_database_url(args.database_url)
    try:
        with psycopg.connect(psycopg_dsn(database_url)) as conn:
            report = deletion.delete_contour(conn, args.slug)
    except deletion.DeletionRefused as refused:
        return _tenant_delete_refused(str(refused), refused.reason)
    except psycopg.OperationalError as down:
        return _tenant_delete_refused(
            deletion.DATABASE_DOWN, "database-unavailable", cause=f"{type(down).__name__}: {down}"
        )
    except psycopg.Error as bad:
        return _tenant_delete_refused(
            deletion.FAILED, "failed", cause=f"{type(bad).__name__}: {bad}"
        )
    for line in deletion.report_lines(report):
        _say(f"{deletion.PREFIX}{line}")
    log.info(
        "tenant.delete.rows",
        tenant_id=str(report.tenant_id),
        slug=echoed(report.slug),
        already=report.already,
        removed=dict(report.removed),
        journal_rows=report.journal_rows,
        audit_images=report.audit_images,
        action_id=report.action_id,
    )

    try:
        files = DOCUMENT_STORE.remove_tenant(report.tenant_id)
    except DocumentStoreUnavailable as bad:
        cause = f"{type(bad).__name__}: {bad}; {type(bad.__cause__).__name__}: {bad.__cause__}"
        return _tenant_delete_refused(deletion.BYTES_REFUSED, "bytes", cause=cause)
    _say(f"{deletion.PREFIX}{deletion.BYTES_REMOVED.format(files=files)}")
    _say(f"{deletion.PREFIX}{deletion.REMNANTS}")
    log.info(
        "tenant.delete.done",
        tenant_id=str(report.tenant_id),
        slug=echoed(report.slug),
        already=report.already,
        files=files,
    )
    return 0


def _tenant_delete_refused(line: str, reason: str, *, cause: str | None = None) -> int:
    """Строка отказа удаления на экран; код причины и текст исключения — в журнал."""
    from corecrm.app.tenants.deletion import PREFIX

    _say_err(f"{PREFIX}{line}")
    log.warning(
        "tenant.delete.refused", reason=reason, **({} if cause is None else {"cause": cause})
    )
    return _EX_CONFIG


# ---------------------------------------------------------------------------
# seed deals — сделки контура ПРОДУКТОВОЙ цепочкой (план 10-26)
# ---------------------------------------------------------------------------
#
# ПОЧЕМУ ПРОХОД ЖИВЁТ ЗДЕСЬ, А НЕ В ``seed/loader.py``
# ----------------------------------------------------
#
# Загрузчик держит ОДНУ транзакцию владельца с ПОГАШЕННЫМИ триггерами аудита —
# иначе уборка контура писала бы в ``audit.change_log`` события, которых никто
# не совершал. Сделку же кладёт КОМАНДА, а у команды вся ценность в том, что
# вместе с доменной строкой появляются строка ``action_log``, before/after-образ
# в ``audit.change_log`` и строка ленты. Положи сделки внутри загрузчика —
# образов не будет, и кнопка «Откатить» у сидового переноса не сработает НИ
# РАЗУ, тогда как у переноса, сделанного руками, сработает. Ровно та регрессия,
# которую опознают через полгода и которая ничем себя не выдаёт.
#
# Поэтому проход идёт ПОСЛЕ ``loader.load``, своим соединением, с триггерами на
# месте. Цена названа: приведение меток времени (``loader.stamp_deals``)
# требует их обратного погашения на два такта — и требует ВЛАДЕЛЬЦА, потому что
# ``created_at`` прикладной роли на обновление не выдан вовсе (замер по
# ``information_schema.column_privileges`` 2026-09-28: у ``corecrm_app`` есть
# UPDATE на шести колонках ``app.deal``, и ``created_at`` среди них нет).

#: Живые стадии воронки В ПОРЯДКЕ позиций. Индекс в этом списке — то, чем
#: материал называет целевую стадию: названий сид не знает и знать не должен.
_DEAL_STAGES_SQL: Final = (
    "select id, name from app.stage where pipeline_id = %s and archived_at is null"
    " order by position, id"
)

#: Раскладка по стадиям — читается ИЗ БАЗЫ после укладки.
#:
#: **Правило введено планом ``09-21`` и стоило там дорого: число, с которого
#: план начался, было НОЛЬ.** Число, посчитанное материалом, меряет генератор;
#: приёмка плотности ссылается на число сделок НА СТАДИИ, и снимать его надо с
#: продукта.
_DEAL_BY_STAGE_SQL: Final = (
    "select s.position, s.name, count(d.id),"
    "       count(d.id) filter (where d.amount is null)"
    "  from app.stage s"
    "  left join app.deal d on d.stage_id = s.id and d.tenant_id = s.tenant_id"
    " where s.pipeline_id = %s and s.archived_at is null"
    " group by s.position, s.name"
    " order by s.position"
)

#: Сделки по валютам — то же самое и по той же причине. ``nulls last``: «без
#: суммы» читается последней строкой, а не вклинивается в список валют.
_DEAL_BY_CURRENCY_SQL: Final = (
    "select d.currency, count(*) from app.deal d"
    " where d.pipeline_id = %s group by d.currency order by d.currency nulls last"
)

#: Переносы АГЕНТА, дошедшие до ленты. Считается по ``public.history_event``, а
#: не по материалу: строка ленты и есть то, что человек увидит на Экране 35.
_DEAL_AGENT_MOVES_SQL: Final = (
    "select count(*) from public.history_event"
    " where tenant_id = %s and tool = %s and actor_kind = 'agent'"
    "   and payload ->> 'span_id' is not null"
)

#: Роль сеанса прохода обходит RLS — первое чтение :func:`seed_deals`.
#:
#: Форма ``onboarding._BYPASS_SQL``: прикладной роли ``pg_roles`` виден, и вопрос
#: задаётся про ``current_user`` — то есть про роль, в которую сеанс ВСТАЛ, а не
#: про того, кто подключился (``session_user`` суженного прохода — владелец).
_SEED_DEALS_BYPASS_SQL: Final = (
    "select rolsuper or rolbypassrls from pg_catalog.pg_roles where rolname = current_user"
)

#: Отказ прохода сделок, запущенного ролью, которая обходит RLS.
#:
#: Объявленная строка, а не текст на месте: узел ``test_seed_cli.py`` сверяет
#: отказ с ней посимвольно. Запрос воронки ``deal.create`` написан БЕЗ предиката
#: по тенанту — «его держит RLS» (``PIPELINE_OF_TENANT_SQL``), — и под ролью,
#: обходящей RLS, сделки второго контура легли бы в воронку первого (``D-10-36``).
SEED_DEALS_NOT_NARROWED: Final = (
    "проход сделок сида запущен ролью, которая обходит RLS (суперпользователь или "
    "BYPASSRLS): запрос воронки команды deal.create держит RLS, и под такой ролью сделки "
    "контура легли бы в чужую воронку. Проход обязан идти под ролью политик — "
    "`_cmd_seed_deals` сужает DSN владельца параметром `options=-c role=…`"
)

#: Что печатает сид, когда агентских переносов НЕ БУДЕТ.
#:
#: Объявленная заглушка, а не украшение вывода: по правилу проекта «тихих»
#: заглушек нет. Умолчание ``CORECRM_AGENT_SHADOW`` — «включено», и это
#: fail-closed рубеж контура (``T-05-13-03``): шина отклоняет ЛЮБУЮ доменную
#: команду агента. Сид не имеет права его снять — переменная объявляет ДОВЕРИЕ
#: к агенту, и инструмент, снявший её за администратора, отменил бы рубеж молча
#: на каждом контуре. Прецедент ответа — ``seed --agent-activity``, который при
#: поднятом shadow ОТКАЗЫВАЕТСЯ и называет команду починки.
DEAL_AGENT_MOVES_ARE_NOT_SEEDED: Final = (
    "seed: переносов сделок АГЕНТОМ в контуре НЕТ — поднят shadow-режим "
    "(CORECRM_AGENT_SHADOW, умолчание «включено»), и шина отклоняет любую доменную "
    "команду агента. Это объявленная заглушка, а не дефект: блок сделки покажет "
    "переносы людей и ни одной ссылки на факт от агента. Чтобы они появились: "
    "CORECRM_AGENT_SHADOW=0 corecrm seed"
)

#: Что печатает сид, когда агентских переносов оказалось МЕНЬШЕ объявленного.
#:
#: Седьмой потолок политики (``MAX_ACTIONS_PER_HOUR``) считается по ``app.action_log``
#: за скользящий час, а журнал сид не убирает и убирать не может (``D-15``).
#: Значит предел тратится ИСТОРИЕЙ КОНТУРА, а не одним прогоном: три-четыре
#: пересева подряд исчерпывают его на малом профиле (замер 2026-09-28: 40 строк
#: ``outcome='ok'`` за час у одного тенанта, после чего сид падал
#: ``PolicyDenied``).
#:
#: **Падать здесь нельзя, и это решение, а не снисходительность.** Команда,
#: исход которой зависит от того, как давно её запускали в прошлый раз, не
#: является повторяемой — а повторяемость ``corecrm seed`` объявлена (``DATA-02``).
#: Поэтому остаток переносов делают ЛЮДИ, а недостача называется ЧИСЛОМ: тихо
#: недосеянный контур обнаружился бы на Экране 35, а не здесь.
DEAL_AGENT_MOVES_HIT_THE_CEILING: Final = (
    "seed: агентских переносов сделано МЕНЬШЕ объявленного — упёрлись в седьмой "
    "потолок политики (действий агента за час у тенанта). Потолок считается по "
    "app.action_log за скользящий час, а журнал сид не убирает: предел тратится "
    "историей контура. Остаток переносов сделан людьми. Чтобы получить полный "
    "набор: подождать час либо сеять контур на чистой базе"
)


@dataclass(frozen=True)
class DealSeedReport:
    """Что проход положил. Числа СНЯТЫ С БАЗЫ, а не посчитаны материалом."""

    pipeline_id: uuid.UUID
    deals: int
    moves: int
    agent_moves: int
    #: ``(position, name, сделок, без суммы)`` по каждой живой стадии.
    by_stage: tuple[tuple[int, str, int, int], ...]
    #: ``(код валюты либо None, сделок)``.
    by_currency: tuple[tuple[str | None, int], ...]
    #: ``(сделка, момент входа на стадию, момент заведения)`` — вход приведения
    #: меток времени. Проход их не ставит: разбор в его докстроке.
    entered_at: tuple[tuple[uuid.UUID, datetime, datetime], ...]
    shadow_is_up: bool


def _deal_key(pipeline_id: uuid.UUID, deal_id: uuid.UUID, verb: str) -> str:
    """Ключ идемпотентности — от ВОРОНКИ, сделки и глагола.

    **Воронка в ключе не украшение, а условие повторяемости сида.**
    Идемпотентность шины живёт в ``app.action_log``, а журнал НЕ убирается и
    убираться не может (``D-15``: он переживает запись, которую описывает).
    Ключ, производный только от сделки, на ВТОРОМ прогоне сида нашёл бы строку
    первого и вернул её исход — не положив ни одной сделки, потому что саму
    строку уборка уже снесла. Контур получился бы с шестью стадиями и ПУСТОЙ
    доской, а прогон был бы зелен.

    Воронка же заводится каждым прогоном заново (``pipeline init`` после уборки
    видит пустую базу и кладёт новый ``uuid4``), поэтому ключи прогона свежи, а
    внутри прогона устойчивы: прерванный и перезапущенный сид получает на уже
    положенные сделки исход первой доставки, а не отказ ``NAME_TAKEN``. Тот же
    приём и тот же довод, что у :func:`_default_stage_key`.
    """
    return f"seed-{verb}:{pipeline_id}:{deal_id}"


async def _deal_agent_actor(db: Database, tenant_id: uuid.UUID) -> Actor:
    """Актор служебной учётки агента. Её отсутствие — ОТКАЗ, а не тихий пропуск."""
    from corecrm.app.defaults import capabilities_of
    from corecrm.domain.access import Role

    agent_id = await _agent_actor_id(db, tenant_id)
    if agent_id is None:
        raise RuntimeError(
            f"в тенанте {tenant_id} нет учётки с ролью agent: переносить сделки агенту "
            "не от чьего имени, а материал их объявил"
        )
    return Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.AGENT)),
    )


async def _set_agent_policy(bus: Any, admin: Actor, pipeline_id: uuid.UUID, *, open_: bool) -> None:
    """Поставить снимок политики: открытый переносу сделок либо дефолтный.

    **Зачем открывать.** :data:`~corecrm.app.policy.DEFAULT_POLICY_RULES`
    объявляет ``deal.move_stage: deny``, и объявляет НАЗВАННЫМ правилом (план
    ``10-10``): поставка приезжает заказчику с самым узким порогом. Сид обязан
    этот порог пройти — иначе агентских переносов в контуре не будет вовсе, — и
    проходит его ровно тем способом, которым его проходит администратор:
    продуктовой командой ``agent.policy_set``, снимком ЦЕЛИКОМ. Вставка в
    таблицу наполнила бы контур состоянием, которого продукт не умеет
    создавать (довод дословно ``seed --agent-activity``).

    **Зачем возвращать.** Контур, уехавший заказчику с ``auto`` на переносе
    сделок, был бы молча ослабленным рубежом — то есть ровно тем, против чего
    названное правило и заведено. Журнал при этом честен: каждое действие
    агента несёт ``policy_revision`` той ревизии, под которой прошло, и две
    строки ``action_log`` про смену политики видны на Экране 20 как обычные
    действия администратора.
    """
    from corecrm.app.commands.agent_policy_set import SetAgentPolicy
    from corecrm.app.commands.deal_move_stage import MoveDealStage
    from corecrm.app.policy import DEFAULT_POLICY_DEFAULT_MODE, DEFAULT_POLICY_RULES

    rules = dict(DEFAULT_POLICY_RULES)
    if open_:
        rules[MoveDealStage.Meta.name] = "auto"
    key = f"seed-policy-{'open' if open_ else 'back'}:{pipeline_id}"
    await bus.execute(
        SetAgentPolicy(
            policy_id=uuid.uuid5(uuid.NAMESPACE_OID, key),
            paused=False,
            rules=rules,
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
        ),
        admin,
        idempotency_key=key,
    )


async def seed_deals(
    db: Database,
    *,
    dataset: Any,
    tenant_id: uuid.UUID,
    announce: Callable[[str], None] = _say,
) -> DealSeedReport:
    """Положить сделки контура ПРОДУКТОВОЙ цепочкой. Числа отчёта сняты с базы.

    Порядок несущий, и каждый шаг имеет смысл только после предыдущего:

    1. **воронка и стадии** — :func:`init_pipeline`, ТА ЖЕ подкоманда, которой
       воронку заводят у заказчика. Своего списка названий у сида нет: второй
       состав разошёлся бы с первым молча, и разошёлся бы У ЗАКАЗЧИКА;
    2. **сделки** — ``deal.create`` шиной от администратора контура. Стадию
       команда выбирает САМА (первая живая по ``position``), поэтому каждая
       сделка встаёт на первую и ждёт переноса;
    3. **переносы** — ``deal.move_stage`` на целевую стадию материала. Человек
       двигает без ссылки на факт (он сам себе факт: его личность и образы
       строки лежат в журнале), агент — только со ссылкой, и это ``D-10-12``;
    4. **очередь публикации снимается** — но уже НЕ здесь (план ``11-23``):
       проход идёт под ролью политик, у которой ``delete`` на ``app.outbox``
       нет, и уборка стоит на ноге владельца в
       :func:`corecrm.seed.loader.stamp_deals`.

    **Первое чтение — рубеж сужения** (форма ``onboarding._refuse_bypass``): роль
    сеанса, обходящая RLS, — отказ :data:`SEED_DEALS_NOT_NARROWED` до первой
    команды. Рубеж воронки ниже — второй, и он остаётся.

    **Исход каждого шага проверяется, и это не педантизм.** Стадий в воронке
    меньше, чем адресует материал, — отказ: раскладка молча съехала бы на
    соседнюю стадию, и «ровно одна стадия пуста» перестало бы быть верным
    незаметно. Агентских переносов в ленте меньше, чем объявлено, — отказ:
    звено 9 цепочки критерия 3 смотреть было бы не на чем, а прогон был бы
    зелен.

    **Меток времени проход НЕ ставит.** ``deal.create`` и ``deal.move_stage``
    пишут ``stage_entered_at = now()`` ЛИТЕРАЛОМ в собственном операторе, и
    превращать его в параметр значило бы править ПРОДУКТОВОЕ поведение ради
    сида. Проход отдаёт нужные моменты отчётом, а приводит их
    :func:`corecrm.seed.loader.stamp_deals` — владельцем и с погашенными
    триггерами, ровно как ``_CALL_STAMP_SQL`` приводит метки звонков.
    """
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.deal_create import PIPELINE_OF_TENANT_SQL, CreateDeal
    from corecrm.app.commands.deal_move_stage import MoveDealStage
    from corecrm.app.defaults import capabilities_of
    from corecrm.app.policy import RATE_EXHAUSTED, PolicyDenied
    from corecrm.domain.access import Role
    from corecrm.domain.ids import ClientId
    from corecrm.seed.generator import deal_material
    from corecrm.settings import agent_shadow_enabled

    async with _ingest_uow(db, tenant_id) as uow:
        cursor = await uow.execute(_SEED_DEALS_BYPASS_SQL)
        bypass = await cursor.fetchone()
    if bypass is None or bool(bypass[0]):
        raise RuntimeError(SEED_DEALS_NOT_NARROWED)

    material = deal_material(dataset)
    pipeline_id = (await init_pipeline(db, tenant_id)).pipeline_id
    shadow_is_up = agent_shadow_enabled()

    async with _ingest_uow(db, tenant_id) as uow:
        admin_id = await _activity_admin(uow, tenant_id)
        cursor = await uow.execute(_DEAL_STAGES_SQL, (str(pipeline_id),))
        stages = [uuid.UUID(str(item[0])) for item in await cursor.fetchall()]
        # ВТОРОЙ рубеж — «сделки лягут в воронку этого контура» — ТЕМ ЖЕ
        # запросом, каким воронку спросит `deal.create`, а не своим. Второй
        # запрос того же вопроса разошёлся бы с первым в день, когда воронок
        # станет две, и разошёлся бы МОЛЧА. Первый рубеж — сужение роли — выше.
        cursor = await uow.execute(PIPELINE_OF_TENANT_SQL)
        chosen = await cursor.fetchone()

    if chosen is None or uuid.UUID(str(chosen[0])) != pipeline_id:
        raise RuntimeError(
            f"`deal.create` положила бы сделки в воронку {chosen and chosen[0]}, а этот "
            f"контур завёл {pipeline_id}. Команда ищет воронку БЕЗ предиката по тенанту "
            "(его держит RLS), значит политики эту выборку не сузили: проход не сужен до "
            "роли политик либо политика воронки снята (D-10-36)"
        )

    if not material:
        return DealSeedReport(pipeline_id, 0, 0, 0, (), (), (), shadow_is_up)

    needed = max(item.stage_index for item in material) + 1
    if len(stages) < needed:
        raise RuntimeError(
            f"в воронке {pipeline_id} живых стадий {len(stages)}, а материал сделок "
            f"адресует {needed}-ю: раскладка молча съехала бы на соседнюю стадию, и "
            "«ровно одна стадия пуста» перестало бы быть верным незаметно"
        )

    admin = Actor(
        kind="human",
        id=UserId(admin_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )
    bus = CommandBus(db)
    clients_by_key = {row.natural_key: row for row in dataset.clients}
    reference_now = dataset.reference_now

    entered: list[tuple[uuid.UUID, datetime, datetime]] = []
    for item in material:
        await bus.execute(
            CreateDeal(
                deal_id=item.deal_id,
                client_id=ClientId(clients_by_key[item.client_key].id),
                title=item.title,
                # Сумма строится из ТЕКСТА, а не из `float`: та же граница денег,
                # по которой доска читает суммы `numeric::text` (план 10-09).
                amount=None if item.amount is None else Decimal(item.amount),
                currency=item.currency,
            ),
            admin,
            idempotency_key=_deal_key(pipeline_id, item.deal_id, "deal"),
        )
        entered.append(
            (
                item.deal_id,
                reference_now - timedelta(days=item.days_on_stage),
                reference_now - timedelta(days=item.created_days_before),
            )
        )

    planned_by_agent = [item for item in material if item.by_agent]
    agent: Actor | None = None
    if planned_by_agent and not shadow_is_up:
        await _set_agent_policy(bus, admin, pipeline_id, open_=True)
        agent = await _deal_agent_actor(db, tenant_id)

    moves = 0
    ceiling_hit = False
    for item in material:
        if item.stage_index == 0:
            continue
        by_agent = item.by_agent and agent is not None
        actor = agent if by_agent and agent is not None else admin
        command = MoveDealStage(
            deal_id=item.deal_id,
            client_id=ClientId(clients_by_key[item.client_key].id),
            to_stage_id=stages[item.stage_index],
            # Ссылка на факт — ТОЛЬКО у агента, и это не послабление человеку:
            # его личность и образы строки «до»/«после» уже лежат в
            # `action_log` и `audit.change_log` (D-10-12).
            span_id=item.span_id if by_agent else None,
        )
        key = _deal_key(pipeline_id, item.deal_id, "move")
        try:
            await bus.execute(command, actor, idempotency_key=key)
        except PolicyDenied as denied:
            # Ловится ТОЛЬКО седьмой потолок, и по тексту продукта, а не по
            # классу: `PolicyDenied` отвечает и за порог `deny`, и за паузу
            # тенанта, и глотать их значило бы прятать настоящую поломку
            # рубежа. Разбор, почему не падаем, — у
            # `DEAL_AGENT_MOVES_HIT_THE_CEILING`.
            if not by_agent or RATE_EXHAUSTED not in str(denied):
                raise
            ceiling_hit = True
            agent = None
            await bus.execute(
                command.model_copy(update={"span_id": None}),
                admin,
                idempotency_key=key,
            )
        moves += 1

    if planned_by_agent and not shadow_is_up:
        await _set_agent_policy(bus, admin, pipeline_id, open_=False)

    async with _ingest_uow(db, tenant_id) as uow:
        cursor = await uow.execute(_DEAL_BY_STAGE_SQL, (str(pipeline_id),))
        by_stage = tuple(
            (int(item[0]), str(item[1]), int(item[2]), int(item[3]))
            for item in await cursor.fetchall()
        )
        cursor = await uow.execute(_DEAL_BY_CURRENCY_SQL, (str(pipeline_id),))
        by_currency = tuple(
            (None if item[0] is None else str(item[0]), int(item[1]))
            for item in await cursor.fetchall()
        )
        cursor = await uow.execute(_DEAL_AGENT_MOVES_SQL, (str(tenant_id), MoveDealStage.Meta.name))
        counted = await cursor.fetchone()
        agent_moves = 0 if counted is None else int(counted[0])

    if shadow_is_up:
        announce(DEAL_AGENT_MOVES_ARE_NOT_SEEDED)
    elif ceiling_hit:
        announce(f"{DEAL_AGENT_MOVES_HIT_THE_CEILING}: {agent_moves} из {len(planned_by_agent)}")
    elif agent_moves != len(planned_by_agent):
        raise RuntimeError(
            f"агентских переносов в ленте {agent_moves}, а материал объявил "
            f"{len(planned_by_agent)}: часть переносов агента не дошла до Экрана 35, и "
            "звено 9 цепочки критерия 3 смотреть было бы не на чем"
        )

    return DealSeedReport(
        pipeline_id=pipeline_id,
        deals=sum(count for _, _, count, _ in by_stage),
        moves=moves,
        agent_moves=agent_moves,
        by_stage=by_stage,
        by_currency=by_currency,
        entered_at=tuple(entered),
        shadow_is_up=shadow_is_up,
    )


def _cmd_seed_deals(
    database_url: str, dataset: Any, *, announce: Callable[[str], None] = _say
) -> DealSeedReport:
    """Синхронный погонщик прохода: сузить DSN, открыть ``Database``, позвать, привести метки.

    **Проход идёт под РОЛЬЮ ПОЛИТИК, и это закрытие ``D-10-36`` (план ``11-23``).**
    Запрос воронки ``deal.create`` (``PIPELINE_OF_TENANT_SQL``) написан без
    предиката по тенанту — «его держит RLS», — а сид ходил владельцем
    (``rolbypassrls = t``), и второму контуру доставалась воронка первого
    (``ForeignKeyViolation deal_pipeline_same_tenant_fk``, замер фазы 10). Запись
    фазы 10 назвала два пути закрытия. **Выбран второй** — ``SET ROLE`` на
    соединении прохода, параметром подключения ``options=-c role=<роль>``
    (:func:`corecrm.seed.loader.narrowed_dsn`): сеанс встаёт в роль политик,
    RLS начинает применяться, гранты сужаются до продуктовых, а имя роли читается
    из каталога (:func:`corecrm.seed.loader.policy_role`). **Отвергнут первый** —
    DSN прикладной роли: её секрета в контейнере сида нет, а заводить его ради
    сида значило бы расширять поставку. **Отвергнут и предикат в запросе
    команды** — довод ``10-09``: второе место предиката видимости.

    Сужаются ОБА контура, а не только сосед: при повторном сиде в кластере уже
    лежит живая воронка соседа прошлого прогона, и несуженный проход
    демонстрационного контура упёрся бы в тот же рубеж.

    **Окружение процесса возвращается (``D-11-30``).** ``Database`` читает адрес
    из настроек, поэтому DSN по-прежнему уезжает в окружение и кэш настроек
    сбрасывается — но в ``finally`` возвращается прежнее значение (или его
    отсутствие) и кэш сбрасывается снова. Узел, открывший ``Database()`` после
    ``main(["seed", …])``, раньше получал пул ВЛАДЕЛЬЦА мимо RLS.

    Метки времени и уборку очереди публикации делает владелец
    (:func:`corecrm.seed.loader.stamp_deals`): ``created_at`` прикладной роли на
    обновление не выдан, ``delete`` на ``app.outbox`` — тоже.

    Печать раскладки идёт ЧИСЛАМИ ПРОГОНА, снятыми с базы, а не материалом: см.
    :data:`_DEAL_BY_STAGE_SQL`.
    """
    from corecrm.adapters.db.uow import Database as _Database
    from corecrm.seed import loader

    narrowed = loader.narrowed_dsn(database_url, loader.policy_role(database_url))
    previous = os.environ.get("CORECRM_DATABASE_URL")
    os.environ["CORECRM_DATABASE_URL"] = narrowed
    get_settings.cache_clear()

    async def _run() -> DealSeedReport:
        db = _Database()
        await db.open()
        try:
            return await seed_deals(
                db, dataset=dataset, tenant_id=dataset.tenant.id, announce=announce
            )
        finally:
            await db.close()

    try:
        report = asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
    finally:
        if previous is None:
            os.environ.pop("CORECRM_DATABASE_URL", None)
        else:
            os.environ["CORECRM_DATABASE_URL"] = previous
        get_settings.cache_clear()
    loader.stamp_deals(
        database_url,
        tenant_id=dataset.tenant.id,
        reference_now=dataset.reference_now,
        entered_at=report.entered_at,
        announce=announce,
    )
    announce(
        f"seed: сделок {report.deals} на {len(report.by_stage)} стадиях "
        f"({report.moves} переносов, из них агентом {report.agent_moves}) — "
        "положены командами через шину"
    )
    for position, name, count, without_amount in report.by_stage:
        tail = "" if without_amount == 0 else f", без суммы {without_amount}"
        announce(f"seed:   {position}. {name.ljust(24)} {count}{tail}")
    announce(
        "seed:   по валютам: "
        + ", ".join(
            f"{'без валюты' if code is None else code} {count}"
            for code, count in report.by_currency
        )
    )
    log.info(
        "seed.deals.done",
        tenant_id=str(dataset.tenant.id),
        pipeline_id=str(report.pipeline_id),
        deals=report.deals,
        moves=report.moves,
        agent_moves=report.agent_moves,
    )
    return report


# ---------------------------------------------------------------------------
# backup / restore — снимок установки и восстановление (план 11-19)
# ---------------------------------------------------------------------------

#: Сколько восстановление ждёт блокировки на сброс таблиц. Восстановление на
#: работающем контуре обязано отказать строкой, а не повиснуть за транзакцией
#: ``api``: процедура (``docs/RUNBOOK.md``) останавливает контур до восстановления.
_RESTORE_LOCK_TIMEOUT: Final = "10s"

#: Кусок переливки байтов тома и потока ``COPY``.
_CHUNK: Final = 1 << 20

#: Сжатие файлов данных. ``gzip`` здесь ради CRC, а не ради места: обрезанный или
#: битый файл таблицы отказывает на чтении, а не ложится в базу половиной.
_COMPRESSLEVEL: Final = 6

#: Атрибуты роли сеанса: снимок снимает тот, кто видит всё, восстановление — тот,
#: кто может погасить триггеры на заливку.
_SESSION_ROLE_SQL: Final = (
    "select rolsuper, rolbypassrls from pg_roles where rolname = current_user"
)


class _Refused(Exception):
    """Отказ подкоманды человеческой строкой. Ловится обработчиком и становится ``EX_CONFIG``."""


def _qualified(name: str) -> Any:
    """Идентификатор ``схема.таблица`` для текста запроса: цитирует сервер, не мы."""
    from psycopg import sql

    schema, _, relation = name.partition(".")
    return sql.Identifier(schema, relation)


def _copy_bytes(
    source: Path,
    target: Path,
    expected: tuple[int, str] | None = None,
    *,
    mode: int | None = None,
) -> tuple[int, str]:
    """Перелить файл через временный рядом и ``os.replace``; вернуть размер и sha256.

    С ``expected`` содержимое сверяется ДО переноса: битый файл снимка не заменяет
    целый файл тома, а отказывает.

    ``mode`` — режим файла ЯВНО, до переноса (план ``12.1-21``): перелив в том хранилища
    (``restore``) кладёт ``STORE_FILE_MODE``, а не то, что дал umask процесса. Без него
    режим — от umask: снимок ``backup`` под ``077`` так и остаётся ``0600``.
    """
    import hashlib

    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.restore-part")
    digest = hashlib.sha256()
    size = 0
    try:
        with source.open("rb") as reader, temp.open("wb") as writer:
            while chunk := reader.read(_CHUNK):
                digest.update(chunk)
                writer.write(chunk)
                size += len(chunk)
        if expected is not None and (size, digest.hexdigest()) != expected:
            raise _Refused(
                f"файл снимка {source} не совпал с описью: {size} байт, sha256"
                f" {digest.hexdigest()}, а опись обещала {expected[0]} байт и {expected[1]}"
            )
        if mode is not None:
            os.chmod(temp, mode)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return size, digest.hexdigest()


#: Живые контуры установки — по машинному имени. Надгробие (``deleted_at``) не контур: его
#: очередей нет, и строки в описи у него нет.
_LIVE_CONTOURS_SQL: Final = "select id, slug from app.tenant where deleted_at is null order by slug"

#: Роль, под которой очереди контура считает вкладка «Здоровье», — её и берёт снимок: владелец
#: обходит RLS, и «после последнего хода» агента значило бы «после хода ЛЮБОГО контура»
#: (``D-11-44``, развилка 2). ``local`` — роль живёт до конца транзакции снимка, не дольше.
_QUEUE_ROLE_SQL: Final = "set local role corecrm_app"

#: Тенант контура — тем же слотом, что у сессии вкладки (``Database.unit_of_work``). Видимость
#: — весь тенант: очереди считают работу контура, а не поддерево одного человека.
_QUEUE_CONTEXT_SQL: Final = (
    "select set_config('app.tenant_id', %s, true),"
    "       set_config('app.visibility_scope', 'tenant', true)"
)

#: Контекст снят после счёта: дальше ``COPY`` идёт владельцем, и GUC последнего контура ему не
#: нужен ни для чего.
_QUEUE_CONTEXT_CLEARED_SQL: Final = (
    "select set_config('app.tenant_id', '', true), set_config('app.visibility_scope', '', true)"
)

_QUEUES_NO_ROLE: Final = (
    "очереди контуров считаются под ролью приложения corecrm_app, а роль снимка встать в неё не"
    " может — снимок снимает владелец кластера (в поставке — сервис migrate)"
)


def _snapshot_queues(conn: Any) -> tuple[Any, ...]:
    """Очереди каждого живого контура — в транзакции снимка, до первого ``COPY``.

    **Определения — вкладки «Здоровье», не копия** (критерий 11 § Phase 12.1, ``D-11-44``):
    раздел «Очереди» (:data:`corecrm.app.queries.health.QUEUE_SOURCES`), его запросы
    (``WORK_SQL``), его параметры (``work_params``) и разбор строки (``pending_of``). Под
    ролью приложения и тенантом контура (``set local role`` владельцем-суперпользователем —
    пароль роли приложения не нужен), затем ``reset role``: дальше снимок снова владелец.

    **Момент — снимка.** ``now`` — часы базы ВНУТРИ транзакции, уже после того, как
    ``REPEATABLE READ`` взял снимок первым чтением: всё, что снимок видит, создано не позже, и
    число — работа ровно снятого момента, а не момента, когда процесс начал.
    """
    from psycopg import errors

    from corecrm.app import backup
    from corecrm.app.queries import health

    contours = conn.execute(_LIVE_CONTOURS_SQL).fetchall()
    moment = conn.execute("select clock_timestamp()").fetchone()[0]
    params = health.work_params(now=moment)
    counted = []
    for tenant_id, slug in contours:
        try:
            conn.execute(_QUEUE_ROLE_SQL)
        except errors.InsufficientPrivilege as cannot:
            raise _Refused(_QUEUES_NO_ROLE) from cannot
        conn.execute(_QUEUE_CONTEXT_SQL, (str(tenant_id),))
        pending = tuple(
            (address, health.pending_of(conn.execute(health.WORK_SQL[address], params).fetchone()))
            for _key, address in health.QUEUE_SOURCES
        )
        conn.execute("reset role")
        counted.append(
            backup.ContourQueues(tenant_id=str(tenant_id), slug=str(slug), pending=pending)
        )
    conn.execute(_QUEUE_CONTEXT_CLEARED_SQL)
    return tuple(counted)


def _snapshot_database(
    conn: Any, out: Path, subject: Any
) -> tuple[str, Any, Any, Any, tuple[Any, ...] | None]:
    """Снять данные всех таблиц схем предмета одной транзакцией ``REPEATABLE READ``.

    Роль проверяется ПЕРВЫМ чтением, и ``row_security`` выключается до первого ``COPY``: под
    ролью, подчинённой RLS, ``COPY`` отдал бы ноль строк без единой ошибки, и
    снимок выглядел бы снятым. Выключенный ``row_security`` превращает такую роль в
    громкий отказ сервера — второй механизм поверх первого.

    **Между ними — очереди контуров** (:func:`_snapshot_queues`, план ``12.1-18``): их
    считает роль приложения под RLS, и с выключенным ``row_security`` её запросы отказали бы.
    Считаются только на голове образа: определения очередей написаны для схемы головы, на базе
    другой ревизии их запрос мог бы упасть и уронить снятие целиком. Тогда пятое — ``None``, и
    опись пишется прежней формой (``corecrm-backup/1``) — её читает образ той ревизии, который
    один и восстановит снимок.

    Сверка с каталогом стоит ДО первого файла: снимок, который не взял бы таблицу
    тенанта, не начинается вовсе.

    Четвёртым возвращаются адреса байтов, на которые ссылается снимок, —
    тройки ``(вид, тенант, хэш)`` из ТОЙ ЖЕ транзакции, чтобы сверка с томом
    сравнивала снимок с томом, а не два разных момента базы
    (:data:`_REFERENCED_BYTES_SQL`, план ``12.1-07``: адрес — пара тенант и хэш).
    """
    import gzip

    from psycopg import errors, sql

    from corecrm.app import backup

    role = conn.execute(_SESSION_ROLE_SQL).fetchone()
    if role is None or not (role[0] or role[1]):
        raise _Refused(
            "снимок снимается ролью владельца (в поставке — сервис migrate): под ролью,"
            " подчинённой RLS, он вышел бы пустым и выглядел бы снятым"
        )
    try:
        found = conn.execute("select version_num from public.alembic_version").fetchone()
    except errors.UndefinedTable:
        found = None
    if found is None:
        raise _Refused("база не размечена ревизией схемы: снимать нечего")
    revision = str(found[0])
    queues = _snapshot_queues(conn) if revision == schema_head() else None
    conn.execute("select set_config('row_security', 'off', true)")

    def column(query: Any, params: Any = None) -> tuple[str, ...]:
        return tuple(str(row[0]) for row in conn.execute(query, params).fetchall())

    catalog = column(backup.ALL_TABLES_QUERY)
    gap = backup.catalog_gap(
        schemas=subject.schemas,
        catalog_tables=catalog,
        catalog_schemas=column(backup.SCHEMAS_QUERY),
        tenant_references=column(backup.TENANT_REFERENCES_QUERY),
    )
    if gap:
        raise _Refused(f"состав снимка разошёлся с каталогом базы — {gap.message()}")

    (out / backup.DATABASE_DIR).mkdir(parents=True)
    tables: list[Any] = []
    for name in backup.carried_tables(catalog, subject.schemas):
        columns = column(backup.COLUMNS_QUERY, (name,))
        statement = sql.SQL("copy {} ({}) to stdout").format(
            _qualified(name), sql.SQL(", ").join(sql.Identifier(c) for c in columns)
        )
        with (
            conn.cursor() as cursor,
            gzip.open(out / backup.table_file(name), "wb", compresslevel=_COMPRESSLEVEL) as sink,
        ):
            with cursor.copy(statement) as stream:
                for data in stream:
                    sink.write(data)
            tables.append(backup.TableCopy(name=name, columns=columns, rows=cursor.rowcount))
    sequences = []
    for name in column(backup.SEQUENCES_QUERY, (list(subject.schemas),)):
        row = conn.execute(
            sql.SQL("select last_value, is_called from {}").format(_qualified(name))
        ).fetchone()
        sequences.append(
            backup.SequenceValue(name=name, last_value=int(row[0]), is_called=bool(row[1]))
        )
    referenced = tuple(
        (str(kind), str(tenant), str(digest))
        for kind, tenant, digest in conn.execute(_REFERENCED_BYTES_SQL).fetchall()
    )
    return revision, tuple(tables), tuple(sequences), referenced, queues


#: Ссылки снимка на байты тома: ``(вид, тенант, хэш)``. Адрес байтов — ПАРА тенант
#: и хэш (план ``12.1-07``, ``storage.path_for``), поэтому ссылка несёт тенанта.
#:
#: **Три вида, и сверка «чужой том» берёт два.** Документ и файл импорта лежат в
#: томе всегда, когда есть их строка: строку заводит команда только на
#: положенных байтах. Запись звонка — НЕТ: сидовый звонок несёт адрес записи без
#: байтов (``seed/loader.py``, «БАЙТОВ ЗАПИСИ СИД НЕ КЛАДЁТ»), и контур с одними
#: звонками дал бы «ни одного из N файлов нет» — ложный отказ ``documents-foreign``.
#: Поэтому записи считаются отдельной строкой вывода (RESEARCH Q2). Запись,
#: удалённая по сроку (``recording_deleted_at``), байтов не имеет по построению —
#: она не ссылка (удалённая прежней редакцией адрес ещё хранит, отсюда предикат).
#:
#: **Записи звонка — ВСЕ дорожки** (план ``12.1-13``, ``D-12.1-16``): адрес звонка несёт
#: первую, скачиваемую; второе плечо адресуемо только строкой ``app.call_track``.
#: ``union`` сводит первую дорожку с адресом звонка в одну ссылку. Без этой ветки
#: строка вывода бэкапа занижала бы число адресов, а ``storage relayout`` — тот же
#: запрос — оставлял бы второе плечо сиротой по пути вперёд и в каталоге тенанта по
#: пути назад. Строк дорожек у удалённой записи нет: сметание снимает их вместе с байтами.
_REFERENCED_BYTES_SQL: Final = (
    "select 'document', tenant_id, content_hash from app.document"
    " union select 'import', tenant_id, content_hash from app.import_batch"
    " union select 'recording', tenant_id, recording_sha256 from app.call"
    "  where recording_sha256 is not null and recording_deleted_at is null"
    " union select 'recording', tenant_id, content_hash from app.call_track"
    " order by 1, 2, 3"
)

#: Вид ссылки, НЕ входящий в сверку «чужой том» (довод — у :data:`_REFERENCED_BYTES_SQL`).
_RECORDING_REFERENCE: Final = "recording"


def _absent_from(pairs: Any, taken: set[str]) -> list[tuple[str, str]]:
    """Пары ``(тенант, хэш)``, чьих байтов нет среди путей тома ``taken``.

    Путь — правилом адреса порта (``path_for``), а не сборкой здесь: сверка,
    собравшая путь сама, разошлась бы с хранилищем ровно в день смены раскладки.
    Файл того же хэша у ДРУГОГО тенанта или в старой раскладке (до ``12.1-07``)
    парой не является и считается отсутствующим.
    """
    from corecrm.app.documents.storage import path_for

    return [
        (tenant, digest)
        for tenant, digest in pairs
        if path_for(uuid.UUID(tenant), digest).as_posix() not in taken
    ]


def _in_old_layout(pairs: Any, taken: set[str]) -> list[tuple[str, str]]:
    """Пары, чьи байты лежат в томе по адресу раскладки до ``12.1-07`` — ``ab/cd/<хэш>``.

    ``D-12.1-14``: такой файл — байты ТОГО ЖЕ тома, ещё не перенесённые
    ``storage relayout``, а не признак чужого тома. Адрес — хвост правила адреса
    (:func:`~corecrm.app.documents.layout.legacy_path`), а не сборка здесь.
    """
    from corecrm.app.documents.layout import legacy_path

    return [(tenant, digest) for tenant, digest in pairs if legacy_path(digest) in taken]


def _old_layout_tail(old: list[tuple[str, str]]) -> str:
    """Хвост строки «нет байтов»: сколько из них лежит по-старому и каким шагом их перенести."""
    if not old:
        return ""
    return f"; из них в старой раскладке {len(old)} — выполните bin/corecrm storage relayout"


#: Итог очередей описи — строка всегда, у ``backup`` и у ``restore`` (план ``12.1-18``). Сумма —
#: по очередям: одно событие ждёт и индексацию, и агента, и даёт два.
_QUEUES_TOTAL: Final = (
    "{verb}: очереди на момент снимка — контуров {contours}, с ожидающей работой {busy},"
    " ожидающих по очередям {waiting}"
)

#: Строка контура с ненулевыми очередями: машинное имя, затем «ключ (адрес): число».
_QUEUES_OF_CONTOUR: Final = "{verb}: ждало в контуре {slug} — {items}"

#: Что значит ненулевое число — один раз, после строк контуров (``D-11-28``).
_QUEUES_MEANING: Final = (
    "{verb}: работа, чьё сообщение релей уже опубликовал, после восстановления сама не"
    " доставится (D-11-28) — docs/RUNBOOK.md, «Снятие бэкапа и восстановление», шаг 1"
)

#: Опись прежней формы: чисел нет — и это не ноль.
_QUEUES_NOT_RECORDED: Final = "restore: очереди на момент снимка не записаны (опись {form})"

#: Снимок базы не на голове образа: определения очередей образа — для другой схемы.
_QUEUES_NOT_COUNTED: Final = (
    "backup: очереди не посчитаны — определения очередей образа написаны для схемы {head}, а"
    " база на {revision}; опись записана формой {form}, её читает образ ревизии {revision}"
)


def _queue_lines(verb: str, queues: Any) -> list[str]:
    """Строки очередей описи: итог, по строке на контур с ожидающей работой, что это значит.

    Адрес очереди назван ключом компонента реестра и самим адресом; адрес, которого реестр
    этого образа не знает, — одним адресом.
    """
    from corecrm.app.queries.health import QUEUE_SOURCES

    keys = {address: key for key, address in QUEUE_SOURCES}
    busy = [contour for contour in queues if contour.waiting]
    lines = [
        _QUEUES_TOTAL.format(
            verb=verb,
            contours=len(queues),
            busy=len(busy),
            waiting=sum(contour.waiting for contour in queues),
        )
    ]
    for contour in busy:
        items = ", ".join(
            f"{keys[address]} ({address}): {count}" if address in keys else f"{address}: {count}"
            for address, count in contour.pending
            if count
        )
        lines.append(_QUEUES_OF_CONTOUR.format(verb=verb, slug=contour.slug, items=items))
    if busy:
        lines.append(_QUEUES_MEANING.format(verb=verb))
    return lines


def _snapshot_volume(root: Path, out: Path) -> Any:
    """Снять том байтов ЦЕЛИКОМ, включая ``_staging``, с размером и sha256 каждого файла."""
    from corecrm.app import backup

    files = []
    for directory, subdirectories, names in os.walk(root):
        subdirectories.sort()
        for name in sorted(names):
            source = Path(directory) / name
            if source.is_symlink() or not source.is_file():
                continue
            relative = source.relative_to(root).as_posix()
            size, digest = _copy_bytes(source, out / backup.document_file(relative))
            files.append(backup.StoredFile(path=relative, size=size, sha256=digest))
    return tuple(files)


def _cmd_backup(args: argparse.Namespace) -> int:
    """Подкоманда ``backup``: снять базу и том байтов ПО МАНИФЕСТУ, опись — последней.

    **Одна операция** (план ``11-19``): предметы снятия читаются из
    :data:`corecrm.app.backup.MANIFEST`, то есть ровно те, что видит узел. База
    снимается ДАННЫМИ — ``COPY`` каждой таблицы схем манифеста в одной транзакции
    ``REPEATABLE READ``; почему не ``pg_dump`` — докстрока манифеста. Байты
    снимаются ПОСЛЕ базы: строка документа ложится только после своих байтов, и
    каждая строка снимка находит свой файл в томе, снятом позже.

    **Окно, названное вслух.** Снимок двух хранилищ не атомарен: запись звонка,
    удалённая по сроку хранения МЕЖДУ снятием базы и тома, в снимке останется
    строкой без байтов. Поэтому процедура (``docs/RUNBOOK.md``) снимает при
    остановленных пишущих процессах.

    **Опись пишется последней** и ложится в каталог снимка: снимок без описи —
    прерванный снимок, и ``restore`` его отвергает. Роль — владелец (``rolsuper``
    или ``rolbypassrls``); прикладная роль отвергается первым чтением.

    Ревизия базы, отличная от головы образа, — НЕ отказ: снимок ДАННЫХ от образа не
    зависит, а восстановить его сможет образ с головой, равной ревизии снимка. Об
    этом печатается строка.

    **Права снимка закрыты ДО первого файла (WR-03 ревью фазы 11).** В снимке —
    переписка и почта клиентов всех контуров, ``app.app_user.password_hash``,
    ``app.session.token_hash`` и ``audit.change_log``, а ложится он на bind-mount
    хоста. С umask процесса (обычно ``022``) файлы были бы ``0644``, каталоги
    ``0755`` — снимок читал бы любой локальный пользователь машины контура, а
    ``chmod -R go-rwx`` процедуры — ручной шаг ПОСЛЕ снятия, пропуск которого
    ничем не ловится. Поэтому на время команды umask ``077`` (файлы ``0600``,
    каталоги ``0700``), а корень снимка — ``0700``; umask процесса возвращается.
    """
    previous_umask = os.umask(_SNAPSHOT_UMASK)
    try:
        return _take_snapshot(args)
    finally:
        os.umask(previous_umask)


#: umask снятия снимка: файлы ``0600``, каталоги ``0700`` (WR-03, докстрока ``_cmd_backup``).
_SNAPSHOT_UMASK: Final = 0o077


def _close_snapshot_root(out: Path) -> bool:
    """Корень снимка — ``0700`` ДО первого файла, один раз. Чужой корень — строка, а не отказ.

    Корень, созданный заранее другим пользователем (``chmod 777`` вместо ``chown``),
    сменить права не даёт. Файлы и каталоги внутри всё равно ложатся под umask
    ``077``; корень остаётся тем, что сделал оператор, и об этом печатается строка.
    """
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(out, 0o700)
    except PermissionError:
        _say(
            f"backup: права корня {out} не сужены — каталог не принадлежит пользователю"
            " образа; файлы снимка внутри закрыты umask 077 (chown вместо chmod 777)"
        )
    return True


def _take_snapshot(args: argparse.Namespace) -> int:
    """Тело ``backup`` под закрытым umask — порядок шагов в докстроке :func:`_cmd_backup`."""
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.app import backup

    out = Path(args.out)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        return _backup_refused(
            f"каталог {out} не пуст: снимок кладётся в пустой каталог, поверх чужого не"
            " пишется ни байта",
            "out-not-empty",
        )
    root = get_settings().document_store_root
    takes_volume = any(subject.kind == "volume" for subject in backup.MANIFEST)
    if takes_volume and not root.is_dir():
        return _backup_refused(
            f"корня байтов {root} нет — том documents не смонтирован, а снимок базы без"
            " байтов восстановил бы карточки без документов",
            "documents-absent",
        )
    database_url = _resolve_database_url(args.database_url)
    head = schema_head()
    taken_at = datetime.now(UTC).isoformat(timespec="seconds")

    revision: str | None = None
    tables: Any = ()
    sequences: Any = ()
    documents: Any = None
    referenced: tuple[tuple[str, str, str], ...] = ()
    queues: tuple[Any, ...] | None = None
    closed = False
    try:
        for subject in backup.MANIFEST:
            if subject.kind == "postgres":
                with psycopg.connect(psycopg_dsn(database_url)) as conn:
                    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                    conn.read_only = True
                    with conn.transaction():
                        closed = closed or _close_snapshot_root(out)
                        revision, tables, sequences, referenced, queues = _snapshot_database(
                            conn, out, subject
                        )
            elif subject.kind == "volume":
                closed = closed or _close_snapshot_root(out)
                documents = _snapshot_volume(root, out)
    except _Refused as refusal:
        return _backup_refused(str(refusal), "snapshot")
    except psycopg.OperationalError as down:
        return _backup_refused(
            _DATABASE_DOWN_BACKUP, "database-unavailable", cause=f"{type(down).__name__}: {down}"
        )
    except (psycopg.Error, OSError) as bad:
        return _backup_refused(
            _SNAPSHOT_INTERRUPTED.format(out=out) + _failed_path(bad), "failed", cause=_cause(bad)
        )
    if revision is None:
        return _backup_refused("манифест не называет базу — снимать нечего", "no-database")
    # Сверка байтов с базой: ЧУЖОЙ том (замер плана: `docker compose run -v` с голым
    # именем молча завёл пустой глобальный том) выглядит как пустой и снимается без
    # единой ошибки. Ни одного файла из тех, на которые ссылается снимок, — значит
    # смонтирован не том поставки, и это отказ. Часть файлов — потеря, случившаяся
    # раньше снимка: блокировать из-за неё каждый следующий бэкап нельзя, поэтому
    # это строка, а не отказ.
    files = [
        (tenant, digest) for kind, tenant, digest in referenced if kind != _RECORDING_REFERENCE
    ]
    recordings = [
        (tenant, digest) for kind, tenant, digest in referenced if kind == _RECORDING_REFERENCE
    ]
    missing: list[tuple[str, str]] = []
    recordings_absent: list[tuple[str, str]] = []
    old_layout: list[tuple[str, str]] = []
    recordings_old: list[tuple[str, str]] = []
    if documents is not None:
        taken = {stored.path for stored in documents}
        missing = _absent_from(files, taken)
        recordings_absent = _absent_from(recordings, taken)
        old_layout = _in_old_layout(missing, taken)
        recordings_old = _in_old_layout(recordings_absent, taken)
        # D-12.1-14: том, где файлов нет по адресу с тенантом, но они лежат по `ab/cd/<хэш>`, —
        # ТОТ том, только до переноса (`storage relayout`). «Не тот том» был бы ложным советом.
        if files and len(missing) == len(files) and old_layout:
            return _backup_refused(
                f"том байтов в раскладке до 12.1-07: {len(old_layout)} из {len(files)} файлов,"
                " на которые ссылаются app.document и app.import_batch, лежат по адресу"
                " ab/cd/<хэш> без каталога тенанта — это том поставки до переноса. Выполните"
                " bin/corecrm storage relayout и повторите снятие."
                f" Описи нет, каталог {out} — не снимок",
                "documents-old-layout",
            )
        if files and len(missing) == len(files):
            return _backup_refused(
                f"том байтов не тот: ни одного из {len(files)} файлов, на которые"
                f" ссылаются app.document и app.import_batch, в {root} нет по адресу"
                " <тенант>/ab/cd/<хэш> — смонтирован не том поставки."
                f" Описи нет, каталог {out} — не снимок",
                "documents-foreign",
            )

    inventory = backup.Inventory(
        taken_at=taken_at,
        schema_revision=revision,
        app_version=corecrm.__version__,
        schemas=backup.DATABASE.schemas,
        tables=tables,
        sequences=sequences,
        documents=documents,
        declared_absent=tuple((entry.name, entry.reason) for entry in backup.DECLARED_ABSENT),
        queues=queues,
    )
    part = out / f"{backup.INVENTORY_NAME}.part"
    part.write_text(inventory.to_json(), encoding="utf-8")
    os.replace(part, out / backup.INVENTORY_NAME)

    rows = sum(table.rows for table in tables)
    _say(
        f"backup: база снята — ревизия {revision}, таблиц {len(tables)}, строк {rows},"
        f" последовательностей {len(sequences)}"
    )
    if revision != head:
        _say(
            f"backup: ревизия базы {revision}, а образ рассчитан на {head} — восстановить"
            f" снимок сможет только образ с головой {revision}"
        )
    if queues is None:
        _say(
            _QUEUES_NOT_COUNTED.format(
                head=head, revision=revision, form=backup.INVENTORY_FORMAT_BEFORE_QUEUES
            )
        )
    else:
        for line in _queue_lines("backup", queues):
            _say(line)
    if documents is None:
        _say("backup: том байтов НЕ снят — манифест его не называет")
    else:
        size = sum(stored.size for stored in documents)
        _say(f"backup: том байтов снят — файлов {len(documents)}, байт {size} ({root})")
        if missing:
            _say(
                f"backup: ВНИМАНИЕ — у {len(missing)} из {len(files)} файлов документов и"
                " импорта базы нет байтов в томе: восстановление вернёт их строки без"
                f" файлов (например {[f'{tenant}/{digest}' for tenant, digest in missing[:3]]})"
                + _old_layout_tail(old_layout)
            )
        _say(
            f"backup: записи звонков — адресов в базе {len(recordings)}, байты в томе у"
            f" {len(recordings) - len(recordings_absent)}; в сверку «чужой том» не входят:"
            " сидовый звонок несёт адрес записи без байтов" + _old_layout_tail(recordings_old)
        )
    for entry in backup.DECLARED_ABSENT:
        _say(f"backup: НЕ снято, объявлено манифестом: {entry.name} — {entry.what}")
    _say(f"backup: опись {out / backup.INVENTORY_NAME} — снимок завершён")
    log.info(
        "backup.done",
        schema_version=revision,
        tables=len(tables),
        rows=rows,
        files=None if documents is None else len(documents),
        queues_waiting=None if queues is None else sum(c.waiting for c in queues),
    )
    return 0


def _backup_refused(line: str, reason: str, *, cause: str | None = None) -> int:
    """Строка отказа ``backup`` на экран; код причины и (если есть) текст исключения — в журнал."""
    _say_err(f"backup: {line}")
    log.warning("backup.refused", reason=reason, **({} if cause is None else {"cause": cause}))
    return _EX_CONFIG


def _restore_documents(source: Path, root: Path, documents: Iterable[Any]) -> int:
    """Перелить байты описи из снимка ``source`` в том ``root``; вернуть число файлов.

    Каждый файл сверяется с описью ДО переноса (:func:`_copy_bytes` с ``expected``): битый файл
    снимка не заменяет целый файл тома, а отказывает. Байты — первыми, база — второй (порядок —
    в докстроке :func:`_cmd_restore`).

    **Режимы — хранилища, явно** (критерий 9 § Phase 12.1, Pitfall 3, план ``12.1-21``): файл
    ``STORE_FILE_MODE``, каталоги пути ``STORE_DIR_MODE``. Файлы снимка лежат ``0600`` (``backup``
    идёт под umask ``077``), а читает том воркер с другим uid: перелив, однажды пошедший под тем
    же umask, положил бы байты, которые воркер не откроет.
    """
    from corecrm.adapters.file_store import STORE_FILE_MODE, ensure_directories
    from corecrm.app import backup

    files = 0
    for stored in documents:
        target = root / stored.path
        ensure_directories(target.parent)
        _copy_bytes(
            source / backup.document_file(stored.path),
            target,
            expected=(stored.size, stored.sha256),
            mode=STORE_FILE_MODE,
        )
        files += 1
    return files


def _restore_database(conn: Any, source: Path, inventory: Any) -> tuple[int, int, tuple[str, ...]]:
    """Сделать базу РАВНОЙ снимку: сбросить все таблицы схем снимка и залить его данные.

    Сбрасывается ВСЁ в схемах снимка, кроме таблицы ревизии, а не только то, что
    снимок взял: таблица, которой в снимке нет, после восстановления пуста — так же,
    как на новой машине. Это говорится строкой, а не прячется: в снимке нашего
    манифеста таких таблиц нет, и строка появляется только у снимка, снятого другим
    манифестом.

    ``session_replication_role = replica`` гасит триггеры аудита, append-only и
    внешних ключей на время заливки: образы в ``audit.change_log`` от
    восстановления были бы событием, которого никто не совершал, а порядок таблиц
    по ключам не важен. Это право суперпользователя; в поставке им является
    владелец кластера (сервис ``migrate``). Всё — одной транзакцией: половина
    восстановленной базы хуже целой, потому что выглядит рабочей.
    """
    import gzip

    from psycopg import sql

    from corecrm.app import backup

    role = conn.execute(_SESSION_ROLE_SQL).fetchone()
    if role is None or not role[0]:
        raise _Refused(
            "восстановление гасит триггеры на время заливки (session_replication_role),"
            " а это право суперпользователя: в поставке им является владелец кластера"
            " (сервис migrate)"
        )
    conn.execute(
        "select set_config('session_replication_role', 'replica', true),"
        "       set_config('lock_timeout', %s, true)",
        (_RESTORE_LOCK_TIMEOUT,),
    )

    def column(query: Any, params: Any = None) -> tuple[str, ...]:
        return tuple(str(row[0]) for row in conn.execute(query, params).fetchall())

    present = column(backup.ALL_TABLES_QUERY)
    reset = [
        name
        for name in present
        if name.split(".", 1)[0] in inventory.schemas and name != backup.REVISION_TABLE
    ]
    stray = sorted({table.name for table in inventory.tables} - set(reset))
    if stray:
        raise _Refused(f"в базе нет таблиц, которые есть в снимке: {', '.join(stray)}")
    for table in inventory.tables:
        columns = column(backup.COLUMNS_QUERY, (table.name,))
        if set(columns) != set(table.columns):
            raise _Refused(
                f"колонки {table.name} в базе и в снимке разошлись при одной ревизии:"
                f" лишние в базе {sorted(set(columns) - set(table.columns))}, лишние в"
                f" снимке {sorted(set(table.columns) - set(columns))}"
            )

    conn.execute(
        sql.SQL("truncate {}").format(sql.SQL(", ").join(_qualified(name) for name in reset))
    )
    rows = 0
    for table in inventory.tables:
        statement = sql.SQL("copy {} ({}) from stdin").format(
            _qualified(table.name), sql.SQL(", ").join(sql.Identifier(c) for c in table.columns)
        )
        with conn.cursor() as cursor:
            with (
                gzip.open(source / backup.table_file(table.name), "rb") as reader,
                cursor.copy(statement) as stream,
            ):
                while chunk := reader.read(_CHUNK):
                    stream.write(chunk)
            if cursor.rowcount != table.rows:
                raise _Refused(
                    f"в {table.name} легло {cursor.rowcount} строк, а опись обещала"
                    f" {table.rows}: снимок повреждён, транзакция откачена"
                )
        rows += table.rows
    sequences = set(column(backup.SEQUENCES_QUERY, (list(inventory.schemas),)))
    for value in inventory.sequences:
        if value.name in sequences:
            conn.execute(
                "select setval(%s::regclass, %s, %s)",
                (value.name, value.last_value, value.is_called),
            )
    empty = tuple(sorted(set(reset) - {table.name for table in inventory.tables}))
    return len(inventory.tables), rows, empty


def _cmd_restore(args: argparse.Namespace) -> int:
    """Подкоманда ``restore``: проверить опись и восстановить по ней базу и том байтов.

    **Отказы — до первой записи и объявленным кодом** (``EX_CONFIG``), а не
    исключением драйвера: описи нет (прерванный снимок или не тот каталог); опись не
    той формы или с путём за корень тома; ревизия снимка не голова образа; файла,
    названного описью, в снимке нет; база стоит на другой ревизии. Восстановление
    снимка, снятого на другой схеме, — это не ошибка драйвера, а состояние, которое
    администратор обязан понять с первой строки.

    **Пустая база размечается образом** (``alembic upgrade head``): на новой машине
    восстановление — одна команда. База с данными на чужой ревизии НЕ мигрируется
    молча — это отказ.

    **Байты — первыми, база — второй.** Перелив байтов аддитивен: файл ложится по
    адресу из хэша, и лишний файл в томе — безвредная сирота, а не порча. Байты,
    положенные после снимка, восстановление НЕ удаляет: корень тома — настройка
    процесса, и удаление «всего, чего нет в описи» по ошибочному корню было бы
    уборкой чужого каталога. База — одной транзакцией; отказ откатывает её целиком.

    **Раскладка — последней** (план ``12.1-08``): после заливки базы тот же перенос, что
    ``storage relayout``, приводит восстановленные байты к раскладке по тенантам по ссылкам
    восстановленной базы. Снимок, снятый на голове образа, приходит в текущую раскладку, какой
    бы она ни была в томе при снятии; том, уже лежащий по тенантам, переносу ничего не даёт.
    Отказ переноса — строкой и кодом 78 ПОСЛЕ восстановления: база и байты на месте, а
    повтор ``storage relayout`` доделывает начатое.
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.app import backup
    from corecrm.app.documents.storage import DocumentStoreUnavailable

    source = Path(args.from_dir)
    # Нечитаемый корень — ДО поиска описи: `is_file()` глотает отказ ОС, и снимок с
    # другой машины читался бы как прерванный (WR-207 ревью фазы 11).
    if source.is_dir() and not os.access(source, os.R_OK | os.X_OK):
        return _restore_refused(_snapshot_unreadable(source), "unreadable")
    described = source / backup.INVENTORY_NAME
    if not described.is_file():
        return _restore_refused(
            f"описи нет: {described}. Снимок без описи — прерванный снимок либо не тот"
            " каталог, и восстановление по догадке не выполняется",
            "no-inventory",
        )
    try:
        inventory = backup.Inventory.from_json(described.read_text(encoding="utf-8"))
    except PermissionError:
        return _restore_refused(_snapshot_unreadable(source), "unreadable")
    except backup.InventoryError as bad:
        # Строка ``InventoryError`` — продукта (``backup.Inventory.from_json``), текст
        # ``json`` и ключа — у её причины, в журнал (``D-12.1-04``).
        return _restore_refused(
            f"опись {described} не принята: {bad}", "bad-inventory", cause=_cause(bad)
        )
    head = schema_head()
    refusal = backup.revision_refusal(inventory.schema_revision, head)
    if refusal is not None:
        return _restore_refused(refusal, "revision")
    named = [backup.table_file(table.name) for table in inventory.tables] + [
        backup.document_file(stored.path) for stored in inventory.documents or ()
    ]
    lost = [name for name in named if not (source / name).is_file()]
    if lost:
        return _restore_refused(
            f"в снимке нет {len(lost)} файлов, названных описью, например {lost[:3]}",
            "files-missing",
        )
    root = get_settings().document_store_root
    if inventory.documents is not None and not root.is_dir():
        return _restore_refused(
            f"корня байтов {root} нет — том documents не смонтирован", "documents-absent"
        )

    database_url = _resolve_database_url(args.database_url)
    try:
        target = schema_revision(database_url)
    except sa.exc.OperationalError as down:
        return _restore_refused(
            _DATABASE_DOWN_RESTORE,
            "database-unavailable",
            cause=f"{type(down.orig).__name__}: {down.orig}",
        )
    if target is None:
        _say(f"restore: база пуста — схема размечается образом до {head}")
        command.upgrade(_alembic_config(database_url), "head")
    elif target != head:
        return _restore_refused(
            f"база стоит на ревизии {target}, а снимок и образ — на {head}: данные в схему"
            " другой ревизии не заливаются. Приведите базу образом (corecrm migrate)"
            " либо восстанавливайте в пустую",
            "target-revision",
        )

    files = 0
    try:
        files = _restore_documents(source, root, inventory.documents or ())
        with psycopg.connect(psycopg_dsn(database_url)) as conn, conn.transaction():
            tables, rows, empty = _restore_database(conn, source, inventory)
    except _Refused as refused:
        return _restore_refused(str(refused), "restore")
    except psycopg.errors.LockNotAvailable:
        return _restore_refused(
            f"таблицы заняты работающим контуром (ожидание {_RESTORE_LOCK_TIMEOUT}):"
            " остановите контур — bin/corecrm down — и повторите",
            "locked",
        )
    except (psycopg.Error, OSError, EOFError) as bad:
        return _restore_refused(_RESTORE_FAILED + _failed_path(bad), "failed", cause=_cause(bad))

    _say(
        f"restore: база восстановлена — ревизия {inventory.schema_revision}, таблиц {tables},"
        f" строк {rows}, последовательностей {len(inventory.sequences)}"
    )
    if inventory.queues is None:
        _say(_QUEUES_NOT_RECORDED.format(form=backup.INVENTORY_FORMAT_BEFORE_QUEUES))
    else:
        for line in _queue_lines("restore", inventory.queues):
            _say(line)
    if empty:
        _say(f"restore: пустыми (в снимке их нет): {', '.join(empty)}")
    if inventory.documents is None:
        _say("restore: том байтов в снимке НЕ снят — байты не восстанавливались")
    else:
        _say(f"restore: том байтов восстановлен — файлов {files} ({root})")
        # Перенос раскладки — ПОСЛЕ заливки базы (план 12.1-08, поправка 4 исследования):
        # ссылки читаются из восстановленной базы, и снимок любой раскладки, снятый на голове
        # образа, приходит в текущую. Тот же идемпотентный глагол, что шаг обновления.
        try:
            moved = _relayout_volume(root, _storage_references(database_url), to="tenant")
        except (_Refused, psycopg.Error, OSError, DocumentStoreUnavailable) as bad:
            return _restore_refused(
                _RESTORE_RELAYOUT_INTERRUPTED,
                "relayout",
                cause=f"{type(bad).__name__}: {bad}",
            )
        for line in _relayout_lines(
            "restore: перенос раскладки по тенантам",
            moved,
            getattr(args, "run_journal_shown", None),
        ):
            _say(line)
        _log_relayout(moved)
    for name, _reason in inventory.declared_absent:
        _say(f"restore: не входило в снимок (объявлено): {name}")
    log.info(
        "restore.done",
        schema_version=inventory.schema_revision,
        tables=tables,
        rows=rows,
        files=files,
        empty=list(empty),
        queues_waiting=(
            None if inventory.queues is None else sum(c.waiting for c in inventory.queues)
        ),
    )
    return 0


#: Пользователь образа (``deploy/Dockerfile.backend``, ``useradd --uid``): под ним
#: работают ``backup`` и ``restore``, и ему принадлежит снимок. Число нужно строке
#: отказа: команду ``chown`` оператор набирает на хосте, где имени ``corecrm`` нет.
_IMAGE_UID: Final = 10001


def _snapshot_unreadable(source: Path) -> str:
    """Отказ «снимок не читается» — с причиной и лекарством (WR-207 ревью фазы 11).

    Снимок закрыт правами ``0600``/``0700`` (WR-03), а копия, принесённая с другой
    машины, принадлежит не пользователю образа: корень его не пускает.

    Лекарство — одноразовый контейнер от root, а не голый ``chown`` на хосте (IN-302
    ревью фазы 11, итерация 3): тот требует root у оператора, а на rootless Docker кладёт
    хосту uid ``10001``, который в контейнере не ``10001`` (subuid), и отказ повторится.
    Образ и группу строка не называет — они живут в RUNBOOK рядом с тем же приёмом для
    тома ``documents``, и второй дом тега образа разошёлся бы с ``compose.yaml`` молча.
    """
    return (
        f"снимок {source} не читается пользователем образа (uid {_IMAGE_UID}): файлы снимка"
        f" закрыты правами 0600/0700, а владелец копии другой. Отдайте снимок одноразовым"
        f" контейнером от root — docker run --rm --user root -v <каталог снимка>:/s <образ>"
        f" chown -R {_IMAGE_UID}:<группа> /s — и повторите: docs/RUNBOOK.md, «Процедура"
        f" восстановления», «Снимок, принесённый с другой машины». Голый chown на хосте"
        f" требует root, а на rootless Docker даёт не тот uid"
    )


#: Заливка оборвалась (``D-12.1-04``): текст драйвера, ОС или ``gzip`` — в журнал.
_RESTORE_FAILED: Final = (
    "восстановление отвергнуто, транзакция базы откачена — причина в журнале запуска"
)


def _failed_path(failure: BaseException) -> str:
    """Хвост строки отказа с путём файла, если отказала ФС и путь известен; иначе пусто."""
    from corecrm.app.operator_text import echoed

    path = getattr(failure, "filename", None) if isinstance(failure, OSError) else None
    return "" if not path else _FAILED_PATH.format(path=echoed(str(path)))


def _restore_refused(line: str, reason: str, *, cause: str | None = None) -> int:
    """Строка отказа ``restore`` на экран; код причины и (если есть) текст исключения — в журнал."""
    _say_err(f"restore: {line}")
    log.warning("restore.refused", reason=reason, **({} if cause is None else {"cause": cause}))
    return _EX_CONFIG


# ---------------------------------------------------------------------------
# storage relayout — перенос раскладки тома байтов (критерий 6 § Phase 12.1, план 12.1-08)
# ---------------------------------------------------------------------------

#: Префикс временного имени переноса в ``_staging``. Имя выводится из ЦЕЛИ: прерванный проход
#: оставляет его, и повтор убирает его первым шагом, а не копит.
_RELAYOUT_TEMP: Final = "relayout-"

#: ``link`` отказал этими кодами — жёсткой ссылки файловая система не даёт (другое устройство —
#: ``EXDEV``; ФС без ссылок — ``EPERM``): байты переносятся копией со сверкой sha256.
_LINK_REFUSED: Final = frozenset({errno.EXDEV, errno.EPERM})

#: Раскладка словами — для строк вывода.
_LAYOUT_WORDS: Final = {
    "tenant": "раскладка по тенантам",
    "hash": "раскладка до 12.1-07 (ab/cd/<хэш>)",
}

_DATABASE_DOWN_RELAYOUT: Final = (
    "база недоступна — ссылки не прочитаны, перенос не начат, подробности в журнале процесса"
)

_RELAYOUT_NOT_OWNER: Final = (
    "перенос читает ссылки всех контуров ролью владельца (в поставке — сервис migrate): под"
    " ролью, подчинённой RLS, ссылок вышло бы ноль, и каждый файл тома был бы назван сиротой"
)

_RELAYOUT_NO_REFERENCES: Final = (
    "ссылки базы не прочитаны — схема не та, что у образа? Приведите базу образом"
    " (corecrm migrate); перенос не начат, подробности в журнале процесса"
)

_RELAYOUT_BAD_REFERENCE: Final = (
    "в базе ссылка на байты с хэшем не той формы — перенос не начат, подробности в журнале процесса"
)

_RELAYOUT_INTERRUPTED: Final = (
    "перенос прерван отказом файловой системы — подробности в журнале процесса. Повтор доделает"
    " начатое: источник снимается только после того, как цель встала"
)

_RESTORE_RELAYOUT_INTERRUPTED: Final = (
    "база и байты восстановлены, но перенос раскладки прерван — подробности в журнале процесса."
    " Выполните bin/corecrm storage relayout: повтор доделает начатое"
)


@dataclass(frozen=True, slots=True)
class _Relayout:
    """Числа одного прохода переноса — их печатает глагол; перечень сирот — только в журнал."""

    to: str
    references: int
    linked: int
    copied: int
    already: int
    missing: int
    unlinked: int
    pruned: int
    orphans: tuple[str, ...]


def _volume_listing(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Файлы и каталоги тома — относительными путями, без ``_staging`` и символьных ссылок.

    ``_staging`` — мусор загрузок (``D-08-05``), а не раскладка: правило его не трогает, и
    обходить его незачем. Символьная ссылка файлом не считается (как у снятия бэкапа): на
    месте цели правило поставит настоящий файл.
    """
    from corecrm.adapters.file_store import STAGING_DIRNAME

    files: set[str] = set()
    directories: set[str] = set()
    for directory, subdirectories, names in os.walk(root):
        here = Path(directory)
        if here == root:
            subdirectories[:] = [name for name in subdirectories if name != STAGING_DIRNAME]
        subdirectories.sort()
        for name in subdirectories:
            if not (here / name).is_symlink():
                directories.add((here / name).relative_to(root).as_posix())
        for name in names:
            path = here / name
            if not path.is_symlink() and path.is_file():
                files.add(path.relative_to(root).as_posix())
    return frozenset(files), frozenset(directories)


def _place(root: Path, source: str, target: str) -> bool:
    """Поставить ``target`` из ``source``: ``os.link`` во временное имя и ``os.replace``.

    Возвращает ``True``, если байты легли КОПИЕЙ: жёсткую ссылку файловая система не дала.
    Копия сверяется с хэшем ДО ``os.replace`` (имя файла и есть sha256 его содержимого), и
    битый источник отказывает, не став файлом тенанта. Источник шаг не трогает никогда — его
    снимает отдельный шаг правила, после всех размещений.
    """
    import hashlib

    from corecrm.adapters.file_store import STAGING_DIRNAME, STORE_FILE_MODE, ensure_directories

    digest = PurePosixPath(target).name
    staging = root / STAGING_DIRNAME
    staging.mkdir(exist_ok=True)
    # Каталоги пути и режим копии — режимами хранилища, явно (план 12.1-21): читает воркер с
    # другим uid. Жёсткая ссылка режим источника сохраняет — его открывает сервис `volumes`.
    ensure_directories((root / target).parent)
    temp = staging / (_RELAYOUT_TEMP + target.replace("/", "-"))
    temp.unlink(missing_ok=True)
    copied = False
    try:
        try:
            os.link(root / source, temp)
        except OSError as refused:
            if refused.errno not in _LINK_REFUSED:
                raise
            copied = True
            sha = hashlib.sha256()
            with (root / source).open("rb") as reader, temp.open("wb") as writer:
                while chunk := reader.read(_CHUNK):
                    sha.update(chunk)
                    writer.write(chunk)
            if sha.hexdigest() != digest:
                raise _Refused(
                    f"файл {source} не совпал со своим хэшем: sha256 содержимого"
                    f" {sha.hexdigest()} — перенос остановлен, источник не тронут"
                ) from None
            os.chmod(temp, STORE_FILE_MODE)
        os.replace(temp, root / target)
    finally:
        temp.unlink(missing_ok=True)
    return copied


def _relayout_volume(root: Path, references: Any, *, to: Any) -> _Relayout:
    """Исполнить план :func:`~corecrm.app.documents.layout.plan_relayout` на томе ``root``.

    План строится по тому, что ЛЕЖИТ, а не по памяти о прошлом проходе: обрыв на любом шаге и
    повтор сходятся к тому же тому (узел обрыва на каждом изменении ФС). Шаги идут полосами
    правила — размещения, снятия источников, пустые ступени; ступень, которую не дали снять
    (появился файл), остаётся.
    """
    from corecrm.app.documents.layout import Link, Missing, Prune, Skip, Unlink, plan_relayout

    pairs = frozenset(references)
    files, directories = _volume_listing(root)
    plan = plan_relayout(pairs, files, to=to, directories=directories)
    copied = 0
    pruned = 0
    for step in plan.steps:
        if isinstance(step, Link):
            copied += _place(root, step.source, step.target)
        elif isinstance(step, Unlink):
            (root / step.source).unlink(missing_ok=True)
        elif isinstance(step, Prune):
            # В счёт — снятая ступень, а не задуманная: держит её то, чего правило не видит.
            try:
                (root / step.directory).rmdir()
            except OSError:
                continue
            pruned += 1
    return _Relayout(
        to=str(to),
        references=len(pairs),
        linked=len(plan.of(Link)),
        copied=copied,
        already=len(plan.of(Skip)),
        missing=len(plan.of(Missing)),
        unlinked=len(plan.of(Unlink)),
        pruned=pruned,
        orphans=plan.orphans,
    )


def _storage_references(database_url: str) -> frozenset[tuple[uuid.UUID, str]]:
    """Ссылки базы на байты ``(тенант, хэш)`` — все контуры, ролью владельца, одним чтением.

    Запрос — тот же, что у бэкапа (:data:`_REFERENCED_BYTES_SQL`: документы, импорт, записи
    звонков без снятых по сроку): второй список источников разошёлся бы с первым в день, когда
    у байтов появится четвёртый вид (дорожки записи, ``D-12.1-16``). Роль проверяется первым
    чтением: под RLS ссылок вышло бы ноль, и это не «сирот много», а не та роль.
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn

    with psycopg.connect(psycopg_dsn(database_url)) as conn:
        conn.read_only = True
        with conn.transaction():
            role = conn.execute(_SESSION_ROLE_SQL).fetchone()
            if role is None or not (role[0] or role[1]):
                raise _Refused(_RELAYOUT_NOT_OWNER)
            conn.execute("select set_config('row_security', 'off', true)")
            rows = conn.execute(_REFERENCED_BYTES_SQL).fetchall()
    return frozenset((uuid.UUID(str(tenant)), str(digest)) for _kind, tenant, digest in rows)


def _relayout_lines(head: str, report: _Relayout, journal: str | None) -> list[str]:
    """Строки вывода переноса — числа, не перечни (перечень сирот — событие журнала)."""
    lines = [
        f"{head} — ссылок в базе {report.references}: перенесено {report.linked} (из них"
        f" копией {report.copied}), уже на месте {report.already}, не было и раньше"
        f" {report.missing}",
        f"{head} — снято источников {report.unlinked}, пустых ступеней {report.pruned}",
    ]
    if report.missing:
        lines.append(
            f"{head} — не было и раньше: адрес в базе есть, байтов нет ни в одной раскладке"
            " (сидовый звонок несёт адрес записи без байтов)"
        )
    orphans = f"{head} — сирот {len(report.orphans)}"
    if report.orphans:
        where = f"журнала запуска {journal}" if journal else "журнала процесса"
        orphans += (
            ": файлы без ссылки в базе не удалены (D-08-05), перечень — событие"
            f" storage.relayout.orphans {where}"
        )
    lines.append(orphans)
    return lines


def _log_relayout(report: _Relayout) -> None:
    """Журнал прохода: числа и, отдельным событием, перечень сирот."""
    log.info(
        "storage.relayout.done",
        to=report.to,
        references=report.references,
        linked=report.linked,
        copied=report.copied,
        already=report.already,
        missing=report.missing,
        unlinked=report.unlinked,
        pruned=report.pruned,
        orphans=len(report.orphans),
    )
    if report.orphans:
        log.info("storage.relayout.orphans", to=report.to, paths=list(report.orphans))


def _cmd_storage_relayout(args: argparse.Namespace) -> int:
    """Подкоманда ``storage relayout [--to tenant|hash]``: перенести лежащие файлы тома байтов.

    **Шаг процедуры обновления** (``docs/RUNBOOK.md`` «Обновление версии и откат») между
    ``migrate`` и ``up``: файлы раскладки до ``12.1-07`` (``ab/cd/<хэш>``) встают под каталог
    своего тенанта. С ``--to hash`` — **шаг отката** ДО ``downgrade``, образом выпуска, который
    откатывают: копии тенантов одного хэша сливаются в один файл, и прежний образ находит байты
    там, где их ищет. ``restore`` зовёт тот же перенос сам.

    **Идемпотентен и возобновляем.** План строится по тому, что лежит (правило —
    :mod:`corecrm.app.documents.layout`); источник снимается последним — убийство на любом шаге
    и повтор сходятся. Сироты (файлы без ссылки) называются числом, перечень — в журнал;
    удаляет их не этот глагол (``D-08-05``).

    **Роль — владелец** (сервис ``migrate``): ссылки всех контуров разом, ``row_security off``;
    роль под RLS отвергнута первым чтением. Отказы — строкой и кодом 78 (``EX_CONFIG``).
    """
    import psycopg

    from corecrm.app.documents.storage import DocumentStoreUnavailable

    root = get_settings().document_store_root
    if not root.is_dir():
        return _relayout_refused(
            f"корня байтов {root} нет — том documents не смонтирован, переносить нечего",
            "documents-absent",
        )
    database_url = _resolve_database_url(args.database_url)
    try:
        references = _storage_references(database_url)
    except _Refused as refused:
        return _relayout_refused(str(refused), "not-owner")
    except psycopg.OperationalError as down:
        return _relayout_refused(
            _DATABASE_DOWN_RELAYOUT, "database-unavailable", cause=f"{type(down).__name__}: {down}"
        )
    except psycopg.Error as bad:
        return _relayout_refused(
            _RELAYOUT_NO_REFERENCES, "references", cause=f"{type(bad).__name__}: {bad}"
        )
    try:
        report = _relayout_volume(root, references, to=args.to)
    except _Refused as refused:
        return _relayout_refused(str(refused), "copy-mismatch")
    except DocumentStoreUnavailable as bad:
        return _relayout_refused(
            _RELAYOUT_BAD_REFERENCE, "bad-reference", cause=f"{type(bad).__name__}: {bad}"
        )
    except OSError as bad:
        return _relayout_refused(
            _RELAYOUT_INTERRUPTED, "failed", cause=f"{type(bad).__name__}: {bad}"
        )
    head = f"storage relayout: {_LAYOUT_WORDS[report.to]}"
    for line in _relayout_lines(head, report, getattr(args, "run_journal_shown", None)):
        _say(line)
    _log_relayout(report)
    return 0


def _relayout_refused(line: str, reason: str, *, cause: str | None = None) -> int:
    """Строка отказа переноса на экран; код причины и текст исключения — в журнал."""
    _say_err(f"storage relayout: {line}")
    log.warning(
        "storage.relayout.refused", reason=reason, **({} if cause is None else {"cause": cause})
    )
    return _EX_CONFIG


#: Отказ ``weights``: манифест не прочитан. Недостача весов отказом НЕ является — отказ значит
#: «проверять не с чем», и множества пропуска тогда нет вовсе (``up`` останавливается).
_WEIGHTS_NO_MANIFEST: Final = "{verb}: манифест весов не прочитан — {cause}"

#: Код ``weights verify`` при несовпадении: веса не те. 78 (``EX_CONFIG``) — «проверять не с чем».
_EX_WEIGHTS_MISMATCH: Final = 1


def _weights_manifest(args: argparse.Namespace, verb: str) -> weights.Manifest | None:
    """Манифест весов из профиля железа (``--profile``, иначе тот же путь, что у гейта железа)."""
    path = Path(args.profile) if args.profile else preflight.hardware_profile_path()
    try:
        return weights.load_manifest(path)
    except weights.ManifestError as bad:
        _say_err(_WEIGHTS_NO_MANIFEST.format(verb=verb, cause=bad))
        log.warning("weights.manifest.unreadable", command=verb, path=str(path), cause=str(bad))
        return None


def _cmd_weights_check(args: argparse.Namespace) -> int:
    """Подкоманда ``weights check``: какие файлы весов отсутствуют и кто без них не поднимется.

    Смотрит наличие и размер — миллисекунды, поэтому её зовёт ``bin/corecrm up`` перед каждым
    подъёмом (одноразовый сервис ``weights`` с каталогом весов на чтение). Строка на файл, итог и
    ПОСЛЕДНЕЙ — множество пропуска ``skip: <сервисы>`` (ASCII): обёртка поднимает всё, кроме него.
    Недостача весов — код 0: это состояние машины, а не отказ установки. Код 78 — манифест не
    прочитан, и тогда строки ``skip:`` нет вовсе.
    """
    manifest = _weights_manifest(args, "weights check")
    if manifest is None:
        return _EX_CONFIG
    found = weights.missing(Path(args.models_dir), manifest)
    for line in weights.check_lines(found, manifest):
        _say(line)
    log.info(
        "weights.checked",
        missing=[item.file.path for item in found],
        skip=list(weights.skip_set(found, manifest)),
    )
    return 0


def _cmd_weights_verify(args: argparse.Namespace) -> int:
    """Подкоманда ``weights verify``: sha256 каждого файла манифеста — шаг установки весов.

    Десятки секунд на 6 ГБ GGUF, поэтому не на старте и не в ``up`` (``D-09-13``): установщик
    кладёт веса и зовёт ``bin/corecrm weights verify``; код 0 — те самые файлы. Несовпадение или
    отсутствие — строка с путём и код 1; манифест не прочитан — код 78.
    """
    manifest = _weights_manifest(args, "weights verify")
    if manifest is None:
        return _EX_CONFIG
    _say(weights.verify_start_line(manifest))
    found = weights.verify(Path(args.models_dir), manifest)
    for line in weights.verify_lines(found, manifest):
        (_say_err if found else _say)(line)
    log.info("weights.verified", mismatched=[item.file.path for item in found])
    return _EX_WEIGHTS_MISMATCH if found else 0


# ------------------------------------------------------------------------ mcp
#
# Поверхность для ВНЕШНИХ агентов (Model Context Protocol) и ключи к ней. Процесс отдельный от
# API: контур, которому внешние агенты не нужны, его не поднимает, и порта у него нет.

#: Срок ключа по умолчанию и его потолок, дней. Бессрочного ключа не бывает: забытый ключ
#: внешнего сервиса обязан кончиться сам.
MCP_KEY_DAYS: Final = 90
MCP_KEY_DAYS_MAX: Final = 365

MCP_EXTRA_MISSING: Final = (
    "mcp serve: пакет mcp не установлен — поставьте экстру: uv sync --extra mcp"
)

_MCP_USER_SQL: Final = (
    "select u.id, u.is_active, u.password_hash is not null"
    "  from app.app_user as u"
    " where u.tenant_id = %s and lower(u.email) = lower(%s)"
)
_MCP_ISSUE_SQL: Final = (
    "insert into app.mcp_token (id, tenant_id, user_id, name, token_hash, expires_at)"
    " values (%s, %s, %s, %s, %s, now() + make_interval(days => %s))"
    " returning expires_at"
)
_MCP_LIST_SQL: Final = (
    "select k.id, t.slug, u.email, k.name, k.expires_at, k.last_used_at,"
    "       case when k.revoked_at is not null then 'отозван'"
    "            when k.expires_at <= now() then 'истёк' else 'действует' end"
    "  from app.mcp_token as k"
    "  join app.tenant as t on t.id = k.tenant_id"
    "  join app.app_user as u on u.tenant_id = k.tenant_id and u.id = k.user_id"
    " where t.deleted_at is null and (%s::uuid is null or k.tenant_id = %s::uuid)"
    " order by t.slug, u.email, k.created_at"
)
_MCP_REVOKE_SQL: Final = (
    "update app.mcp_token set revoked_at = now()"
    " where id = %s and revoked_at is null returning name"
)


def _cmd_mcp_serve(args: argparse.Namespace) -> int:
    """Поднять поверхность MCP ролью приложения: те же политики видимости, что у API."""
    try:
        from corecrm.api.mcp_server import create_mcp_app
    except ModuleNotFoundError as absent:
        if absent.name != "mcp":
            raise
        _say_err(MCP_EXTRA_MISSING)
        return _EX_CONFIG
    import uvicorn

    from corecrm.api import deps
    from corecrm.logging import configure_logging

    if not get_settings().database_url.strip():
        _say_err("mcp serve: CORECRM_DATABASE_URL не задан — отвечать агенту не по чему")
        return _EX_CONFIG

    # ДО сборки: SDK ставит на корень stdlib свой обработчик, если корень пуст, и журнал процесса
    # перестал бы быть построчным JSON. Строк доступа uvicorn нет: вызов уже пишет `mcp.call`.
    configure_logging(libraries=True, force=True)
    application = create_mcp_app(public_url=args.public_url, allowed_hosts=args.allowed_host)
    server = uvicorn.Server(
        uvicorn.Config(
            application, host=args.host, port=args.port, log_config=None, access_log=False
        )
    )

    async def run() -> None:
        await deps.open_database()
        try:
            await server.serve()
        finally:
            await deps.close_database()

    if sys.platform == "win32":
        asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(run())
    return 0


def _cmd_mcp_issue(args: argparse.Namespace) -> int:
    """Выпустить ключ внешнему агенту от имени человека контура.

    Роль — владелец, как у ``channel set``: прикладной роли ``insert`` на ключи не выдан. Учётке
    без пароля (агент контура) ключ не выпускается: наружу отвечают от имени человека. Ключ
    печатается ОДИН раз и в журнал запуска не попадает.
    """
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.adapters.security.mcp_tokens import new_mcp_token
    from corecrm.adapters.security.sessions import token_digest
    from corecrm.app.operator_text import echoed

    if not 1 <= args.days <= MCP_KEY_DAYS_MAX:
        _say_err(f"mcp issue: срок ключа — от 1 до {MCP_KEY_DAYS_MAX} дней")
        return _EX_CONFIG
    name = args.name.strip()
    if not 1 <= len(name) <= 100:
        _say_err("mcp issue: имя ключа — от 1 до 100 знаков: по нему ключ узнают при отзыве")
        return _EX_CONFIG

    with psycopg.connect(psycopg_dsn(_resolve_database_url(args.database_url))) as conn:
        found = _channel_tenant(conn, args.tenant)
        if found is None or found[2]:
            _say_err(f"mcp issue: действующего контура «{echoed(args.tenant)}» нет")
            return _EX_CONFIG
        tenant_id, slug, _ = found
        person = conn.execute(_MCP_USER_SQL, (tenant_id, args.email)).fetchone()
        if person is None or not person[1] or not person[2]:
            _say_err(
                f"mcp issue: в контуре «{echoed(slug)}» нет действующего сотрудника"
                f" «{echoed(args.email)}» с паролем — ключ не выпущен"
            )
            return _EX_CONFIG
        key_id, key = uuid.uuid4(), new_mcp_token()
        issued = conn.execute(
            _MCP_ISSUE_SQL, (key_id, tenant_id, person[0], name, token_digest(key), args.days)
        ).fetchone()
        assert issued is not None

    _say(f"mcp issue: ключ «{name}» · {slug} · {args.email} · до {issued[0]:%d.%m.%Y}")
    _say(f"mcp issue:   номер для отзыва  {key_id}")
    _say("mcp issue:   ключ показан один раз, в базе лежит только его хэш:")
    _say(key)
    log.info(
        "mcp.key.issued",
        token_id=str(key_id),
        tenant_id=str(tenant_id),
        user_id=str(person[0]),
        days=args.days,
    )
    return 0


def _cmd_mcp_list(args: argparse.Namespace) -> int:
    """Какие ключи выпущены, чьи они, до какого числа и когда ими пользовались."""
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.app.operator_text import echoed

    with psycopg.connect(psycopg_dsn(_resolve_database_url(args.database_url))) as conn:
        tenant_id: uuid.UUID | None = None
        if args.tenant is not None:
            found = _channel_tenant(conn, args.tenant)
            if found is None:
                _say_err(f"mcp list: контура «{echoed(args.tenant)}» нет")
                return _EX_CONFIG
            tenant_id = found[0]
        rows = conn.execute(_MCP_LIST_SQL, (tenant_id, tenant_id)).fetchall()
    if not rows:
        _say("mcp list: ни одного ключа. Выпускается `corecrm mcp issue`")
    for key_id, slug, email, name, expires_at, used_at, state in rows:
        used = "не использован" if used_at is None else f"использован {used_at:%d.%m.%Y %H:%M}"
        _say(
            f"mcp list: {key_id} · {slug} · {email} · {echoed(name)} — {state},"
            f" до {expires_at:%d.%m.%Y}, {used}"
        )
    return 0


def _cmd_mcp_revoke(args: argparse.Namespace) -> int:
    """Отозвать ключ. Действует со следующего вызова агента: ключ проверяется на каждый."""
    import psycopg

    from corecrm.adapters.db.pool import psycopg_dsn
    from corecrm.app.operator_text import echoed

    with psycopg.connect(psycopg_dsn(_resolve_database_url(args.database_url))) as conn:
        row = conn.execute(_MCP_REVOKE_SQL, (args.id,)).fetchone()
    if row is None:
        _say_err(f"mcp revoke: действующего ключа {args.id} нет")
        return _EX_CONFIG
    _say(f"mcp revoke: ключ «{echoed(row[0])}» отозван")
    log.info("mcp.key.revoked", token_id=str(args.id))
    return 0


def build_parser() -> argparse.ArgumentParser:
    from corecrm.app.documents.layout import LAYOUTS

    parser = argparse.ArgumentParser(prog="corecrm", description="Core CRM — служебные команды")
    parser.add_argument("--database-url", default=None, help="DSN; иначе CORECRM_DATABASE_URL")
    sub = parser.add_subparsers(dest="command", required=True)

    migrate = sub.add_parser("migrate", help="применить миграции")
    migrate.add_argument(
        "--check",
        action="store_true",
        help="ничего не применять; код возврата ≠0, если БД не на head",
    )
    migrate.set_defaults(func=_cmd_migrate)

    version = sub.add_parser("version", help="версия приложения и версия схемы")
    version.set_defaults(func=_cmd_version)

    preflight_cmd = sub.add_parser("preflight", help="проверки машины до старта сервера")
    preflight_cmd.add_argument(
        "--profile",
        default=None,
        help="путь к hardware-profile.toml; иначе CORECRM_HARDWARE_PROFILE или путь в образе",
    )
    preflight_cmd.set_defaults(func=_cmd_preflight)

    seed = sub.add_parser("seed", help="загрузить синтетический контур и манифест якорей")
    seed.add_argument(
        "--profile",
        default=DEFAULT_PROFILE,
        choices=sorted(PROFILES),
        help="объём набора; умолчание — быстрый dev-цикл",
    )
    seed.add_argument(
        "--master-seed",
        type=int,
        default=DEFAULT_MASTER_SEED,
        help="мастер-сид; смена означает перегенерацию эталона фазы 2",
    )
    seed.add_argument(
        "--reference-now",
        default=None,
        help="точка отсчёта дат, ISO-8601 С часовым поясом; умолчание зафиксировано константой",
    )
    seed.add_argument(
        "--out-manifest",
        default=None,
        help="куда положить манифест якорей; умолчание artifacts/anchors.<профиль>.json",
    )
    # ИНСТРУМЕНТ КОНТУРА, а не часть поставки: флаг обязателен и по умолчанию
    # выключен. Умолчание «не наполнять» — то же fail-closed, что у shadow: набор
    # синтетических действий агента, приехавший к заказчику вместе с сидом, был бы
    # неотличим от работы его агента.
    seed.add_argument(
        "--agent-activity",
        action="store_true",
        help="НЕ сеять набор, а дописать в засеянный контур активность агента (приёмка экранов)",
    )
    seed.add_argument(
        "--tenant",
        default=None,
        help="контур для --agent-activity; умолчание — тенант сида с этим мастер-сидом",
    )
    # Умолчания — ровно объём § Density Acceptance, п. 2. Числа приёмки, а не
    # терпения: меняться они должны вместе с ней.
    seed.add_argument(
        "--runs",
        type=int,
        default=100,
        help="сколько ходов агента создать (только с --agent-activity)",
    )
    seed.add_argument(
        "--actions",
        type=int,
        default=300,
        help="сколько действий агента создать (только с --agent-activity)",
    )
    seed.set_defaults(func=_cmd_seed)

    ingest = sub.add_parser("ingest", help="приём почты: поллинг + IDLE, курсор в БД")
    ingest.add_argument(
        "--once",
        action="store_true",
        help="один полный проход по всем ящикам и выход — для тестов и сида",
    )
    ingest.set_defaults(func=_cmd_ingest)

    tgingest = sub.add_parser(
        "tgingest", help="приём мессенджера: long polling, курсор платформы (не дольше суток)"
    )
    tgingest.add_argument(
        "--once",
        action="store_true",
        help="один полный проход по всем каналам и выход — для тестов и сида",
    )
    tgingest.set_defaults(func=_cmd_tgingest)

    tgsend = sub.add_parser(
        "tgsend", help="отправка мессенджера: claim → эффект → mark, лимит держит очередь"
    )
    tgsend.add_argument(
        "--once",
        action="store_true",
        help="один проход по очереди и выход — для тестов и сида",
    )
    tgsend.set_defaults(func=_cmd_tgsend)

    relay = sub.add_parser("relay", help="релей outbox → NATS JetStream: claim → publish → mark")
    relay.set_defaults(func=_cmd_relay)

    sweep = sub.add_parser(
        "sweep",
        help="сметание сроков: предпросмотры импорта и телефония (ожидания записи, срок"
        " хранения), раз в интервал",
    )
    sweep.add_argument(
        "--once", action="store_true", help="один проход и выход — для узлов и ручной проверки"
    )
    sweep.set_defaults(func=_cmd_sweep)

    importparse = sub.add_parser(
        "importparse",
        help="фоновый разбор файлов импорта: предпросмотр из parsing в ready либо failed",
    )
    importparse.add_argument(
        "--once", action="store_true", help="один проход и выход — для узлов и ручной проверки"
    )
    importparse.set_defaults(func=_cmd_importparse)

    channel = sub.add_parser(
        "channel", help="конфиг мессенджерного канала контура: включить, выключить, посмотреть"
    )
    # Вложенные глаголы, как у `agent-eval`, и по той же причине: `set` и `list`
    # — операции над ОДНИМ предметом, а плоские имена `channel-set`/`channel-list`
    # пришлось бы переименовывать в день появления третьей.
    channel_sub = channel.add_subparsers(dest="channel_command", required=True)

    # **`allow_abbrev=False` — НЕСУЩЕЕ, и это находка пробы, а не осторожность.**
    #
    # Узел `test_a_token_value_on_the_command_line_is_refused_by_the_parser`
    # покраснел на первом же прогоне: argparse по умолчанию принимает
    # НЕОДНОЗНАЧНО СОКРАЩЁННЫЕ имена, а `--token` — однозначный префикс
    # `--token-file`. То есть `corecrm channel set --token 1234:AA` разбирался
    # успешно, значение секрета уезжало в `args.token_file`, а оттуда — в текст
    # отказа на экран и в историю шелла. Ровно `T-07-18-01`, въехавший через
    # умолчание стандартной библиотеки: аргумента со значением токена в коде нет,
    # а командная строка его принимала.
    #
    # Ставится на КАЖДЫЙ глагол `channel`, а не на корневой парсер: менять разбор
    # всех подкоманд разом — правка поведения одиннадцати чужих команд, и её
    # цена не измерена. Здесь же цена нулевая: полных имён ровно четыре.
    channel_set = channel_sub.add_parser(
        "set",
        help="включить либо выключить канал контура и назвать файл секрета",
        allow_abbrev=False,
    )
    channel_set.add_argument("--tenant", required=True, help="контур: человеческий slug либо uuid")
    channel_set.add_argument(
        "--channel",
        required=True,
        choices=sorted(CHANNELS),
        help="канал из реестра; неизвестное имя отвергается разбором",
    )
    # **ПУТЬ, а не значение** (`T-07-18-01`). Аргумента `--token` не существует и
    # не появится: значение секрета, принятое аргументом, уезжает в историю
    # шелла, в список процессов (`ps`) и в логи оболочки. Отсутствие такого
    # аргумента стоит под узлом, разбирающим ЭТОТ парсер
    # (`tests/integration/test_channel_admin.py`), а не под поиском подстроки в
    # исходнике: строка в комментарии аргументом не является, а аргумент,
    # заведённый в другом месте файла, подстрокой не ищется.
    channel_set.add_argument(
        "--token-file",
        default=None,
        help="путь к файлу секрета в контуре (например /run/secrets/telegram_token)",
    )
    switch = channel_set.add_mutually_exclusive_group()
    # `default=None` у ОБОИХ и общий `dest`: «не сказали» обязано отличаться от
    # «сказали выключить». Первое оставляет состояние как было (глагол правит
    # НАЗВАННОЕ), второе выключает канал.
    switch.add_argument(
        "--enable", dest="enabled", action="store_true", default=None, help="включить канал"
    )
    switch.add_argument("--disable", dest="enabled", action="store_false", help="выключить канал")
    # Запрет по праву — третья колонка конфига (`D34`). Форма ровно та же, что у
    # включения, и по тому же доводу: взаимно исключающая пара с общим `dest` и
    # `default=None`, потому что «не сказали» обязано отличаться от «сказали
    # разрешить». Первое оставляет запрет как был, второе его снимает.
    #
    # Полные имена и никаких сокращений: `allow_abbrev=False` у этого глагола уже
    # стоит (разбор `--token` как префикса `--token-file` увёз секрет на экран),
    # и новые флаги живут ПОД тем же правилом. Проверяется это разбором парсера
    # (`--forbidden`, `--permit` обязаны быть отвергнуты), а не намерением.
    #
    # Ни один из двух флагов значения не принимает, поэтому поверхности
    # `T-07-18-01` они не добавляют: в историю шелла уезжает слово «запрещено»,
    # а не секрет.
    law = channel_set.add_mutually_exclusive_group()
    law.add_argument(
        "--forbidden-by-law",
        dest="forbidden_by_law",
        action="store_true",
        default=None,
        help="канал запрещён правом для этого контура (41-ФЗ): заглушка с исходом «не чинится»",
    )
    law.add_argument(
        "--permitted",
        dest="forbidden_by_law",
        action="store_false",
        help="снять запрет по праву",
    )
    channel_set.set_defaults(func=_cmd_channel_set)

    channel_list = channel_sub.add_parser(
        "list",
        help="что включено, с какой причиной заглушки и когда канал отвечал",
        allow_abbrev=False,
    )
    channel_list.add_argument("--tenant", default=None, help="контур; без него — все контуры базы")
    channel_list.set_defaults(func=_cmd_channel_list)

    mailseed_cmd = sub.add_parser(
        "mailseed", help="письма набора в ящик контура: доложить, посмотреть (D35)"
    )
    # Вложенные глаголы и `allow_abbrev=False` — калька `channel`, и оба решения
    # приезжают сразу, а не после второго случая: сокращение однажды уже увезло
    # значение секрета на экран (`07-18`), и новый глагол заводится ПОД тем же
    # правилом. Аргумента со значением пароля здесь нет и не будет: пароль
    # приезжает ФАЙЛОМ, путь к которому несёт строка `app.mailbox`.
    mailseed_sub = mailseed_cmd.add_subparsers(dest="mailseed_command", required=True)
    for name, help_text, handler in (
        ("append", "доложить письма набора в ящик (повтор не плодит копий)", _cmd_mailseed_append),
        ("list", "сколько писем в ящике и сколько их объявляет набор", _cmd_mailseed_list),
    ):
        verb = mailseed_sub.add_parser(name, help=help_text, allow_abbrev=False)
        # Те же три аргумента и те же умолчания, что у `corecrm seed`: письма
        # обязаны быть ИЗ ТОГО ЖЕ набора, что и контур, а «прогнали дважды и
        # получили одно и то же» — свойство команды без аргументов.
        verb.add_argument(
            "--profile",
            default=DEFAULT_PROFILE,
            choices=sorted(PROFILES),
            help="объём набора; обязан совпадать с тем, которым сеяли контур",
        )
        verb.add_argument(
            "--master-seed",
            type=int,
            default=DEFAULT_MASTER_SEED,
            help="мастер-сид; он же выбирает контур — идентификатор тенанта производен от него",
        )
        verb.add_argument(
            "--reference-now",
            default=None,
            help="точка отсчёта дат, ISO-8601 С часовым поясом; умолчание зафиксировано константой",
        )
        verb.set_defaults(func=handler)

    agent = sub.add_parser(
        "agent", help="фоновый агент: триггер → ход → предложение в ленту клиента"
    )
    agent.set_defaults(func=_cmd_agent)

    docparse = sub.add_parser(
        "docparse",
        help="разбор документов: событие document.attach → страницы → фрагменты в индексе",
    )
    docparse.set_defaults(func=_cmd_docparse)

    transcribe = sub.add_parser(
        "transcribe",
        help="расшифровка звонков: событие call.attach_recording → реплики → фрагменты",
    )
    transcribe.set_defaults(func=_cmd_transcribe)

    ari = sub.add_parser(
        "ari",
        help=(
            "приёмник телефонии: событие ARI → строка звонка → строка ленты → interaction.created"
        ),
    )
    ari.set_defaults(func=_cmd_ari)

    agent_eval = sub.add_parser(
        "agent-eval", help="оценочный набор агента: выгрузка накопленных кейсов"
    )
    # Вложенные подкоманды, а не флаги: `export` — первая из семьи операций над
    # набором, и плоское имя пришлось бы переименовывать в день появления
    # второй. `required=True` — потому что `corecrm agent-eval` без глагола
    # ничего не означает, и молчаливый выход нулём читался бы как «сделано».
    agent_eval_sub = agent_eval.add_subparsers(dest="agent_eval_command", required=True)
    agent_eval_export = agent_eval_sub.add_parser(
        "export",
        # Путь золотого набора в справке НЕ называется, и это не стеснительность.
        # Гейт `test_no_module_of_the_product_even_names_the_path_of_the_golden_set`
        # требует, чтобы код продукта не называл его вовсе: путь, который код
        # знает, код однажды и откроет. Справка обязана сказать ФОРМУ выгрузки, а
        # не адрес чужого файла — адрес живёт у гейта и в докстроке команды.
        help="выгрузить кейсы тенанта в форме золотого набора S4",
    )
    agent_eval_export.add_argument(
        "--tenant",
        required=True,
        help="контур, чьи кейсы выгружать; скоуп ставит RLS, а не текст запроса",
    )
    agent_eval_export.add_argument(
        "--out",
        default=None,
        help="куда положить JSON; умолчание — STDOUT. В золотой набор НЕ пишет",
    )
    agent_eval_export.set_defaults(func=_cmd_agent_eval_export)

    pipeline = sub.add_parser(
        "pipeline", help="воронка контура: завести дефолтную generic-стадиями"
    )
    # Вложенный глагол, как у `channel` и `mailseed`, и по той же причине:
    # `init` — первая операция над предметом, у которого их будет больше одной.
    pipeline_sub = pipeline.add_subparsers(dest="pipeline_command", required=True)
    pipeline_init = pipeline_sub.add_parser(
        "init",
        help="завести дефолтную воронку и шесть стадий ПРОДУКТОВОЙ цепочкой;"
        " повторный прогон ничего не заводит",
        allow_abbrev=False,
    )
    pipeline_init.add_argument(
        "--tenant",
        default=None,
        help="uuid контура; умолчание — тенант сида с мастер-сидом по умолчанию",
    )
    pipeline_init.set_defaults(func=_cmd_pipeline_init)

    tenant = sub.add_parser(
        "tenant", help="контур заказчика: завести одной операцией со всем составом"
    )
    # Вложенный глагол, как у `pipeline`, и по той же причине: `create` — первая
    # операция над предметом, у которого их будет больше одной. Бэкап и
    # восстановление сюда НЕ легли (план 11-19): их предмет — вся установка, а не
    # контур, и довод записан в докстроке модуля.
    tenant_sub = tenant.add_subparsers(dest="tenant_command", required=True)
    tenant_create = tenant_sub.add_parser(
        "create",
        help="завести контур: строка реестра, роли, первый администратор, политика"
        " агента, воронка; повторный прогон ничего не заводит, прерванный — достраивает",
        allow_abbrev=False,
    )
    tenant_create.add_argument(
        "--slug",
        required=True,
        help="машинное имя контура: строчная латиница, цифры, дефис; из него выводится"
        " идентификатор контура. Имя, однажды заведённое, после уборки контура занято"
        " навсегда: заводя заказчика снова, выберите новое (D-11-43)",
    )
    tenant_create.add_argument(
        "--name",
        required=True,
        help=f"имя контура для верхней панели, до {CONTOUR_NAME_MAX} знаков",
    )
    tenant_create.add_argument(
        "--admin-email", required=True, help="почта для входа первого администратора"
    )
    tenant_create.add_argument(
        "--admin-name", required=True, help="имя первого администратора, как его видят в контуре"
    )
    tenant_create.add_argument(
        "--timezone",
        default=None,
        help="часовой пояс контура; умолчание — умолчание колонки app.tenant.timezone,"
        " прочитанное из базы",
    )
    tenant_create.add_argument(
        "--admin-password",
        default=None,
        help="пароль первого администратора; умолчание — сгенерировать и напечатать ОДИН"
        " раз. Поданный аргументом виден в ps и в истории оболочки",
    )
    tenant_create.set_defaults(func=_cmd_tenant_create)
    tenant_configure = tenant_sub.add_parser(
        "configure",
        help="применить к контуру файл слоя заказчика: класс по 41-ФЗ, тема, стадии воронки,"
        " политика агента, слой — командами шины, по частям; файл проверяется целиком до первой"
        " команды, повторный прогон того же файла не пишет ничего",
        allow_abbrev=False,
    )
    tenant_configure.add_argument(
        "--slug",
        required=True,
        help="машинное имя контура, заведённого tenant create; в файле слага нет",
    )
    tenant_configure.add_argument(
        "--from",
        dest="from_file",
        required=True,
        help="файл конфигурации контура (TOML, UTF-8); в поставке его каталог монтирует"
        " bin/corecrm tenant configure",
    )
    tenant_configure.set_defaults(func=_cmd_tenant_configure)
    # Третий вложенный глагол — удаление (план 12.1-10). Операция ВЛАДЕЛЬЦА базы, а не команда
    # шины: в поставке её исполняет контейнер `migrate`, а не `api` (довод — `bin/corecrm`).
    tenant_delete = tenant_sub.add_parser(
        "delete",
        help="удалить контур НЕОБРАТИМО: его строки и байты тома; журнал контура обезличивается,"
        " след удаления остаётся, строка реестра — надгробие, машинное имя занято навсегда."
        " Операция владельца базы; повтор не трогает базу и доделывает байты",
        allow_abbrev=False,
    )
    tenant_delete.add_argument("--slug", required=True, help="машинное имя удаляемого контура")
    tenant_delete.add_argument(
        "--confirm",
        required=True,
        help="то же машинное имя ещё раз: не совпало с --slug — отказ до базы, ничего не удалено",
    )
    tenant_delete.set_defaults(func=_cmd_tenant_delete)

    # `backup` и `restore` — глаголы ВЕРХНЕГО уровня, а не вложенные у `tenant`:
    # предмет снимка — вся установка, и довод записан в докстроке модуля.
    backup_cmd = sub.add_parser(
        "backup",
        help="снять базу и том байтов установки в каталог одной операцией; опись — в нём же",
        allow_abbrev=False,
    )
    backup_cmd.add_argument(
        "--out",
        required=True,
        help="ПУСТОЙ каталог снимка; в поставке его монтирует bin/corecrm backup",
    )
    backup_cmd.set_defaults(func=_cmd_backup)

    restore_cmd = sub.add_parser(
        "restore",
        help="восстановить базу и том байтов из снимка; снимок чужой ревизии отвергается",
        allow_abbrev=False,
    )
    restore_cmd.add_argument(
        "--from",
        dest="from_dir",
        required=True,
        help="каталог снимка с описью inventory.json; в поставке его монтирует bin/corecrm restore",
    )
    restore_cmd.set_defaults(func=_cmd_restore)

    # `storage` — тоже верхнего уровня (довод — докстрока модуля), с вложенным глаголом.
    storage = sub.add_parser("storage", help="том байтов установки: перенос раскладки")
    storage_sub = storage.add_subparsers(dest="storage_command", required=True)
    relayout = storage_sub.add_parser(
        "relayout",
        help="перенести лежащие файлы тома в раскладку по тенантам (шаг обновления) либо обратно"
        " (--to hash, шаг отката до downgrade); повтор доделывает прерванный, сироты не удаляет",
        allow_abbrev=False,
    )
    relayout.add_argument(
        "--to",
        choices=LAYOUTS,
        default="tenant",
        help="tenant — <тенант>/ab/cd/<хэш> (умолчание); hash — ab/cd/<хэш> образа до 12.1-07",
    )
    relayout.set_defaults(func=_cmd_storage_relayout)

    # `weights` — состав весов поставки (критерий 7 § Phase 12.1, план 12.1-20): манифест —
    # раздел [weights.*] профиля железа. В базу не ходит; каталог весов называется явно.
    weights_cmd = sub.add_parser("weights", help="веса поставки: наличие и размер, sha256")
    weights_sub = weights_cmd.add_subparsers(dest="weights_command", required=True)
    for name, handler, help_text in (
        (
            "check",
            _cmd_weights_check,
            "какие файлы весов отсутствуют и какие сервисы без них не поднимутся (код 0)",
        ),
        (
            "verify",
            _cmd_weights_verify,
            "сверка sha256 каждого файла весов — шаг установки (код 0 — те самые файлы)",
        ),
    ):
        verb = weights_sub.add_parser(name, help=help_text, allow_abbrev=False)
        verb.add_argument(
            "--models-dir",
            required=True,
            help="каталог весов (в контейнере поставки — /models, на машине — CORECRM_MODELS_DIR)",
        )
        verb.add_argument(
            "--profile",
            default=None,
            help="путь к hardware-profile.toml; иначе CORECRM_HARDWARE_PROFILE или путь в образе",
        )
        verb.set_defaults(func=handler)

    mcp = sub.add_parser(
        "mcp", help="внешние агенты (Model Context Protocol): поверхность чтения и ключи к ней"
    )
    # Вложенные глаголы и `allow_abbrev=False` — доводы `channel` выше.
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    mcp_serve = mcp_sub.add_parser(
        "serve", help="поднять поверхность MCP (только чтение)", allow_abbrev=False
    )
    mcp_serve.add_argument("--host", default="127.0.0.1")
    mcp_serve.add_argument("--port", type=int, default=8010)
    mcp_serve.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="ИМЯ[:ПОРТ]",
        help="под каким именем к поверхности обращаются, кроме localhost; можно повторить",
    )
    mcp_serve.add_argument(
        "--public-url", default="", help="адрес интерфейса контура — для ссылок на источники"
    )
    mcp_serve.set_defaults(func=_cmd_mcp_serve)
    mcp_issue = mcp_sub.add_parser(
        "issue", help="выпустить ключ агенту от имени сотрудника", allow_abbrev=False
    )
    mcp_issue.add_argument("--tenant", required=True, help="контур: человеческий slug либо uuid")
    mcp_issue.add_argument("--email", required=True, help="чьими глазами агент видит контур")
    mcp_issue.add_argument("--name", required=True, help="что это за агент — для списка ключей")
    mcp_issue.add_argument(
        "--days", type=int, default=MCP_KEY_DAYS, help=f"срок, дней (до {MCP_KEY_DAYS_MAX})"
    )
    mcp_issue.set_defaults(func=_cmd_mcp_issue)
    mcp_list = mcp_sub.add_parser("list", help="выпущенные ключи", allow_abbrev=False)
    mcp_list.add_argument("--tenant", default=None, help="контур; без него — все контуры базы")
    mcp_list.set_defaults(func=_cmd_mcp_list)
    mcp_revoke = mcp_sub.add_parser("revoke", help="отозвать ключ", allow_abbrev=False)
    mcp_revoke.add_argument("--id", required=True, type=uuid.UUID, help="номер из `mcp list`")
    mcp_revoke.set_defaults(func=_cmd_mcp_revoke)

    serve = sub.add_parser("serve", help="поднять HTTP-API")
    # 127.0.0.1 по умолчанию: аутентификации в фазе 1 ещё нет, и слушать все
    # интерфейсы на машине разработчика означало бы отдать API в локальную сеть.
    # Контур в compose передаёт --host 0.0.0.0 явно.
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Точка входа ``corecrm``.

    С каталогом журнала (:data:`RUN_JOURNAL_DIR_ENV`, его ставит обёртка у одноразовых
    глаголов) — запуск :func:`_run_journaled`: журнал в файл, на экране строки поставки и при
    отказе «подробности: <путь>». Без него — как прежде: журнал в stderr, исключение глагола
    поднимается (так его видят ``docker compose logs`` сервисов и узлы в процессе тестов).
    """
    args = build_parser().parse_args(argv)
    directory = os.environ.get(RUN_JOURNAL_DIR_ENV, "").strip()
    if directory:
        return _run_journaled(args, Path(directory))
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
