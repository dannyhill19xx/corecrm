"""Перенос раскладки тома байтов: глагол ``corecrm storage relayout`` (критерий 6, ``12.1-08``).

Правило «что куда» — :mod:`corecrm.app.documents.layout` (его узлы — ``test_storage_layout.py``).
Здесь — исполнение на НАСТОЯЩЕМ томе (``tmp_path`` как корень) и глагол целиком:

* **Перенос и повтор** — файлы старой раскладки встают под каталог своего тенанта байт в байт;
  повтор ничего не меняет; сироты названы числом и не тронуты.
* **Обрыв на любом шаге** — проход обрывается исключением на N-м изменении файловой системы
  (``link``/``replace``/``unlink``/``rmdir``) для КАЖДОГО N, повтор сходится к тому же тому, и ни
  одна ссылка не теряет байтов. Проба срывом (SUMMARY): снимать источник до цели — узел красен
  числом потерянных файлов.
* **Два тенанта одного хэша** — два имени одного инода: снятие у A не трогает B.
* **Копия, когда ссылку не дают** (``EXDEV``/``EPERM``) — sha256 сверяется ДО ``os.replace``;
  битый источник — отказ, цель не создана, источник цел.
* **Назад** (``--to hash``) — круг вперёд-назад возвращает исходное множество файлов.
* **Глагол с базой** (``slow``, своя одноразовая база кластера сессии): ссылки трёх видов всех
  контуров читаются владельцем; роль под RLS отвергнута; ``restore`` снимка старой раскладки
  приводит том в текущую.
* **Обёртка** — одноразовый ``migrate`` с проектным томом на запись и журналом запуска.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg import sql as pgsql

from corecrm import cli
from corecrm.app.documents.layout import legacy_path
from corecrm.app.documents.storage import path_for
from corecrm.settings import get_settings
from tests.boundary.test_delivery_contract import without_comments
from tests.conftest import APP_ROLE, set_role_password
from tests.integration.test_auth import with_credentials
from tests.integration.test_backup_restore import (
    EX_CONFIG,
    WRAPPER,
    _migrate,
    _run_cli,
    _run_wrapper_verb,
    _with_database,
    _wrapper_function,
)

TENANT_A: Final = uuid.UUID("1a1a1a1a-0000-4000-8000-0000000000a1")
TENANT_B: Final = uuid.UUID("1b1b1b1b-0000-4000-8000-0000000000b1")

#: Путь тома ВНУТРИ контейнера обёртки (``backup.DOCUMENTS.address``).
DOCUMENTS_MOUNT: Final = "/var/lib/corecrm/documents"


def _content(name: str) -> tuple[bytes, str]:
    data = f"байты {name}\n".encode()
    return data, hashlib.sha256(data).hexdigest()


ONE, ONE_HASH = _content("один")
TWO, TWO_HASH = _content("два")
ORPHAN, ORPHAN_HASH = _content("сирота")
ABSENT_HASH: Final = _content("нет нигде")[1]


def _lay(root: Path, relative: str, data: bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _files(root: Path) -> set[str]:
    """Файлы тома, кроме ``_staging``, — относительными путями."""
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.relative_to(root).parts[0] != "_staging"
    }


def _tenant(tenant: uuid.UUID, digest: str) -> str:
    return path_for(tenant, digest).as_posix()


#: Ссылки базы мира узлов: A — ONE и TWO; B — TWO (тот же хэш) и хэш, байтов которого нет нигде.
REFERENCES: Final = frozenset(
    {(TENANT_A, ONE_HASH), (TENANT_A, TWO_HASH), (TENANT_B, TWO_HASH), (TENANT_B, ABSENT_HASH)}
)

#: Байты, которые обязаны оказаться у каждой ссылки с байтами.
EXPECTED: Final = {
    _tenant(TENANT_A, ONE_HASH): ONE,
    _tenant(TENANT_A, TWO_HASH): TWO,
    _tenant(TENANT_B, TWO_HASH): TWO,
}


def _old_volume(root: Path) -> Path:
    """Том до ``12.1-07``: ONE и TWO по ``ab/cd/<хэш>``, сирота, мусор стейджинга."""
    _lay(root, legacy_path(ONE_HASH), ONE)
    _lay(root, legacy_path(TWO_HASH), TWO)
    _lay(root, legacy_path(ORPHAN_HASH), ORPHAN)
    _lay(root, "_staging/upload-1234.part", b"half")
    return root


def _lost(root: Path) -> list[str]:
    """Ссылки с байтами, чьих байтов по адресу с тенантом нет или они не те."""
    return sorted(
        target
        for target, data in EXPECTED.items()
        if not (root / target).is_file() or (root / target).read_bytes() != data
    )


# ---------------------------------------------------------------------------
# Перенос, повтор, сироты
# ---------------------------------------------------------------------------


def test_relayout_moves_the_old_layout_under_the_tenants_and_leaves_the_orphan(
    tmp_path: Path,
) -> None:
    root = _old_volume(tmp_path / "documents")
    report = cli._relayout_volume(root, REFERENCES, to="tenant")

    assert _lost(root) == [], "байты ссылок не встали под каталог тенанта"
    assert _files(root) == {*EXPECTED, legacy_path(ORPHAN_HASH)}, sorted(_files(root))
    assert (report.linked, report.copied, report.already, report.missing) == (3, 0, 0, 1), report
    assert report.unlinked == 2, report
    assert report.orphans == (legacy_path(ORPHAN_HASH),), report
    assert (root / legacy_path(ORPHAN_HASH)).read_bytes() == ORPHAN, "сирота тронута"
    assert (root / "_staging" / "upload-1234.part").read_bytes() == b"half", "стейджинг тронут"
    for gone in (legacy_path(ONE_HASH), legacy_path(TWO_HASH)):
        assert not (root / Path(gone).parent).exists(), f"пустая ступень {gone} не снята"


def test_a_repeat_after_a_complete_pass_changes_nothing(tmp_path: Path) -> None:
    root = _old_volume(tmp_path / "documents")
    cli._relayout_volume(root, REFERENCES, to="tenant")
    before = {path: (root / path).read_bytes() for path in _files(root)}
    again = cli._relayout_volume(root, REFERENCES, to="tenant")
    assert (again.linked, again.unlinked, again.pruned) == (0, 0, 0), again
    assert (again.already, again.missing) == (3, 1), again
    assert {path: (root / path).read_bytes() for path in _files(root)} == before


def test_a_step_the_filesystem_keeps_is_not_counted_as_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """«пустых ступеней N» — снятые, а не задуманные: ступень, не снятая ``rmdir``, не в счёте.

    Ступень держит то, чего правило не видит (символьная ссылка, файл, появившийся во время
    прохода). Модель — ``rmdir``, отказывающий одной ступени ``ENOTEMPTY``.
    """
    root = _old_volume(tmp_path / "documents")
    kept = (root / legacy_path(ONE_HASH)).parent
    real = os.rmdir

    def rmdir(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == kept:
            raise OSError(errno.ENOTEMPTY, os.strerror(errno.ENOTEMPTY))
        real(path, *args, **kwargs)

    whole = cli._relayout_volume(_old_volume(tmp_path / "whole"), REFERENCES, to="tenant")
    monkeypatch.setattr(os, "rmdir", rmdir)
    report = cli._relayout_volume(root, REFERENCES, to="tenant")
    assert kept.is_dir()
    assert report.pruned == whole.pruned - 2, (report.pruned, whole.pruned)


def test_two_tenants_of_one_hash_hold_two_independent_names(tmp_path: Path) -> None:
    """Жёсткие ссылки на один инод: снятие у A не трогает файл B (``D-09-20``)."""
    root = _old_volume(tmp_path / "documents")
    cli._relayout_volume(root, REFERENCES, to="tenant")
    at_a, at_b = root / _tenant(TENANT_A, TWO_HASH), root / _tenant(TENANT_B, TWO_HASH)
    assert at_a.stat().st_ino == at_b.stat().st_ino, "копии одного хэша — не один инод"
    at_a.unlink()
    assert at_b.read_bytes() == TWO, "снятие у A задело файл B"


# ---------------------------------------------------------------------------
# Обрыв на каждом шаге
# ---------------------------------------------------------------------------


class _Broken(Exception):
    """Процесс «убит» на N-м изменении файловой системы."""


_MUTATIONS: Final = ("link", "replace", "unlink", "rmdir")


def _counting(monkeypatch: pytest.MonkeyPatch, *, break_at: int | None) -> list[str]:
    """Подменить изменения ФС счётчиком; на ``break_at``-м — исключение вместо вызова."""
    seen: list[str] = []
    for name in _MUTATIONS:
        real: Callable[..., Any] = getattr(os, name)

        def wrapped(
            *args: Any, _real: Callable[..., Any] = real, _name: str = name, **kw: Any
        ) -> Any:
            seen.append(_name)
            if break_at is not None and len(seen) == break_at:
                raise _Broken(f"обрыв на шаге {len(seen)} ({_name})")
            return _real(*args, **kw)

        monkeypatch.setattr(os, name, wrapped)
    return seen


def test_a_pass_broken_at_any_step_converges_on_the_repeat_without_losing_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Источник снимается последним: обрыв на ЛЮБОМ изменении ФС не теряет байтов.

    Сначала полный проход считает изменения (их N); затем для каждого k ≤ N свежий том,
    проход обрывается на k-м, повтор без обрыва — и том обязан совпасть с томом полного прохода,
    а у каждой ссылки — её байты. Сообщение называет число потерянных файлов.
    """
    reference_root = _old_volume(tmp_path / "whole")
    with monkeypatch.context() as patch:
        steps = _counting(patch, break_at=None)
        cli._relayout_volume(reference_root, REFERENCES, to="tenant")
    total = len(steps)
    assert total >= 6, f"проход сделал {total} изменений — узлу нечего обрывать"
    expected = {path: (reference_root / path).read_bytes() for path in _files(reference_root)}

    for k in range(1, total + 1):
        root = _old_volume(tmp_path / f"broken-{k}")
        with monkeypatch.context() as patch:
            _counting(patch, break_at=k)
            with pytest.raises(_Broken):
                cli._relayout_volume(root, REFERENCES, to="tenant")
        cli._relayout_volume(root, REFERENCES, to="tenant")
        lost = _lost(root)
        assert not lost, f"обрыв на шаге {k} из {total}: потеряно файлов {len(lost)} — {lost}"
        got = {path: (root / path).read_bytes() for path in _files(root)}
        assert got == expected, (
            f"обрыв на шаге {k}: том не сошёлся — {sorted(set(got) ^ set(expected))}"
        )


