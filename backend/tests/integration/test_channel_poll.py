"""CHAN-12: момент последнего УСПЕШНОГО ОПРОСА канала — одна величина одного смысла.

План ``11-03``, решение 5 владельца (``11-CONTEXT.md``). До ревизии ``0041``
«последний успех» у трёх каналов был ТРЁХ разных видов, и ни один не назывался
успехом (замер ``11-PATTERNS § 2.6``):

* мессенджер — ``app.messenger_channel.last_seen_at``: «платформа ответила»;
* почта — производное ``max(app.mail_cursor.updated_at)``: агрегат, который
  двигается только приходом письма и потому НЕ отличает «опрос прошёл и писем
  не было» от «опрос не прошёл»;
* телефония — ``max(app.call.started_at)``: последний ЗВОНОК, а не последний
  успешный опрос АТС.

Теперь у всех трёх таблиц конфига есть ``last_success_at``, и пишет её тот, кто
опрашивает. Узлы модуля стоят на ОБЕИХ половинах требования:

1. прогон, не принёсший ни одной записи, величину ДВИГАЕТ — иначе исправный
   ящик без писем выглядел бы молчащим, а это ровно то прочтение, которое
   критерий 4 роадмапа запрещает дословно («молчащий IMAP виден как молчащий,
   а не как отсутствие писем»);
2. отказавший прогон величину НЕ двигает — и отказ здесь ЖИВОЙ (сокет, которому
   некуда подключиться), а не подменённое возвращаемое значение: подмена
   доказала бы, что код умеет не писать, и ничего не сказала бы о том, что
   настоящий отказ доходит до этой ветки.

Модуль свой, а не хвост ``test_migrations.py``: ревизии заводят три плана фазы
(``11-03``, ``11-04``, ``11-09``), и общий модуль стал бы файлом, который они
делят, — последовательной цепочкой там, где её быть не должно.
"""

from __future__ import annotations

import asyncio
import imaplib
import itertools
import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg
import pytest
from alembic import command
from imap_tools.errors import MailboxLoginError
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters import imap_client
from corecrm.adapters.ari_client import RECONNECT_ATTEMPTS, AriClient, AriCredentials
from corecrm.adapters.db.uow import Database
from corecrm.cli import _alembic_config, schema_head, schema_revision
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE
from tests.integration import (
    test_agent_shadow,
    test_ari_client,
    test_auth,
    test_bus,
    test_contour_health,
    test_contour_journal,
    test_messenger_processes,
    test_telegram_send,
)
from tests.integration.conftest import DovecotImap

pytestmark = [pytest.mark.db]

# Фикстуры заимствуются, а не переписываются: второй дом формы разошёлся бы с
# первым молча (урок `D9`, та же строка у `test_messenger_processes`).
app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour
domain = test_bus.domain
database = test_agent_shadow.database
owner = test_telegram_send.owner
token_file = test_messenger_processes.token_file
channel = test_messenger_processes.channel
password_file = test_ari_client.password_file
one_frame_then_hangup_port = test_ari_client.one_frame_then_hangup_port

#: Ревизия, ДО которой откатывается узел отката. Имя целиком, а не номер:
#: идентификаторы ревизий в дереве несут слово, и ``"0040"`` alembic не узнал бы.
BEFORE_POLL_SUCCESS: Final = "0040_duplicate_dismissal"

#: Колонка — одна на три таблицы, и имя у неё одно. Узлы читают его отсюда, а не
#: литералом в каждом запросе: второй литерал разошёлся бы с первым молча.
COLUMN: Final = "last_success_at"

#: Три таблицы конфига канала — по одной на канал, и у каждой своя единица опроса:
#: ящик, строка канала мессенджера, строка конфига телефонии тенанта.
TABLES: Final[tuple[str, ...]] = ("mailbox", "messenger_channel", "telephony_config")

#: Право ``update`` прикладной роли ДО ревизии ``0041`` — замер каталога, а не
#: память: ``0013`` дала ящику только ``select``, ``0026`` — колоночный
#: ``update (last_seen_at)``, ``0031`` — колоночный ``update`` на три
#: содержательные колонки конфига телефонии.
UPDATABLE_BEFORE: Final[dict[str, frozenset[str]]] = {
    "mailbox": frozenset(),
    "messenger_channel": frozenset({"last_seen_at"}),
    "telephony_config": frozenset({"notice_text", "retention_days", "updated_at"}),
}

#: Право ``update`` ПОСЛЕ ревизии: прежнее множество плюс ровно одна колонка.
UPDATABLE_AFTER: Final[dict[str, frozenset[str]]] = {
    table: columns | {COLUMN} for table, columns in UPDATABLE_BEFORE.items()
}

#: Право ``update``, которое ПОЗДНИЕ ревизии законно добавили к тем же таблицам.
#: Узел ниже читает каталог на ``head``, а не сразу после ``0041``, поэтому чужая
#: колонка, выданная позже, называется здесь поимённо — с ревизией и доводом, — а
#: равенство множеств не растворяется до «содержит» (оно и ловит строчный грант).
#:
#: ``0045_tenant_config`` (план ``12-07``): ``forbidden_by_law`` мессенджера —
#: запрет по праву ставит команда шины ``tenant.set_legal_class`` (решение B5).
#: ``enabled`` и ``token_file`` прикладной роли по-прежнему НЕ выданы: довод
#: ``0026`` про «включить себе канал и подменить путь к секрету» в силе.
#:
#: ``0048_telephony_pbx`` (план ``12.1-12``): пять колонок АТС и политика копии записи на
#: АТС у строки телефонии — их пишет команда шины ``tenant.set_telephony`` (решение
#: владельца «Настройки АТС», ``D-09-28``). Путь к файлу пароля среди них — и довод ``0026``
#: здесь закрыт иначе: команда сверяет путь со слагом контура, CHECK ``0048`` держит форму.
UPDATABLE_LATER: Final[dict[str, frozenset[str]]] = {
    "messenger_channel": frozenset({"forbidden_by_law"}),
    "telephony_config": frozenset(
        {
            "pbx_host",
            "pbx_port",
            "pbx_app",
            "pbx_username",
            "pbx_password_file",
            "keep_copy_on_pbx",
        }
    ),
}


def _column(conn: psycopg.Connection[TupleRow], table: str) -> tuple[str, str, str | None] | None:
    """``(data_type, is_nullable, column_default)`` колонки — или ``None``, если её нет."""
    row = conn.execute(
        "select data_type, is_nullable, column_default from information_schema.columns"
        " where table_schema = 'app' and table_name = %s and column_name = %s",
        (table, COLUMN),
    ).fetchone()
    if row is None:
        return None
    return (str(row[0]), str(row[1]), None if row[2] is None else str(row[2]))


def _updatable_columns(conn: psycopg.Connection[TupleRow], table: str) -> set[str]:
    """Колонки таблицы, на которые прикладной роли выдан ``UPDATE``.

    Спрашивается КАТАЛОГ, а не текст ревизии. Строчный ``grant update on t``
    Postgres раскладывает по ВСЕМ колонкам, и в ``column_privileges`` он
    выглядит ровно как колоночный «на всё»; различить их можно только счётом —
    поэтому узлы сравнивают МНОЖЕСТВО, а не проверяют вхождение. Форма и довод —
    ``test_migrations.py::_updatable_columns`` (ревизия ``0028``).
    """
    return {
        str(row[0])
        for row in conn.execute(
            "select column_name from information_schema.column_privileges"
            " where table_schema = 'app' and table_name = %s"
            "   and grantee = %s and privilege_type = 'UPDATE'",
            (table, APP_ROLE),
        )
    }


def _table_update(conn: psycopg.Connection[TupleRow], table: str) -> bool:
    """Выдан ли прикладной роли СТРОЧНЫЙ ``UPDATE`` на таблицу."""
    row = conn.execute(
        "select count(*) from information_schema.table_privileges"
        " where table_schema = 'app' and table_name = %s"
        "   and grantee = %s and privilege_type = 'UPDATE'",
        (table, APP_ROLE),
    ).fetchone()
    return row is not None and int(row[0]) > 0


