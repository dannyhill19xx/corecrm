"""Обвязка A6 одноразовых глаголов обёртки: журнал — в файл, на экране — только строки поставки.

**Откуда (критерий 23 § Phase 12.1, ``D-12-24``, план ``12.1-01``).** Узел A6 плана ``12-15``
доказывал для ``tenant configure`` разделение строк: JSON журнала — в stderr ребёнка, всё
остальное — строки оператора. Но ``bin/corecrm`` зовёт глагол ``docker compose run``, а у него
stderr контейнера — тот же экран. С плана ``12.1-01`` одноразовый глагол пишет журнал в файл
каталога журнала установки (``CORECRM_RUN_JOURNAL_DIR`` ставит обёртка), а экран оператора — это
ВСЕ строки stdout и stderr: JSON на экране не допускается вовсе, последняя строка отказа —
«подробности: <путь>».

**Один дом формы.** Узел ``test_one_shot_verb_screen.py`` гоняет таблицу
:data:`ONE_SHOT_DB_VERBS` под двумя консолями, узел A6 ``test_tenant_configure.py`` берёт
отсюда ребёнка и чтение журнала. Планы ``12.1-08`` (``storage relayout``), ``12.1-10``
(``tenant delete``) и ``12.1-20`` (``weights``) вносят сюда свои строки — перепись глаголов
обёртки краснеет, пока строки нет.

**Почему модуль в корне ``tests/``** — довод ``seed_identity_support.py``: потребителей два
модуля и больше, а импорт из чужого тестового модуля тянет весь модуль с его импортами.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import corecrm
from corecrm import cli
from corecrm.app import backup
from tests.seed_identity_support import TEST_MASTER_SEED
from tests.unit.test_consumer_layer_start import clean_env

#: DSN, который никуда не ведёт: порт 1 закрыт. Тот же литерал, что у узла A6 плана ``12-15``.
UNREACHABLE_DSN: Final = "postgresql://corecrm_app:wrong@127.0.0.1:1/corecrm"

#: ``PGCONNECT_TIMEOUT`` ребёнка, секунды. **Замер этой машины (Windows 11, 2026-11-28):**
#: ``psycopg.connect`` к закрытому порту ``127.0.0.1`` ждёт отказа 2 мин 11 с и падает
#: ``ConnectionTimeout`` — сокет Windows сообщает о сбросе соединения не тем событием, которого
#: ждёт драйвер, и тот досиживает до своего умолчания. С переменной — 3,2 с на ребёнка. На Linux
#: отказ приходит сразу («Connection refused»), переменная ничего не меняет. DSN узла — тот же
#: литерал: переменную libpq читает из окружения, а не из строки соединения.
CONNECT_TIMEOUT_SECONDS: Final = "2"

#: Каталог журнала НА ХОСТЕ, как его подала бы обёртка (``CORECRM_RUN_JOURNAL_SHOWN``). Нарочно
#: не равен каталогу ребёнка: строка «подробности» обязана брать путь из переменной, а не из
#: того, куда процесс пишет сам.
SHOWN_DIR: Final = "/srv/corecrm/journal"

#: Две консоли пробы (``12-PATTERNS § 3.7``, форма ``test_operator_strings._child``).
CONSOLES: Final[tuple[str, ...]] = ("utf-8", "cp1251")

#: Слова драйвера и трейсбэка, которых на экране оператора нет никогда (A6 плана ``12-15``)
#: плюс ``pool``: отказ пула («pool initialization incomplete after 10.0 sec») — английский
#: текст драйвера без единого из прежних слов, и ``tenant create`` печатал его как есть.
DRIVER_WORDS: Final[tuple[str, ...]] = (
    "psycopg",
    "connection",
    "Connection",
    "Errno",
    "Traceback",
    "127.0.0.1",
    "pool",
)

TIMEOUT_SECONDS: Final = 180


def child_cli(
    argv: list[str],
    *,
    journal_dir: Path,
    encoding: str = "utf-8",
    shown: str | None = SHOWN_DIR,
    root: Path | None = None,
    prelude: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """``python -m corecrm.cli …`` свежим процессом — так, как его зовёт обёртка.

    ``prelude`` — строки Python, исполняемые в ребёнке ПОСЛЕ ``from corecrm import cli`` и до
    ``cli.main(sys.argv[1:])``: подмена одной функции на границе отказа, которого без внешней
    обстановки не вызвать (план ``12.1-23``, ``D-12.1-04``: отказ ФС посреди снимка, обрыв
    потока посреди заливки). Без него — ``-m corecrm.cli``, как прежде.

    Окружение — ``clean_env`` (без ``CORECRM_*``, ``D-12-01``) плюс то, что подаёт обёртка:
    ``CORECRM_RUN_JOURNAL_DIR`` и (если ``shown`` задан) ``CORECRM_RUN_JOURNAL_SHOWN``. Корень
    байтов — пустой каталог ``documents`` рядом: ``backup`` и ``restore`` без него отказывают
    ДО базы, и узел мерил бы не тот отказ.

    Вывод — БАЙТАМИ, декодер — строгий, кодировкой консоли ребёнка: байт, которого консоль не
    знает, роняет узел здесь же, а не превращается в «?» (форма ``test_operator_strings``).
    """
    base = root if root is not None else journal_dir.parent
    documents = base / "documents"
    documents.mkdir(parents=True, exist_ok=True)
    extra = {
        "CORECRM_RUN_JOURNAL_DIR": str(journal_dir),
        "CORECRM_DOCUMENT_STORE_ROOT": str(documents),
        "PGCONNECT_TIMEOUT": CONNECT_TIMEOUT_SECONDS,
    }
    if shown is not None:
        extra["CORECRM_RUN_JOURNAL_SHOWN"] = shown
    env = clean_env("", **extra)
    if encoding == "cp1251":
        env["PYTHONIOENCODING"] = "cp1251"
        env.pop("PYTHONUTF8", None)
    else:
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
    entry = (
        ["-m", "corecrm.cli"]
        if prelude is None
        else [
            "-c",
            f"import sys\nfrom corecrm import cli\n{prelude}\nsys.exit(cli.main(sys.argv[1:]))",
        ]
    )
    done = subprocess.run(
        [sys.executable, *entry, *argv],
        cwd=base,
        capture_output=True,
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )
    return subprocess.CompletedProcess(
        done.args, done.returncode, done.stdout.decode(encoding), done.stderr.decode(encoding)
    )


def screen_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    """ВСЁ, что видит оператор: непустые строки stdout и stderr. Журнал сюда не вычитается."""
    return [line for line in (result.stdout + result.stderr).splitlines() if line]


def journal_files(journal_dir: Path) -> list[Path]:
    """Файлы журнала запусков в каталоге — по имени."""
    return sorted(journal_dir.glob("*.jsonl")) if journal_dir.is_dir() else []


def journal_events(journal_dir: Path) -> list[dict[str, Any]]:
    """События всех файлов журнала. Строка не-JSON — красный узел: файл обязан быть JSONL."""
    events: list[dict[str, Any]] = []
    for path in journal_files(journal_dir):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as bad:
                raise AssertionError(f"{path.name}:{number} не JSON: {line[:200]!r}") from bad
    return events


def _layer_file(root: Path, _dsn: str) -> Path:
    directory = root / "layer"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "tenant.toml"
    path.write_text("regulated_41fz = false\n", encoding="utf-8", newline="\n")
    return path


def _snapshot(root: Path) -> Path:
    """Снимок, который ``restore`` принимает до базы: опись на голове образа, без таблиц."""
    directory = root / "snapshot"
    directory.mkdir(parents=True, exist_ok=True)
    inventory = backup.Inventory(
        taken_at=datetime.now(UTC).isoformat(timespec="seconds"),
        schema_revision=cli.schema_head(),
        app_version=corecrm.__version__,
        schemas=backup.DATABASE.schemas,
        tables=(),
        sequences=(),
        documents=None,
        declared_absent=tuple((entry.name, entry.reason) for entry in backup.DECLARED_ABSENT),
        queues=(),
    )
    (directory / backup.INVENTORY_NAME).write_text(inventory.to_json(), encoding="utf-8")
    return directory


def _dsn(dsn: str, *argv: str) -> list[str]:
    return ["--database-url", dsn, *argv]


#: Глаголы, которые ``bin/corecrm`` исполняет через ``dc run --rm … corecrm <глагол>`` и которые
#: доходят до соединения с базой, — и ``argv`` каждого, ДОХОДЯЩИЙ до соединения: аргументы
#: подобраны так, чтобы проверки до базы (файл, каталог, опись, корень байтов) прошли.
#: Сид — тестовой идентичностью (``D-11-49``), хотя до базы он всё равно не дойдёт.
ONE_SHOT_DB_VERBS: Final[Mapping[str, Callable[[Path, str], list[str]]]] = {
    "seed": lambda root, dsn: _dsn(
        dsn,
        "seed",
        "--master-seed",
        str(TEST_MASTER_SEED),
        "--out-manifest",
        str(root / "anchors.json"),
    ),
    "channel set": lambda _root, dsn: _dsn(
        dsn, "channel", "set", "--tenant", "nobody", "--channel", "telegram", "--disable"
    ),
    "channel list": lambda _root, dsn: _dsn(dsn, "channel", "list"),
    "mailseed append": lambda _root, dsn: _dsn(
        dsn, "mailseed", "append", "--master-seed", str(TEST_MASTER_SEED)
    ),
    "mailseed list": lambda _root, dsn: _dsn(
        dsn, "mailseed", "list", "--master-seed", str(TEST_MASTER_SEED)
    ),
    "tenant create": lambda _root, dsn: _dsn(
        dsn,
        "tenant",
        "create",
        "--slug",
        "nobody",
        "--name",
        "Никто",
        "--admin-email",
        "admin@nobody.test",
        "--admin-name",
        "Администратор",
        "--admin-password",
        "a6-password-of-nobody",
    ),
    "tenant configure": lambda root, dsn: _dsn(
        dsn, "tenant", "configure", "--slug", "nobody", "--from", str(_layer_file(root, dsn))
    ),
    "backup": lambda root, dsn: _dsn(dsn, "backup", "--out", str(root / "out")),
    "restore": lambda root, dsn: _dsn(dsn, "restore", "--from", str(_snapshot(root))),
    # План 12.1-08: перенос раскладки читает ссылки базы владельцем. Корень байтов узел кладёт
    # сам (`child_cli`), поэтому проверка «том не смонтирован» проходит и глагол доходит до базы.
    "storage relayout": lambda _root, dsn: _dsn(dsn, "storage", "relayout"),
    # План 12.1-16 (D-12.1-17): `bin/corecrm up` мигрирует одноразовым `migrate` до переноса
    # раскладки — тем же журналом запуска, что прочие глаголы.
    "migrate": lambda _root, dsn: _dsn(dsn, "migrate"),
    # План 12.1-10: удаление контура. Обе проверки до базы проходят — `--confirm` равен `--slug`,
    # корень байтов узел кладёт сам (`child_cli`), — и глагол доходит до соединения владельца.
    "tenant delete": lambda _root, dsn: _dsn(
        dsn, "tenant", "delete", "--slug", "nobody", "--confirm", "nobody"
    ),
}

#: Глаголы обёртки, которые до базы НЕ доходят, — с доводом. Узел A6 мерит экран глагола при
#: недоступной базе, и у такого глагола мерить нечего. Журнал одноразового глагола у них при
#: этом есть: обёртка монтирует его так же (узел ``test_weights_wrapper.py``).
NO_DATABASE_VERBS: Final[Mapping[str, str]] = {
    # План 12.1-20 (критерий 7): манифест весов — файл образа, веса — каталог на чтение.
    "weights check": (
        "в базу не ходит: сверяет наличие и размер файлов каталога весов с манифестом профиля "
        "железа и печатает множество пропуска для `up`"
    ),
    "weights verify": (
        "в базу не ходит: считает sha256 файлов каталога весов против манифеста профиля железа "
        "— шаг установки весов"
    ),
}