# ---------------------------------------------------------------------------
# Копия, когда жёсткую ссылку не дают
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", [errno.EXDEV, errno.EPERM])
def test_a_refused_link_falls_back_to_a_checked_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    root = _old_volume(tmp_path / "documents")

    def refused(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "link", refused)
    report = cli._relayout_volume(root, REFERENCES, to="tenant")
    assert _lost(root) == []
    assert (report.linked, report.copied) == (3, 3), report
    assert not list((root / "_staging").glob("relayout-*")), "временная копия осталась"


def test_a_copy_that_does_not_match_its_hash_is_refused_and_the_source_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Копия сверяется с хэшем ДО ``os.replace``: битый источник не становится файлом тенанта."""
    root = tmp_path / "documents"
    _lay(root, legacy_path(ONE_HASH), b"not the bytes of one")

    def refused(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))

    monkeypatch.setattr(os, "link", refused)
    with pytest.raises(cli._Refused, match=ONE_HASH):
        cli._relayout_volume(root, {(TENANT_A, ONE_HASH)}, to="tenant")
    assert not (root / _tenant(TENANT_A, ONE_HASH)).exists(), "битая копия встала целью"
    assert (root / legacy_path(ONE_HASH)).read_bytes() == b"not the bytes of one"
    assert not list((root / "_staging").glob("relayout-*")), "временная копия осталась"


# ---------------------------------------------------------------------------
# Назад и круг
# ---------------------------------------------------------------------------


def test_forward_then_back_returns_the_original_files_byte_for_byte(tmp_path: Path) -> None:
    root = _old_volume(tmp_path / "documents")
    original = {path: (root / path).read_bytes() for path in _files(root)}
    cli._relayout_volume(root, REFERENCES, to="tenant")
    back = cli._relayout_volume(root, REFERENCES, to="hash")
    assert (back.linked, back.missing) == (2, 1), back
    assert back.unlinked == 3, back
    assert {path: (root / path).read_bytes() for path in _files(root)} == original
    assert not any((root / str(tenant)).exists() for tenant in (TENANT_A, TENANT_B)), (
        "каталоги тенантов не сняты"
    )


# ---------------------------------------------------------------------------
# Глагол: разбор и обёртка
# ---------------------------------------------------------------------------


def test_the_parser_takes_storage_relayout_with_two_layouts_and_nothing_else() -> None:
    parser = cli.build_parser()
    forward = parser.parse_args(["storage", "relayout"])
    assert forward.func is cli._cmd_storage_relayout and forward.to == "tenant"
    assert parser.parse_args(["storage", "relayout", "--to", "hash"]).to == "hash"
    for argv in (
        ["storage"],
        ["storage", "relayout", "--to", "other"],
        ["storage", "relayout", "--t", "hash"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)
    assert "storage" in (cli.__doc__ or "")


def test_the_cli_refuses_when_the_documents_root_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Корня нет — объявленный код ДО базы: DSN не задан вовсе, и всё равно 78."""
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(tmp_path / "no-such-volume"))
    get_settings.cache_clear()
    try:
        assert cli.main(["storage", "relayout"]) == EX_CONFIG
    finally:
        get_settings.cache_clear()
    assert "том documents не смонтирован" in capsys.readouterr().err