# ---------------------------------------------------------------------------
# Задача 1: ревизия 0041 — колонки, колоночные гранты, проверенный откат
# ---------------------------------------------------------------------------


def test_schema_every_channel_table_carries_the_poll_success_column(
    db: psycopg.Connection[TupleRow],
) -> None:
    """У всех трёх таблиц есть ``last_success_at timestamptz``, nullable, БЕЗ умолчания.

    **Умолчание отсутствует намеренно, и это несущая половина узла.** ``null`` —
    объявленное значение «успеха ещё не было» (``P11-26``), а не «неизвестно».
    Умолчание ``now()`` сделало бы свежий контур выглядящим работающим до первого
    прогона опроса — то есть канал, который ни разу не опрашивался, получил бы
    дату последнего успеха из воздуха.
    """
    found = {table: _column(db, table) for table in TABLES}
    missing = sorted(table for table, column in found.items() if column is None)
    assert not missing, f"колонки {COLUMN} нет у таблиц: {', '.join(f'app.{t}' for t in missing)}"
    for table, column in found.items():
        assert column is not None
        data_type, is_nullable, default = column
        assert data_type == "timestamp with time zone", (
            f"app.{table}.{COLUMN}: тип {data_type}, а не timestamptz"
        )
        assert is_nullable == "YES", (
            f"app.{table}.{COLUMN} not null: «успеха ещё не было» стало невыразимо"
        )
        assert default is None, (
            f"app.{table}.{COLUMN} получила умолчание {default!r}: свежий контур "
            f"выглядел бы работающим до первого опроса"
        )


def test_grant_the_poll_success_column_is_granted_column_wise_and_not_row_wise(
    db: psycopg.Connection[TupleRow],
) -> None:
    """Право на величину — КОЛОНОЧНОЕ у всех трёх таблиц, и это предмет узла.

    Довод ревизии ``0026`` дословно: строчный ``update`` дал бы процессу право
    включить себе канал и подменить путь к секрету, и заметить это по флагам RLS
    нельзя — политика тенанта такую правку пропускает, тенант-то свой.

    Утверждений два, и одно без другого холосто. Равенство МНОЖЕСТВ колонок
    ловит строчный грант (он раскладывается на все колонки), а пустота
    ``table_privileges`` называет его прямо. Множество ДО ревизии —
    :data:`UPDATABLE_BEFORE`, замер каталога: у телефонии колоночный ``update``
    уже стоял на трёх колонках (ревизия ``0031``), и ревизия ``0041`` обязана
    добавить ровно одно имя, не тронув их.
    """
    row_wise = sorted(table for table in TABLES if _table_update(db, table))
    assert not row_wise, (
        f"прикладной роли выдан СТРОЧНЫЙ update: {', '.join(f'app.{t}' for t in row_wise)} — "
        f"процесс приёма получил право включить себе канал и подменить путь к секрету"
    )
    for table in TABLES:
        got = _updatable_columns(db, table)
        declared = UPDATABLE_AFTER[table] | UPDATABLE_LATER.get(table, frozenset())
        assert got == set(declared), (
            f"право update на app.{table} разошлось с объявленным: {sorted(got)} "
            f"вместо {sorted(declared)}"
        )


@pytest.mark.slow
def test_rollback_the_revision_returns_columns_and_grants_of_0040(migrated_db: str) -> None:
    """Контур, откатанный до ``0040``, — контур без величины и без права на неё.

    Проверяется ЗАПРОСОМ к каталогу — ``information_schema.columns`` и
    ``information_schema.column_privileges`` — а не отсутствием исключения на
    ``downgrade``: ревизия, чей ``downgrade`` оставляет колонку или право,
    объявляет откат существующим и им не является. Сверяется МНОЖЕСТВО прав до
    ревизии, а не пустота: откат, снявший заодно соседний ``last_seen_at``,
    сломал бы приём мессенджера и был бы зелёным под проверкой «новой колонки
    нет».

    Все утверждения стоят ПОСЛЕ последнего ``upgrade``: узел, упавший посередине
    цепочки, оставил бы недомигрированную базу всем последующим узлам сессии.
    """
    cfg = _alembic_config(migrated_db)
    try:
        command.downgrade(cfg, BEFORE_POLL_SUCCESS)
        with psycopg.connect(migrated_db, autocommit=True) as connection:
            rolled_columns = {table: _column(connection, table) for table in TABLES}
            rolled_grants = {table: _updatable_columns(connection, table) for table in TABLES}
    finally:
        command.upgrade(cfg, "head")

    assert schema_revision(migrated_db) == schema_head()
    left = sorted(table for table, column in rolled_columns.items() if column is not None)
    assert not left, f"откат 0041 оставил колонку {COLUMN} у: {left}"
    for table in TABLES:
        assert rolled_grants[table] == set(UPDATABLE_BEFORE[table]), (
            f"откат 0041 оставил права app.{table} не такими, как до ревизии: "
            f"{sorted(rolled_grants[table])} вместо {sorted(UPDATABLE_BEFORE[table])}"
        )

    with psycopg.connect(migrated_db, autocommit=True) as connection:
        restored = sorted(table for table in TABLES if _column(connection, table) is not None)
    assert restored == sorted(TABLES), f"повторный upgrade вернул колонку не всем: {restored}"


# ---------------------------------------------------------------------------
# Задача 2: три писателя — отмечают УСПЕШНЫЙ ОПРОС, а не приход записи
# ---------------------------------------------------------------------------

#: Момент «прошлого успеха», который отказавший прогон обязан оставить нетронутым.
#: Литерал, а не «час назад»: узел сравнивает РАВЕНСТВО, и значение от часов
#: прогона сделало бы его зависимым от того, когда его запустили.
EARLIER_SUCCESS: Final = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)


def _ingest_once(dsn: str) -> int:
    """Один проход почты ПРОДУКТОВОЙ командой ``corecrm ingest --once``. Код возврата.

    Форма — ``test_mail_ingest._ingest_pass``, но код ВОЗВРАЩАЕТСЯ, а не
    утверждается: проход идёт по ВСЕМ ящикам контура через дверь
    ``app.mailbox_list()``, и на контуре разработки рядом лежит ящик сида
    (``demo``, пароль в ``/run/secrets``, хосту не виден), который отказывает
    каждому проходу. Код — свойство прохода целиком, а предмет узлов — отметка
    ОДНОГО ящика.

    DSN — роли ПРИЛОЖЕНИЯ: колоночный грант проверяется тем же путём, каким его
    исполняет поставка; владелец прошёл бы и без гранта.
    """
    previous = os.environ.get("CORECRM_DATABASE_URL")
    os.environ["CORECRM_DATABASE_URL"] = dsn
    get_settings.cache_clear()
    try:
        return cli.main(["ingest", "--once"])
    finally:
        if previous is None:
            os.environ.pop("CORECRM_DATABASE_URL", None)
        else:
            os.environ["CORECRM_DATABASE_URL"] = previous
        get_settings.cache_clear()


def _register_mailbox(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    host: str,
    port: int,
    user: str,
    address: str,
    password_file: Path,
) -> uuid.UUID:
    """Строка ``app.mailbox`` ВЛАДЕЛЬЦЕМ — путь онбординга. Отметки у неё нет (``null``)."""
    mailbox_id = uuid.uuid4()
    conn.execute(
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
        "  smtp_port, address, username, password_file, folders)"
        " values (%s, %s, %s, %s, 'unencrypted', %s, 1025, %s, %s, %s, %s)",
        (
            mailbox_id,
            tenant_id,
            host,
            port,
            host,
            address,
            user,
            str(password_file),
            ["INBOX", "Sent"],
        ),
    )
    return mailbox_id


def _mailbox_mark(conn: psycopg.Connection[TupleRow], mailbox_id: uuid.UUID) -> datetime | None:
    row = conn.execute(f"select {COLUMN} from app.mailbox where id = %s", (mailbox_id,)).fetchone()
    assert row is not None, "строка ящика пропала"
    value: datetime | None = row[0]
    return value