def test_cli_wrapper_relayouts_in_migrate_with_the_project_volume_on_write(tmp_path: Path) -> None:
    """``bin/corecrm storage relayout [--to hash]`` — одноразовый ``migrate`` с проектным томом.

    Исполняется НАСТОЯЩАЯ функция обёртки с записывающим ``dc`` (форма узлов бэкапа). Том —
    ``project_volume documents`` и на запись: перенос в нём пишет. Подглагол, которого нет, —
    отказ строкой глагола, до ``docker``.
    """
    text = WRAPPER.read_text(encoding="utf-8")
    assert "bin/corecrm storage" in text.split("set -eu")[0], "команды нет в справке обёртки"
    assert "storage) cmd_storage" in text, "обёртка не разбирает `storage`"
    body = without_comments(_wrapper_function("cmd_storage").splitlines())
    assert any("volume=$(project_volume documents)" in line for line in body), body

    for argv, tail in (
        (["relayout"], "relayout"),
        (["relayout", "--to", "hash"], "relayout --to hash"),
    ):
        ran, calls = _run_wrapper_verb(tmp_path / "-".join(argv), "cmd_storage " + " ".join(argv))
        assert ran.returncode == 0, ran.stderr
        runs = [call for call in calls if "corecrm storage" in call]
        assert len(runs) == 1, calls
        assert runs[0].startswith("run --rm "), runs
        assert f" -v corecrm_documents:{DOCUMENTS_MOUNT} " in runs[0], runs
        assert f"{DOCUMENTS_MOUNT}:ro" not in runs[0], "том смонтирован только на чтение"
        assert runs[0].endswith(f"migrate corecrm storage {tail}"), runs
        assert "-e CORECRM_RUN_JOURNAL_DIR=" in runs[0], "у глагола нет журнала запуска"

    ran, calls = _run_wrapper_verb(tmp_path / "unknown", "cmd_storage shuffle")
    assert ran.returncode != 0 and not [call for call in calls if "corecrm storage" in call]
    assert "storage" in ran.stderr and "relayout" in ran.stderr, ran.stderr


# ---------------------------------------------------------------------------
# Глагол с базой: одноразовая база кластера сессии
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Contour:
    """Одноразовая база с двумя контурами и ссылками трёх видов."""

    owner_url: str
    app_url: str
    #: ``(тенант, хэш, байты)`` каждой ссылки с байтами — что обязано встать по адресу с тенантом.
    expected: dict[str, bytes]
    #: Хэш записи, удалённой по сроку: ссылкой не является, её файл — сирота.
    deleted_hash: str


DOCUMENT, DOCUMENT_HASH = _content("документ A")
IMPORT, IMPORT_HASH = _content("импорт B")
RECORDING, RECORDING_HASH = _content("запись A")
#: Второе плечо той же записи (план ``12.1-13``): адрес — только строка ``app.call_track``.
SECOND_LEG, SECOND_LEG_HASH = _content("запись A, второе плечо")
DELETED, DELETED_HASH = _content("запись, снятая по сроку")


def _lay_rows(conn: psycopg.Connection[Any]) -> None:
    """Строки трёх видов ссылок — владельцем, с погашенными внешними ключами.

    Предмет узлов — какие ссылки глагол читает и куда кладёт байты, а не цепочка команд,
    которая эти строки заводит (её держат узлы документов, импорта и телефонии). Внешние
    ключи на клиента, взаимодействие и автора гасит ``session_replication_role`` — база
    одноразовая и после модуля сносится.
    """
    now = datetime.now(UTC)
    with conn.transaction():
        conn.execute("set local session_replication_role = replica")
        for tenant in (TENANT_A, TENANT_B):
            conn.execute(
                "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
                (tenant, f"relayout-{tenant.hex[:8]}", "Перенос раскладки"),
            )
        conn.execute(
            "insert into app.document (id, tenant_id, client_id, interaction_id, content_hash,"
            " filename, mime, size_bytes) values (%s, %s, %s, %s, %s, 'a.txt', 'text/plain', %s)",
            (uuid.uuid4(), TENANT_A, uuid.uuid4(), uuid.uuid4(), DOCUMENT_HASH, len(DOCUMENT)),
        )
        conn.execute(
            "insert into app.import_batch (id, tenant_id, created_by, file_name, file_size_bytes,"
            " file_format, content_hash, expires_at)"
            " values (%s, %s, %s, 'b.csv', %s, 'csv', %s, %s)",
            (
                uuid.uuid4(),
                TENANT_B,
                uuid.uuid4(),
                len(IMPORT),
                IMPORT_HASH,
                now + timedelta(days=1),
            ),
        )
        calls: dict[str, uuid.UUID] = {}
        for digest, deleted_at in ((RECORDING_HASH, None), (DELETED_HASH, now)):
            calls[digest] = uuid.uuid4()
            conn.execute(
                "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
                " recording_path, recording_sha256, recording_deleted_at)"
                " values (%s, %s, %s, 'in', '+70000000000', %s, 'rec.wav', %s, %s)",
                (calls[digest], TENANT_A, f"call-{digest[:8]}", now, digest, deleted_at),
            )
        # Живая запись A — звонок ДВУХ дорожек (план 12.1-13): первая совпадает с адресом
        # звонка, вторая адресуема только строкой app.call_track.
        for side, digest in (("client", RECORDING_HASH), ("internal", SECOND_LEG_HASH)):
            conn.execute(
                "insert into app.call_track (id, tenant_id, call_uuid, side, content_hash,"
                " recording_format, filename) values (%s, %s, %s, %s, %s, 'wav16', %s)",
                (uuid.uuid4(), TENANT_A, calls[RECORDING_HASH], side, digest, f"{side}.wav16"),
            )