def _cursor_aggregate(conn: psycopg.Connection[TupleRow], mailbox_id: uuid.UUID) -> datetime | None:
    """ПРЕДШЕСТВЕННИЦА величины у почты: ``max(mail_cursor.updated_at)`` (``11-PATTERNS``)."""
    row = conn.execute(
        "select max(updated_at) from app.mail_cursor where mailbox_id = %s", (mailbox_id,)
    ).fetchone()
    assert row is not None
    value: datetime | None = row[0]
    return value


def _closed_port() -> int:
    """Порт петли, на котором НИКТО не слушает: подключение к нему — живой отказ.

    Сокет занимает порт у ОС и тут же отдаёт его. Гонка «кто-то занял порт между
    закрытием и подключением» на петле прогона не встречается, а встретившись,
    дала бы громкий отказ узла, а не тихий зелёный.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


@pytest.mark.slow
def test_empty_mail_poll_moves_the_mark_where_the_cursor_aggregate_stands_still(
    domain: test_bus.Contour,
    dovecot_imap: DovecotImap,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
) -> None:
    """Половина первая ``CHAN-12``: прогон по ПУСТОМУ ящику величину ДВИГАЕТ.

    Ставится на почте, потому что именно там предшественница этого не умеет:
    ``max(app.mail_cursor.updated_at)`` двигается только продвижением курсора, то
    есть только приходом письма. Узел утверждает обе стороны на одном и том же
    втором прогоне по одному и тому же пустому ящику — отметка ушла вперёд,
    агрегат курсора стоит. Без второго утверждения узел не отличал бы новую
    величину от старой.

    Ящик живой (``dovecot_imap``), свежий пользователь — ни одного письма: у
    свежего maildir есть только ``INBOX``, ``Sent`` отсутствует объявленно.
    """
    user = f"poll-{domain.tenant_id.hex[:12]}"
    secret = tmp_path / "mail_password"
    secret.write_text(dovecot_imap.password, encoding="utf-8")
    mailbox_id = _register_mailbox(
        owner,
        domain.tenant_id,
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        user=user,
        address=f"{user}@corecrm.test",
        password_file=secret,
    )
    assert _mailbox_mark(owner, mailbox_id) is None, "у ящика до первого опроса уже есть успех"

    _ingest_once(app_role_url)
    first = _mailbox_mark(owner, mailbox_id)
    cursor_first = _cursor_aggregate(owner, mailbox_id)
    assert first is not None, (
        "опрос пустого ящика прошёл, а отметки нет: исправный ящик без писем "
        "выглядел бы молчащим — ровно то, что CHAN-12 запрещает"
    )

    _ingest_once(app_role_url)
    second = _mailbox_mark(owner, mailbox_id)
    cursor_second = _cursor_aggregate(owner, mailbox_id)

    assert second is not None and second > first, (
        f"второй прогон по пустому ящику не сдвинул отметку ({first} → {second}): "
        f"величина отмечает приход письма, а не успешный опрос"
    )
    assert cursor_second == cursor_first, (
        f"агрегат курсора сдвинулся без писем ({cursor_first} → {cursor_second}): "
        f"узел больше не показывает, чем новая величина отличается от предшественницы"
    )


@pytest.mark.slow
def test_failure_of_a_live_refused_connection_leaves_the_mail_mark_where_it_was(
    domain: test_bus.Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Половина вторая ``CHAN-12``: отказавший опрос величину НЕ двигает.

    Отказ ЖИВОЙ: ящик указывает на порт петли, где никто не слушает, и ОС
    отвечает на подключение отказом (``ConnectionRefusedError``). Подмена
    возвращаемого значения доказала бы, что код умеет не писать, и ничего не
    сказала бы о том, что настоящий отказ доходит до этой ветки. Что он дошёл
    именно до ветки ``MailboxUnavailable``, а не до «пароль не прочитан»,
    утверждается строкой процесса — пароль здесь читаем.

    Прежний успех сохраняется ЗНАЧЕНИЕМ: отказ не обязан стирать историю, он
    обязан её не дописывать.
    """
    secret = tmp_path / "mail_password"
    secret.write_text("any-password", encoding="utf-8")
    address = f"refused-{domain.tenant_id.hex[:12]}@corecrm.test"
    mailbox_id = _register_mailbox(
        owner,
        domain.tenant_id,
        host="127.0.0.1",
        port=_closed_port(),
        user="refused",
        address=address,
        password_file=secret,
    )
    owner.execute(
        f"update app.mailbox set {COLUMN} = %s where id = %s", (EARLIER_SUCCESS, mailbox_id)
    )

    code = _ingest_once(app_role_url)
    said = capsys.readouterr().out

    assert code == 1, f"проход с недоступным ящиком вернул {code}: отказ не дошёл до кода"
    assert f"ящик {address} недоступен" in said, (
        f"отказ подключения не дошёл до ветки MailboxUnavailable — узел мерил бы "
        f"не тот отказ: {said!r}"
    )
    assert _mailbox_mark(owner, mailbox_id) == EARLIER_SUCCESS, (
        "отказавший опрос сдвинул отметку успеха: молчащий ящик выглядел бы работающим"
    )


# ---------------------------------------------------------------------------
# План 11-24 (D-11-05): отказ одного ящика остаётся в ЕГО границе
# ---------------------------------------------------------------------------

#: Неверный пароль сломанного ящика. ASCII намеренно: ``imaplib`` кодирует
#: аргументы команды в ASCII, и кириллица уронила бы вход ``UnicodeEncodeError``
#: ДО сервера, то есть узел мерил бы не отказ входа, а отказ кодировки.
WRONG_PASSWORD: Final = "wrong-password-11-24"

#: Метка текста исключения в N2 и N3. Кириллица — чтобы её нельзя было спутать
#: со словом драйвера, и чтобы поиск метки в выводе не дал ложного совпадения.
FAILURE_LABEL: Final = "узел 11-24: отказ ящика"

#: Срок от взвода флага до возврата цикла в N3, секунд — ТРЕТЬ паузы цикла
#: (WR-74 ревью фазы 11). Пауза проверяет флаг раз в секунду
#: (``_INGEST_POLL_SECONDS`` шагами по 1 с), но на обратный путь остаётся выход из
#: ``_ingest_cycles``, ``await database.close()``, разбор ``asyncio.run`` и возврат из
#: ``cli.main``, а стенные часы этого бокса разбегаются втрое между соседними
#: прогонами (``test_auth.py``, фикстура ``verify_calls``). Прежние 2 с краснели
#: «через 2.4 с» при исправной паузе. Треть паузы по-прежнему отличает «цикл слушает
#: флаг» от «спит все 30 с», а цену закрытия пула предметом узла не делает.
RETURN_AFTER_FLAG_SECONDS: Final = cli._INGEST_POLL_SECONDS / 3


def _after_flag(elapsed: float | None) -> str:
    """Слово исхода «возврат после флага» — одно место правила для узла и его отказа."""
    if elapsed is None:
        return "флаг не взведён до возврата"
    if elapsed <= RETURN_AFTER_FLAG_SECONDS:
        return "не позже трети паузы"
    return f"через {elapsed:.1f} с"


def _pass_outcome(dsn: str) -> str:
    """Исход прохода СТРОКОЙ: «вернул N» либо «поднял Тип».

    Исключение не выходит из узла, а становится частью исхода (форма ``11-23``):
    упавшее первым не прячет остальное — отметки, журнал и вкладку.
    """
    try:
        return f"вернул {_ingest_once(dsn)}"
    except Exception as raised:
        return f"поднял {type(raised).__name__}"


def _moved(mark: datetime | None) -> str | None:
    """Отметка исправного ящика: ``None`` — не опрошен, иначе «сдвинута»."""
    return None if mark is None else "сдвинута"