@contextlib.contextmanager
def _throwaway(database_url: str, lay: Callable[[psycopg.Connection[Any]], None]) -> Iterator[str]:
    """Своя база в кластере сессии: размечена образом, строки положены, после — снесена.

    Своя, а не общая база сессии: ``restore`` сбрасывает ВСЕ таблицы схем снимка, а ссылки
    переноса читаются у всех контуров базы — чужие строки сделали бы числа узлов гаданием.
    """
    name = f"corecrm_relayout_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(pgsql.SQL("create database {}").format(pgsql.Identifier(name)))
    owner_url = _with_database(database_url, name)
    try:
        _migrate(owner_url)
        with psycopg.connect(owner_url, autocommit=True) as owner:
            lay(owner)
        yield owner_url
    finally:
        with psycopg.connect(database_url, autocommit=True) as admin:
            admin.execute(
                pgsql.SQL("drop database if exists {} with (force)").format(pgsql.Identifier(name))
            )


@pytest.fixture(scope="module")
def contour(database_url: str) -> Iterator[Contour]:
    password = f"relayout{uuid.uuid4().hex[:16]}"

    def lay(owner: psycopg.Connection[Any]) -> None:
        set_role_password(owner, APP_ROLE, password)
        _lay_rows(owner)

    with _throwaway(database_url, lay) as owner_url:
        yield Contour(
            owner_url=owner_url,
            app_url=with_credentials(owner_url, APP_ROLE, password),
            expected={
                _tenant(TENANT_A, DOCUMENT_HASH): DOCUMENT,
                _tenant(TENANT_B, IMPORT_HASH): IMPORT,
                _tenant(TENANT_A, RECORDING_HASH): RECORDING,
                _tenant(TENANT_A, SECOND_LEG_HASH): SECOND_LEG,
            },
            deleted_hash=DELETED_HASH,
        )


def _contour_volume(root: Path) -> Path:
    for digest, data in (
        (DOCUMENT_HASH, DOCUMENT),
        (IMPORT_HASH, IMPORT),
        (RECORDING_HASH, RECORDING),
        (SECOND_LEG_HASH, SECOND_LEG),
        (DELETED_HASH, DELETED),
    ):
        _lay(root, legacy_path(digest), data)
    return root


@pytest.fixture
def volume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "documents"
    root.mkdir()
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.mark.slow
@pytest.mark.db
def test_the_verb_reads_the_three_kinds_of_references_of_every_contour_as_the_owner(
    contour: Contour, volume: Path
) -> None:
    """Документ контура A, импорт контура B, запись звонка A — каждый под своим тенантом.

    Запись звонка A — ДВЕ дорожки (план ``12.1-13``, поправка координатора ``D-12.1-16``): второе
    плечо адресуемо только строкой ``app.call_track``, и перенос обязан его найти — иначе оно
    вышло бы сиротой в старой раскладке, а откат (``--to hash``) не знал бы, что возвращать.
    Запись, снятая по сроку (``recording_deleted_at``), ссылкой не является: её файл — сирота,
    назван числом и лежит где лежал. Печать — числа, не перечни.
    """
    _contour_volume(volume)
    code, out = _run_cli(["--database-url", contour.owner_url, "storage", "relayout"])
    print(out)
    assert code == 0, out
    for target, data in contour.expected.items():
        assert (volume / target).read_bytes() == data, f"{target} не встал под тенанта"
    assert (volume / legacy_path(contour.deleted_hash)).read_bytes() == DELETED, "сирота тронута"
    assert "перенесено 4" in out and "уже на месте 0" in out and "не было и раньше 0" in out, out
    assert "сирот 1" in out, out

    code, again = _run_cli(["--database-url", contour.owner_url, "storage", "relayout"])
    assert code == 0 and "перенесено 0" in again and "уже на месте 4" in again, again

    code, back = _run_cli(
        ["--database-url", contour.owner_url, "storage", "relayout", "--to", "hash"]
    )
    assert code == 0, back
    assert _files(volume) == {
        legacy_path(digest)
        for digest in (DOCUMENT_HASH, IMPORT_HASH, RECORDING_HASH, SECOND_LEG_HASH, DELETED_HASH)
    }, sorted(_files(volume))


@pytest.mark.slow
@pytest.mark.db
def test_the_verb_refuses_a_role_under_rls_and_moves_nothing(
    contour: Contour, volume: Path
) -> None:
    """Под ролью приложения RLS отдал бы ноль ссылок, и все файлы вышли бы сиротами — отказ."""
    _contour_volume(volume)
    before = _files(volume)
    code, out = _run_cli(["--database-url", contour.app_url, "storage", "relayout"])
    assert code == EX_CONFIG, out
    assert "владельц" in out and "migrate" in out, out
    assert _files(volume) == before, "отказ сдвинул файлы"


def _lay_one_recording(conn: psycopg.Connection[Any]) -> None:
    with conn.transaction():
        conn.execute(
            "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
            (TENANT_A, f"relayout-{TENANT_A.hex[:8]}", "Перенос раскладки"),
        )
        conn.execute(
            "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
            " recording_path, recording_sha256) values (%s, %s, 'call-restore', 'in',"
            " '+70000000000', now(), 'rec.wav', %s)",
            (uuid.uuid4(), TENANT_A, RECORDING_HASH),
        )


@pytest.mark.slow
@pytest.mark.db
def test_restore_brings_a_snapshot_of_the_old_layout_into_the_tenant_layout(
    database_url: str, volume: Path, tmp_path: Path
) -> None:
    """Снимок старой раскладки на голове образа приходит в текущую: ``restore`` зовёт перенос.

    Том старой раскладки с одной записью звонка (документов нет — сверка «чужой том» бэкапу
    не мешает) снимается, том очищается, восстановление кладёт байты по описи (по-старому) и
    в конце переносит их под тенанта, печатая числа переноса.
    """
    _lay(volume, legacy_path(RECORDING_HASH), RECORDING)
    snapshot = tmp_path / "snapshot"
    with _throwaway(database_url, _lay_one_recording) as owner_url:
        code, taken = _run_cli(["--database-url", owner_url, "backup", "--out", str(snapshot)])
        assert code == 0, taken
        shutil.rmtree(volume)
        volume.mkdir()
        code, restored = _run_cli(["--database-url", owner_url, "restore", "--from", str(snapshot)])
    print(restored)
    assert code == 0, restored
    assert (volume / _tenant(TENANT_A, RECORDING_HASH)).read_bytes() == RECORDING
    assert not (volume / legacy_path(RECORDING_HASH)).exists(), "источник старой раскладки остался"
    assert "restore: перенос раскладки" in restored and "перенесено 1" in restored, restored