def _ordered_pair(
    first: test_auth.Contour, second: test_auth.Contour
) -> tuple[test_auth.Contour, test_auth.Contour]:
    """Два контура в порядке ``app.mailbox_list()`` — ``order by m.tenant_id, m.id``."""
    earlier, later = sorted((first, second), key=lambda laid: laid.tenant_id)
    return earlier, later


def _listed_order(conn: psycopg.Connection[TupleRow], *ids: uuid.UUID) -> list[uuid.UUID]:
    """Порядок названных ящиков в выдаче ``app.mailbox_list()``, прочитанной владельцем."""
    return [row[0] for row in conn.execute("select id from app.mailbox_list()") if row[0] in ids]


async def _error_groups(
    database: Database, of: test_auth.Contour, now: datetime
) -> list[tuple[str, str, int]]:
    """Группы ошибок вкладки «Здоровье» контура ``of`` — ``(component, code, repeats)``."""
    view = await test_contour_health._view(database, of, now=now)
    return [(group.component, group.code, group.repeats) for group in view.errors]


@pytest.mark.slow
async def test_a_refused_login_of_one_mailbox_stays_in_its_bounds_and_in_its_own_journal(
    contour: test_auth.Contour,
    neighbour: test_auth.Contour,
    dovecot_imap: DovecotImap,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    app_role_url: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """N1 — закрывающий узел ``D-11-05``, форма владельца дословно.

    Два ящика у двух тенантов на ЖИВОМ Dovecot: первый с неверным паролем, второй
    исправный и пустой. После ``ingest --once`` у второго отметка сдвинута, у
    первого нет, код прохода 1. Сломанный ящик кладётся тенанту, который РАНЬШЕ в
    выдаче ``app.mailbox_list()``: только так дефект оставляет второй ящик
    неопрошенным, а не просто роняет процесс после него. Это утверждается
    предпосылкой до прохода.

    Сверх формы владельца: отказ виден администратору СВОЕГО контура — строкой
    журнала и группой вкладки, — а у соседа строк и групп ноль. И вторая половина:
    код лечимый. Первый проход после исправления файла пароля ставит отметку, и
    строк журнала не прибавляется — успех строк не пишет.
    """
    broken_of, sound_of = _ordered_pair(contour, neighbour)
    broken_user = f"refused-{broken_of.tenant_id.hex[:12]}"
    sound_user = f"sound-{sound_of.tenant_id.hex[:12]}"
    broken_address = f"{broken_user}@corecrm.test"
    broken_secret = tmp_path / "broken_password"
    broken_secret.write_text(WRONG_PASSWORD, encoding="utf-8")
    sound_secret = tmp_path / "sound_password"
    sound_secret.write_text(dovecot_imap.password, encoding="utf-8")
    broken_id = _register_mailbox(
        owner,
        broken_of.tenant_id,
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        user=broken_user,
        address=broken_address,
        password_file=broken_secret,
    )
    sound_id = _register_mailbox(
        owner,
        sound_of.tenant_id,
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        user=sound_user,
        address=f"{sound_user}@corecrm.test",
        password_file=sound_secret,
    )
    owner.execute(
        f"update app.mailbox set {COLUMN} = %s where id = %s", (EARLIER_SUCCESS, broken_id)
    )
    assert _listed_order(owner, broken_id, sound_id) == [broken_id, sound_id], (
        "сломанный ящик в выдаче app.mailbox_list() не раньше исправного: узел не "
        "отличил бы «второй ящик не опрошен» от «процесс упал после него»"
    )

    passed = await asyncio.to_thread(_pass_outcome, app_role_url)
    said = capsys.readouterr().out
    now = test_contour_health._db_now(owner)
    outcome = {
        "проход": passed,
        "отметка сломанного": _mailbox_mark(owner, broken_id),
        "отметка исправного": _moved(_mailbox_mark(owner, sound_id)),
        "журнал сломанного": test_contour_journal._rows_of(owner, broken_of.tenant_id),
        "журнал исправного": test_contour_journal._rows_of(owner, sound_of.tenant_id),
        "вкладка сломанного": await _error_groups(database, broken_of, now),
        "вкладка исправного": await _error_groups(database, sound_of, now),
        "строка процесса": any(
            broken_address in line and "mail.login_refused" in line for line in said.splitlines()
        ),
    }
    assert outcome == {
        "проход": "вернул 1",
        "отметка сломанного": EARLIER_SUCCESS,
        "отметка исправного": "сдвинута",
        "журнал сломанного": [("ingest", "mail.login_refused")],
        "журнал исправного": [],
        "вкладка сломанного": [("ingest", "mail.login_refused", 1)],
        "вкладка исправного": [],
        "строка процесса": True,
    }, f"исход первого прохода: {outcome}; вывод процесса: {said!r}"

    broken_secret.write_text(dovecot_imap.password, encoding="utf-8")
    await asyncio.to_thread(_pass_outcome, app_role_url)
    healed = _mailbox_mark(owner, broken_id)
    cured = {
        "отметка сломанного позже прежней": healed is not None and healed > EARLIER_SUCCESS,
        "строк журнала сломанного": len(test_contour_journal._rows_of(owner, broken_of.tenant_id)),
    }
    assert cured == {
        "отметка сломанного позже прежней": True,
        "строк журнала сломанного": 1,
    }, f"половина излечения: {cured}; отметка {healed}"


@pytest.mark.slow
async def test_any_other_failure_of_one_mailbox_stays_in_its_bounds_and_its_text_stays_inside(
    contour: test_auth.Contour,
    neighbour: test_auth.Contour,
    dovecot_imap: DovecotImap,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N2 — иной НЕтранспортный отказ одного ящика тоже в его границе (довод ``tgingest``).

    Оба ящика с верным паролем на живом Dovecot; отказывает обход папок ПЕРВОГО
    тенанта — ``RuntimeError`` с русской меткой. Ящик второго опрошен, у первого
    строка журнала ``unexpected``, у второго ничего. Текста исключения нет ни в
    выводе процесса, ни в одном значении лога: там бывает DSN и текст сервера.
    Что шпион видел строку ``ingest.mailbox.failed`` — предпосылка: без неё
    отсутствие метки в логе ничего не значило бы.
    """
    first_of, second_of = _ordered_pair(contour, neighbour)
    second_id = uuid.UUID(int=0)
    for laid in (first_of, second_of):
        user = f"other-{laid.tenant_id.hex[:12]}"
        secret = tmp_path / f"password-{user}"
        secret.write_text(dovecot_imap.password, encoding="utf-8")
        registered = _register_mailbox(
            owner,
            laid.tenant_id,
            host=dovecot_imap.host,
            port=dovecot_imap.port,
            user=user,
            address=f"{user}@corecrm.test",
            password_file=secret,
        )
        if laid is second_of:
            second_id = registered

    original_folder = cli._ingest_folder

    async def refusing_folder(*args: Any, **kwargs: Any) -> None:
        box = args[2]
        if box.tenant_id == first_of.tenant_id:
            raise RuntimeError(FAILURE_LABEL)
        await original_folder(*args, **kwargs)

    spy = test_contour_journal._LogSpy()
    monkeypatch.setattr(cli, "_ingest_folder", refusing_folder)
    monkeypatch.setattr(cli, "log", spy)

    passed = await asyncio.to_thread(_pass_outcome, app_role_url)
    captured = capsys.readouterr()
    said = captured.out + captured.err
    outcome = {
        "проход": passed,
        "отметка второго": _moved(_mailbox_mark(owner, second_id)),
        "журнал первого": test_contour_journal._rows_of(owner, first_of.tenant_id),
        "журнал второго": test_contour_journal._rows_of(owner, second_of.tenant_id),
        "лог ingest.mailbox.failed": [
            line.get("code") for line in spy.lines if line["event"] == "ingest.mailbox.failed"
        ],
        "метка в выводе процесса": FAILURE_LABEL in said,
        "метка в логе": any(
            FAILURE_LABEL in str(value) for line in spy.lines for value in line.values()
        ),
    }
    assert outcome == {
        "проход": "вернул 1",
        "отметка второго": "сдвинута",
        "журнал первого": [("ingest", "unexpected")],
        "журнал второго": [],
        "лог ingest.mailbox.failed": ["unexpected"],
        "метка в выводе процесса": False,
        "метка в логе": False,
    }, f"исход: {outcome}; лог: {spy.lines}"


def _only_mailbox(of: test_auth.Contour, password_file: Path) -> cli._MailboxRow:
    """Единственный ящик контура ``of`` — подставляется вместо выдачи ``app.mailbox_list()``.

    Хост и порт не значат ничего: ``open_mailbox`` в узлах подменён, сети нет
    (N3, R2–R4). Прибор общий, потому что форма повторяется четырежды, а второй
    дом одной формы разошёлся бы с первым молча.
    """
    return cli._MailboxRow(
        id=uuid.uuid4(),
        tenant_id=of.tenant_id,
        imap_host="127.0.0.1",
        imap_port=9,
        imap_security="unencrypted",
        address=f"only-{of.tenant_id.hex[:12]}@corecrm.test",
        username="only",
        password_file=str(password_file),
        folders=("INBOX",),
    )


class _Knocks:
    """Попытки единственного ящика по ``time.monotonic()`` и флаг останова после N-й.

    Таймер взводит флаг через ``delay`` с после попытки ``flag_after``, а не от
    старта процесса: открытие базы и баннер окна не съедают.
    """

    def __init__(self, *, flag_after: int, delay: float) -> None:
        self.flag = threading.Event()
        self.at: list[float] = []
        self.flagged_at: list[float] = []
        self._flag_after = flag_after
        self._delay = delay
        self._timers: list[threading.Timer] = []

    def knock(self) -> None:
        self.at.append(time.monotonic())
        if len(self.at) == self._flag_after:
            timer = threading.Timer(self._delay, self._raise)
            self._timers.append(timer)
            timer.start()

    def _raise(self) -> None:
        self.flagged_at.append(time.monotonic())
        self.flag.set()

    def gaps(self) -> list[float]:
        """Зазоры между соседними попытками, секунд."""
        return [later - earlier for earlier, later in itertools.pairwise(self.at)]

    def cancel(self) -> None:
        for timer in self._timers:
            timer.cancel()


def _serve_ingest(app_role_url: str) -> tuple[str, float]:
    """``cli.main(["ingest"])`` под ролью приложения: исход строкой и момент возврата.

    Вход устойчивый — подпись ``_ingest_cycles`` на узлы не влияет. Исключение
    становится частью исхода (форма ``11-23``), а не уходит из узла.
    """
    previous = os.environ.get("CORECRM_DATABASE_URL")
    os.environ["CORECRM_DATABASE_URL"] = app_role_url
    get_settings.cache_clear()
    try:
        try:
            code = cli.main(["ingest"])
        except Exception as raised:
            return f"поднял {type(raised).__name__}", time.monotonic()
        return f"вернул {code}", time.monotonic()
    finally:
        if previous is None:
            os.environ.pop("CORECRM_DATABASE_URL", None)
        else:
            os.environ["CORECRM_DATABASE_URL"] = previous
        get_settings.cache_clear()


async def _serve_the_only_mailbox(
    app_role_url: str,
    row: cli._MailboxRow,
    knocks: _Knocks,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, float]:
    """Цикл приёма над одним подставленным ящиком до флага ``knocks``; таймеры гасятся всегда."""

    async def only_box(_db: Any) -> list[cli._MailboxRow]:
        return [row]

    monkeypatch.setattr(cli, "_install_stop_flag", lambda: knocks.flag)
    monkeypatch.setattr(cli, "_ingest_mailboxes", only_box)
    try:
        return await asyncio.to_thread(_serve_ingest, app_role_url)
    finally:
        knocks.cancel()


@pytest.mark.slow
async def test_a_contained_failure_of_the_only_mailbox_waits_a_poll_before_the_next_try(
    contour: test_auth.Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N3 — у единственного ящика удержанный отказ не даёт горячего цикла.

    Вход устойчивый — ``cli.main(["ingest"])``, — так что подпись
    ``_ingest_cycles`` на узел не влияет. Ящик один и подставлен
    (``_ingest_mailboxes``), а ``open_mailbox`` отказывает СРАЗУ, без сети:
    число попыток не зависит ни от ОС, ни от сокета (отказ подключения к
    закрытому порту на этом ящике стоит около 2 с, и узел по сокету ничего бы
    не различил). Флаг останова взводит таймер через 3 с после ПЕРВОЙ попытки —
    открытие базы и баннер окна не съедают. Без паузы за 3 с прошли бы сотни
    попыток и сотни строк журнала; с паузой — одна, и возврат приходит не позже
    трети паузы после флага (``RETURN_AFTER_FLAG_SECONDS``, довод там).
    """
    secret = tmp_path / "mail_password"
    secret.write_text("any-password", encoding="utf-8")
    knocks = _Knocks(flag_after=1, delay=3.0)

    def refusing_open(_config: Any) -> Any:
        knocks.knock()
        raise RuntimeError(FAILURE_LABEL)

    monkeypatch.setattr(imap_client, "open_mailbox", refusing_open)
    passed, returned_at = await _serve_the_only_mailbox(
        app_role_url, _only_mailbox(contour, secret), knocks, monkeypatch
    )

    flagged_at = knocks.flagged_at
    elapsed = None if not flagged_at or flagged_at[0] > returned_at else returned_at - flagged_at[0]
    after_flag = _after_flag(elapsed)
    outcome = {
        "проход": passed,
        "попыток": len(knocks.at),
        "журнал": test_contour_journal._rows_of(owner, contour.tenant_id),
        "возврат после флага": after_flag,
    }
    assert outcome == {
        "проход": "вернул 0",
        "попыток": 1,
        "журнал": [("ingest", "unexpected")],
        "возврат после флага": "не позже трети паузы",
    }, f"исход: {outcome}; от флага до возврата, с: {elapsed}"


# ---------------------------------------------------------------------------
# План 11-28 (D-11-41, решение владельца 11): пауза переподключения
# единственного ящика 1 → 30 с, успех её сбрасывает
# ---------------------------------------------------------------------------

#: Окно R2 и R3, секунд от ПЕРВОЙ попытки до флага. Попытки при паузе 1, 2, 4 …
#: приходят в 0, 1 и 3 с; 3.5 с — середина между третьей попыткой и четвёртой
#: (была бы в 7 с), так что ни дрожь сна, ни закрытие пула исход не сдвигают.
RECONNECT_WINDOW_SECONDS: Final = 3.5

#: Насколько зазор между попытками может быть КОРОЧЕ паузы, секунд. Сон не бывает
#: короче заказанного, но цикл событий будит таймер с точностью часов ОС (на
#: Windows около 16 мс раньше срока): запас вдесятеро больше этой дрожи и
#: вшестеро меньше самой короткой паузы.
SLEEP_SLACK_SECONDS: Final = 0.15

#: Метка транспортного отказа R2 и R4 — в духе текста адаптера, без слов сервера.
GONE_LABEL: Final = "узел 11-28: соединение потеряно"


def _short_of(knocks: _Knocks, expected: list[int]) -> list[float]:
    """Зазоры короче ожидаемой паузы больше чем на ``SLEEP_SLACK_SECONDS``, с округлением до мс."""
    return [
        round(gap, 3)
        for gap, want in zip(knocks.gaps(), expected, strict=False)
        if gap < want - SLEEP_SLACK_SECONDS
    ]


def test_the_reconnect_pause_of_the_only_mailbox_doubles_from_a_second_up_to_the_poll() -> None:
    """R1 — пауза переподключения: ноль без отказа, затем 1, 2, 4, 8, 16 с и потолок 30 с.

    Форма решения владельца 11 (``11-CONTEXT.md``) числами. Месяц отказов подряд
    (86 400 витков по 30 с) — та же пауза потолка: счёт растёт всё время отказа,
    а пауза — нет.

    Третье число — порог, после которого обрыв IDLE считается обычным и сбрасывает
    счёт (WR-G01 ревью закрытия разрыва): интервал опроса. R4 подменяет порог, чтобы
    не ждать 30 с, поэтому само значение держит этот узел — порог в час растянул бы
    обычный обрыв до потолка паузы, а порог в ноль вернул бы вход раз в секунду.
    """
    outcome = {
        "первые восемь": [cli._ingest_reconnect_pause(streak) for streak in range(0, 8)],
        "через месяц отказов": cli._ingest_reconnect_pause(86_400),
        "IDLE доказал соединение, прожив, с": cli._INGEST_IDLE_PROVEN_SECONDS,
    }
    assert outcome == {
        "первые восемь": [0, 1, 2, 4, 8, 16, 30, 30],
        "через месяц отказов": 30,
        "IDLE доказал соединение, прожив, с": 30,
    }, f"исход: {outcome}"


@pytest.mark.slow
async def test_a_transport_refusal_of_the_only_mailbox_reconnects_after_one_then_two_seconds(
    contour: test_auth.Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2 — транспортный отказ единственного ящика переподключается через 1, затем 2 с.

    ``open_mailbox`` поднимает ``MailboxUnavailable`` сразу — тот же тип, в
    который адаптер переводит отказ сокета, обрыв и временный отказ входа
    ``[UNAVAILABLE]`` (``11-24``). До плана ветка переподключалась горячим
    циклом (``D-11-41``). Строк журнала у этой ветки нет: граница ``D-11-16``.
    """
    secret = tmp_path / "mail_password"
    secret.write_text("any-password", encoding="utf-8")
    knocks = _Knocks(flag_after=1, delay=RECONNECT_WINDOW_SECONDS)

    def unavailable_open(_config: Any) -> Any:
        knocks.knock()
        raise imap_client.MailboxUnavailable(GONE_LABEL)

    monkeypatch.setattr(imap_client, "open_mailbox", unavailable_open)
    passed, _ = await _serve_the_only_mailbox(
        app_role_url, _only_mailbox(contour, secret), knocks, monkeypatch
    )

    outcome = {
        "проход": passed,
        "попыток": len(knocks.at),
        "зазоры": [round(gap) for gap in knocks.gaps()],
        "короче паузы": _short_of(knocks, [1, 2]),
        "журнал": test_contour_journal._rows_of(owner, contour.tenant_id),
    }
    assert outcome == {
        "проход": "вернул 0",
        "попыток": 3,
        "зазоры": [1, 2],
        "короче паузы": [],
        "журнал": [],
    }, f"попыток {len(knocks.at)}; первые зазоры, с: {knocks.gaps()[:6]}"


@pytest.mark.slow
async def test_an_unreadable_password_of_the_only_mailbox_is_retried_after_one_then_two_seconds(
    contour: test_auth.Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3 — нечитаемый файл пароля единственного ящика перечитывается через 1, затем 2 с.

    Файла нет вовсе — ``_ingest_password`` отдаёт ``None``, и до ``open_mailbox``
    виток не доходит. Попытки считает обёртка, зовущая НАСТОЯЩЕЕ чтение файла:
    подмена возвращаемого значения доказала бы, что цикл умеет ждать, но не что
    настоящий нечитаемый файл доходит до этой ветки.
    """
    missing = tmp_path / "no-such-password-file"
    knocks = _Knocks(flag_after=1, delay=RECONNECT_WINDOW_SECONDS)
    read_password = cli._ingest_password
    opened: list[object] = []

    def counted_password(path: str) -> str | None:
        knocks.knock()
        return read_password(path)

    def recorded_open(config: Any) -> Any:
        opened.append(config)
        raise imap_client.MailboxUnavailable(GONE_LABEL)

    monkeypatch.setattr(cli, "_ingest_password", counted_password)
    monkeypatch.setattr(imap_client, "open_mailbox", recorded_open)
    passed, _ = await _serve_the_only_mailbox(
        app_role_url, _only_mailbox(contour, missing), knocks, monkeypatch
    )

    outcome = {
        "проход": passed,
        "попыток": len(knocks.at),
        "открытий ящика": len(opened),
        "зазоры": [round(gap) for gap in knocks.gaps()],
        "короче паузы": _short_of(knocks, [1, 2]),
        "журнал": test_contour_journal._rows_of(owner, contour.tenant_id),
    }
    assert outcome == {
        "проход": "вернул 0",
        "попыток": 3,
        "открытий ящика": 0,
        "зазоры": [1, 2],
        "короче паузы": [],
        "журнал": [],
    }, f"попыток {len(knocks.at)}; первые зазоры, с: {knocks.gaps()[:6]}"


class _IdleBreaks:
    """Двойник сессии, чей IDLE рвётся: ``idle_wait`` поднимает ``MailboxUnavailable``.

    Так адаптер отдаёт обрыв IDLE (Pitfall 3): молча умерший сокет, NAT, перезагрузка
    сервера — самый частый транспортный отказ единственного ящика. ``lived`` — сколько
    секунд IDLE живёт до обрыва: ноль — сервер или прокси рвёт соединение на самой
    команде IDLE (``BYE`` в ответ на неё, предел соединений учётки), больше нуля —
    обычный обрыв после ожидания.
    """

    def __init__(self, *, lived: float = 0.0) -> None:
        self._lived = lived

    def idle_wait(self, *_args: Any, **_kwargs: Any) -> bool:
        if self._lived:
            time.sleep(self._lived)
        raise imap_client.MailboxUnavailable(GONE_LABEL)


#: Порог «IDLE доказал соединение» в R4, секунд, вместо интервала опроса: узел не
#: ждёт 30 с. Значение порога в коде держит R1.
IDLE_PROVEN_IN_NODE_SECONDS: Final = 0.1

#: Сколько IDLE живёт до обрыва в R4, секунд: втрое выше порога узла, так что ни
#: дрожь сна, ни часы ОС обычный обрыв в мгновенный не переводят, и втрое ниже
#: половины секунды, так что округлённый зазор остаётся паузой, а не паузой плюс IDLE.
IDLE_LIVED_SECONDS: Final = 0.3


def _quiet_folders(monkeypatch: pytest.MonkeyPatch, marks: list[uuid.UUID]) -> None:
    """Папки, правила шума и отметка — без базы: предмет R4 и R5 пауза, а не запись.

    Запись отметки держат узлы ``11-03`` выше; здесь отметка только считается.
    """

    async def no_rules(_db: Any, _tenant_id: uuid.UUID) -> tuple[()]:
        return ()

    async def walked_folder(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def counted_mark(_db: Any, box: cli._MailboxRow) -> None:
        marks.append(box.id)

    monkeypatch.setattr(cli, "_ingest_noise_rules", no_rules)
    monkeypatch.setattr(cli, "_ingest_folder", walked_folder)
    monkeypatch.setattr(cli, "_ingest_mark_polled", counted_mark)


@pytest.mark.slow
async def test_a_successful_poll_resets_the_pause_and_a_broken_idle_reconnects_after_a_second(
    contour: test_auth.Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R4 — соединение, доказавшее себя, сбрасывает паузу, и обычный обрыв IDLE стоит секунду.

    Попытки 1 и 2 — ``MailboxUnavailable`` (паузы 1 и 2 с). Попытка 3 — успех:
    папки обойдены, отметка успеха поставлена, затем IDLE живёт дольше порога и
    рвётся. Соединение доказало себя — счёт сброшен, обрыв дал ему 1, и попытка 4
    приходит через секунду после обрыва, а не через 4 с. Без сброса обычный обрыв
    после долгого отказа стоил бы человеку до 30 с задержки писем.

    С WR-G01 ревью закрытия разрыва успеха ОПРОСА для сброса мало: IDLE должен
    прожить порог ``_INGEST_IDLE_PROVEN_SECONDS`` (R1 держит его значение, узел его
    подменяет — ждать 30 с узлу незачем). Мгновенный обрыв — R5.
    """
    secret = tmp_path / "mail_password"
    secret.write_text("any-password", encoding="utf-8")
    knocks = _Knocks(flag_after=4, delay=0.5)
    marks: list[uuid.UUID] = []

    @contextmanager
    def idle_breaking() -> Iterator[_IdleBreaks]:
        yield _IdleBreaks(lived=IDLE_LIVED_SECONDS)

    def flaky_open(_config: Any) -> Any:
        knocks.knock()
        if len(knocks.at) == 3:
            return idle_breaking()
        raise imap_client.MailboxUnavailable(GONE_LABEL)

    monkeypatch.setattr(imap_client, "open_mailbox", flaky_open)
    monkeypatch.setattr(cli, "_INGEST_IDLE_PROVEN_SECONDS", IDLE_PROVEN_IN_NODE_SECONDS)
    _quiet_folders(monkeypatch, marks)
    passed, _ = await _serve_the_only_mailbox(
        app_role_url, _only_mailbox(contour, secret), knocks, monkeypatch
    )

    # Третий зазор несёт и жизнь IDLE: пауза отсчитывается от обрыва, а не от входа.
    expected = [1, 2, 1]
    outcome = {
        "проход": passed,
        "попыток": len(knocks.at),
        "зазоры": [round(gap) for gap in knocks.gaps()],
        "короче паузы": _short_of(knocks, expected),
        "отметок успеха": len(marks),
        "журнал": test_contour_journal._rows_of(owner, contour.tenant_id),
    }
    assert outcome == {
        "проход": "вернул 0",
        "попыток": 4,
        "зазоры": expected,
        "короче паузы": [],
        "отметок успеха": 1,
        "журнал": [],
    }, f"попыток {len(knocks.at)}; первые зазоры, с: {knocks.gaps()[:6]}"


#: Витков R5 подряд: успешный опрос, затем IDLE умирает сразу. Пауза доходит до
#: потолка на шестом, седьмой показывает, что потолок держится.
IDLE_DEATHS: Final = 7


@pytest.mark.slow
async def test_an_idle_dying_at_once_after_every_successful_poll_still_doubles_the_pause(
    contour: test_auth.Contour,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R5 — опрос удаётся, а IDLE умирает сразу, и так раз за разом: пауза растёт до 30 с.

    WR-G01 ревью закрытия разрыва. Сервер или прокси, отвечающий ``BYE`` на
    команду IDLE (а также — предел соединений учётки, балансировщик с коротким
    сроком простоя), даёт на каждом витке успешный опрос и мгновенный обрыв. Пока
    сброс давал любой дошедший до отметки опрос, счёт всегда равнялся 1, пауза —
    1 с, и единственный ящик входил к провайдеру раз в секунду бесконечно: около
    86 400 входов в сутки, повод заблокировать учётку. Отметка успеха при этом
    двигалась каждую секунду, и вкладка показывала «Работает».

    Узел меряет, КАКУЮ паузу цикл просит у :func:`cli._ingest_reconnect_pause`, а
    не спит её: семь пауз настоящим сном — минута узла. Подмена отдаёт ноль и на
    седьмом вызове взводит флаг останова. Что цикл спит ровно попрошенное, держат
    R2–R4: у них та же строка цикла и настоящие зазоры. Значения самой функции —
    R1. Таймер ``knocks`` здесь страховка: он поднимет флаг, если цикл всё же
    откроет ящик в восьмой раз.
    """
    secret = tmp_path / "mail_password"
    secret.write_text("any-password", encoding="utf-8")
    knocks = _Knocks(flag_after=IDLE_DEATHS + 1, delay=0.0)
    marks: list[uuid.UUID] = []
    asked: list[int] = []
    pause_of = cli._ingest_reconnect_pause

    @contextmanager
    def idle_dying() -> Iterator[_IdleBreaks]:
        yield _IdleBreaks()

    def polled_open(_config: Any) -> Any:
        knocks.knock()
        return idle_dying()

    def recorded_pause(streak: int) -> int:
        asked.append(pause_of(streak))
        if len(asked) == IDLE_DEATHS:
            knocks.flag.set()
        return 0

    monkeypatch.setattr(imap_client, "open_mailbox", polled_open)
    monkeypatch.setattr(cli, "_ingest_reconnect_pause", recorded_pause)
    _quiet_folders(monkeypatch, marks)
    passed, _ = await _serve_the_only_mailbox(
        app_role_url, _only_mailbox(contour, secret), knocks, monkeypatch
    )

    outcome = {
        "проход": passed,
        "попыток": len(knocks.at),
        "отметок успеха": len(marks),
        "паузы, которые цикл попросил": asked,
        "журнал": test_contour_journal._rows_of(owner, contour.tenant_id),
    }
    assert outcome == {
        "проход": "вернул 0",
        "попыток": IDLE_DEATHS,
        "отметок успеха": IDLE_DEATHS,
        "паузы, которые цикл попросил": [1, 2, 4, 8, 16, 30, 30],
        "журнал": [],
    }, f"исход: {outcome}"


@pytest.mark.slow
def test_a_refused_login_leaves_the_adapter_as_its_own_type_with_the_socket_closed(
    dovecot_imap: DovecotImap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N4 — адаптер переводит отказ входа в свой тип и закрывает соединение.

    Отказ ЖИВОЙ: неверный пароль на настоящем Dovecot. Шпион стоит на
    ``imaplib.IMAP4.shutdown`` и зовёт оригинал; он нечувствителен к способу
    закрытия — ``IMAP4.logout`` сам зовёт ``shutdown``. Сокет отказавшего входа,
    который никто не закрыл, — соединение на каждый проход (T-11-24-06).
    """
    closed: list[object] = []
    original_shutdown = imaplib.IMAP4.shutdown

    def spying_shutdown(self: imaplib.IMAP4) -> None:
        closed.append(self)
        original_shutdown(self)

    monkeypatch.setattr(imaplib.IMAP4, "shutdown", spying_shutdown)
    config = imap_client.MailboxConfig(
        host=dovecot_imap.host,
        port=dovecot_imap.port,
        security="unencrypted",
        username=f"n4-{uuid.uuid4().hex[:12]}",
        password=WRONG_PASSWORD,
    )
    raised: BaseException | None = None
    try:
        with imap_client.open_mailbox(config):
            pass
    except Exception as failure:
        raised = failure
    outcome = {
        "тип": "не поднял"
        if raised is None
        else f"{type(raised).__module__}.{type(raised).__qualname__}",
        "shutdown": len(closed),
        "пароль в тексте": raised is not None and WRONG_PASSWORD in str(raised),
    }
    assert outcome == {
        "тип": "corecrm.adapters.imap_client.MailboxLoginRefused",
        "shutdown": 1,
        "пароль в тексте": False,
    }, f"исход: {outcome}; текст: {raised!s}"


def test_a_login_refusal_is_read_from_its_rfc_5530_code_and_keeps_no_server_words() -> None:
    """N5 — разбор отказа входа: ``[UNAVAILABLE]`` транспортный, прочее — учётные данные.

    Отказ строится конструктором ``imap_tools`` с ответом сервера, как его кладёт
    ``check_command_status``. Временный отказ подсистемы (RFC 5530
    ``[UNAVAILABLE]``) не имеет права получить причину, велящую править пароль
    (T-11-24-07). Слова сервера проверяются С УЧЁТОМ регистра: сохранённый атом
    ``AUTHENTICATIONFAILED`` содержит ``FAILED``, и это разрешено — атом есть
    машинный код протокола, а не свободный текст.
    """
    refusal = imap_client._login_refusal
    refused = refusal(
        MailboxLoginError((b"NO", [b"[AUTHENTICATIONFAILED] Authentication failed."]), "OK")
    )
    unavailable = refusal(
        MailboxLoginError((b"NO", [b"[UNAVAILABLE] Temporary authentication failure."]), "OK")
    )
    texts = (str(refused), str(unavailable))
    outcome = {
        "AUTHENTICATIONFAILED": type(refused).__name__,
        "атом в тексте": "AUTHENTICATIONFAILED" in str(refused),
        "UNAVAILABLE": type(unavailable).__name__,
        "слова сервера": sorted(
            {word for word in ("failed", "Temporary") for text in texts if word in text}
        ),
    }
    assert outcome == {
        "AUTHENTICATIONFAILED": "MailboxLoginRefused",
        "атом в тексте": True,
        "UNAVAILABLE": "MailboxUnavailable",
        "слова сервера": [],
    }, f"исход: {outcome}; тексты: {texts}"


def _channel_marks(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> tuple[datetime | None, datetime | None]:
    """``(last_seen_at, last_success_at)`` строки канала мессенджера тенанта."""
    row = conn.execute(
        f"select last_seen_at, {COLUMN} from app.messenger_channel"
        " where tenant_id = %s and channel = 'telegram'",
        (tenant_id,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


@pytest.mark.slow
async def test_writer_of_the_messenger_marks_an_empty_answer_as_a_successful_poll(
    database: Any, owner: psycopg.Connection[TupleRow], channel: Any
) -> None:
    """Мессенджер: платформа ответила пустым списком — опрос удался, величина ставится.

    Платформа подставная (``httpx.MockTransport``): живой Bot API в полосе
    недостижим по построению — та же граница, что у ``test_messenger_processes``.
    """
    platform = test_messenger_processes.FakePlatform([])
    await cli._tgingest_pass(
        database,
        rows=await test_messenger_processes._rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )

    seen, success = _channel_marks(owner, channel.tenant_id)
    assert seen is not None, "платформа ответила, а отметки ответа нет"
    assert success is not None, (
        "опрос канала завершился без отказа и без апдейтов, а отметки успеха нет: "
        "исправный канал без входящих выглядел бы молчащим"
    )


@pytest.mark.slow
async def test_failure_of_the_messenger_token_takes_back_the_answer_but_keeps_the_success(
    database: Any, owner: psycopg.Connection[TupleRow], channel: Any
) -> None:
    """Мессенджер: отвергнутый токен — ``last_seen_at`` снят, ``last_success_at`` прежний.

    Это одна из двух измеренных точек расхождения величин (докстрока
    ``cli._TG_SUCCESS_SQL``): «платформа ответила» — состояние, и оно снимается;
    «последний успешный опрос» — история, и отказ её не дописывает и не стирает.
    """
    owner.execute(
        f"update app.messenger_channel set last_seen_at = now(), {COLUMN} = %s"
        " where tenant_id = %s",
        (EARLIER_SUCCESS, channel.tenant_id),
    )
    unauthorized = httpx.MockTransport(
        lambda _: httpx.Response(
            401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
        )
    )
    await cli._tgingest_pass(
        database,
        rows=await test_messenger_processes._rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=unauthorized,
    )

    seen, success = _channel_marks(owner, channel.tenant_id)
    assert seen is None, "отвергнутый токен не снял отметку ответа платформы (WR-01)"
    assert success == EARLIER_SUCCESS, f"отказ платформы сдвинул или стёр отметку успеха: {success}"


def _telephony_mark(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> datetime | None:
    row = conn.execute(
        f"select {COLUMN} from app.telephony_config where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None, "строки конфига телефонии нет"
    value: datetime | None = row[0]
    return value


def _telephony_config(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Строка конфига телефонии ВЛАДЕЛЬЦЕМ. Уборка — каскадом нет, поэтому явно в узле."""
    conn.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, %s, %s)",
        (tenant_id, "Разговор записывается", 30),
    )


@pytest.mark.slow
async def test_writer_of_the_telephony_marks_every_accepted_event_and_not_a_failed_one(
    database: Any, owner: psycopg.Connection[TupleRow], domain: test_bus.Contour
) -> None:
    """Телефония: принятое событие ставит отметку, отказ моста — нет.

    Событие взято ШУМОВОЕ (``ChannelVarset``): приёмник его отбрасывает, звонка
    не заводит — и отметка всё равно ставится. Это и есть «приёмник, стоящий без
    звонков, выглядит работающим»: успех — про связь с АТС, а не про звонок.

    Порядок обёрток тот же, что у процесса (``_ari_serve``): отметка ВНУТРИ
    охраны. Отказ моста ловит ``_ari_guarded`` — и до отметки он не доходит.
    """
    tenant_id = domain.tenant_id
    _telephony_config(owner, tenant_id)
    try:
        accepted = cli._ari_guarded(
            cli._ari_marked(cli._ari_bridge(database, tenant_id), database, tenant_id),
            tenant_id,
        )
        await accepted(test_ari_client.event("channel_varset_noise"))
        marked = _telephony_mark(owner, tenant_id)
        assert marked is not None, (
            "событие АТС принято, а отметки успеха нет: приёмник без звонков выглядел бы молчащим"
        )

        owner.execute(
            f"update app.telephony_config set {COLUMN} = %s where tenant_id = %s",
            (EARLIER_SUCCESS, tenant_id),
        )

        async def broken(_event: Any) -> None:
            raise RuntimeError("база отказала посреди записи звонка")

        refused = cli._ari_guarded(cli._ari_marked(broken, database, tenant_id), tenant_id)
        await refused(test_ari_client.event("channel_varset_noise"))
        assert _telephony_mark(owner, tenant_id) == EARLIER_SUCCESS, (
            "отказ моста сдвинул отметку успеха: событие, не легшее в историю, "
            "выглядело бы принятым"
        )
    finally:
        owner.execute("delete from app.telephony_config where tenant_id = %s", (tenant_id,))


@pytest.mark.slow
async def test_writer_of_the_telephony_marks_a_live_connection_and_not_a_refused_one(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    domain: test_bus.Contour,
    password_file: Path,
    one_frame_then_hangup_port: int,
) -> None:
    """Телефония: крючок подключения ставит отметку ровно на СОСТОЯВШЕМСЯ подключении.

    Оба исхода ЖИВЫЕ. Первое подключение — настоящий сокет к серверу прогона,
    который отдаёт один кадр и кладёт трубку (``systemctl restart asterisk``).
    Все последующие — настоящие подключения к порту петли, где никто не слушает:
    ОС отказывает, бюджет реконнекта кончается :class:`AriUnreachable`. Крючок
    обязан сработать ОДИН раз из ``1 + RECONNECT_ATTEMPTS`` обращений.
    """
    tenant_id = domain.tenant_id
    _telephony_config(owner, tenant_id)
    closed = _closed_port()
    credentials = AriCredentials(
        host="127.0.0.1",
        port=one_frame_then_hangup_port,
        app=test_ari_client.APP_NAME,
        username=test_ari_client.USERNAME,
        password_file=password_file,
    )
    # Счётчик, а не список адресов: в адресе лежит пароль (довод `test_ari_client`).
    attempts = 0

    async def live(uri: str) -> Any:
        nonlocal attempts
        attempts += 1
        from websockets.asyncio.client import connect as real_connect

        if attempts == 1:
            return await real_connect(uri)
        return await real_connect(uri.replace(f":{one_frame_then_hangup_port}/", f":{closed}/"))

    hooked = 0
    mark = cli._ari_on_connected(database, tenant_id)

    async def counted() -> None:
        nonlocal hooked
        hooked += 1
        await mark()

    async def no_pause(_seconds: float) -> None:
        return None

    try:
        client = AriClient(credentials, connect=live, sleep=no_pause, on_connected=counted)
        with pytest.raises(test_ari_client.AriUnreachable):
            await client.run()

        assert attempts == 1 + RECONNECT_ATTEMPTS, f"обращений к АТС {attempts}"
        assert hooked == 1, (
            f"крючок подключения сработал {hooked} раз из {attempts}: отказ подключения "
            f"отмечен как успешный опрос АТС"
        )
        assert _telephony_mark(owner, tenant_id) is not None, (
            "сокет АТС поднялся, а отметки успеха нет"
        )
    finally:
        owner.execute("delete from app.telephony_config where tenant_id = %s", (tenant_id,))
