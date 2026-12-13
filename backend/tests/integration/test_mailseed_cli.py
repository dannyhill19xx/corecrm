"""D35: у писем сида появился ГЛАГОЛ — путь, которым они попадают в поднятый контур.

До этого плана `corecrm.seed.mailseed` вызывался ровно из одного места, и это
место было узлом (`tests/integration/test_seed_mail.py`). Механика была
исправна: шесть классов писем, детерминированные Message-ID, идемпотентный
APPEND с явным INTERNALDATE. Не было ПУТИ: ни `corecrm seed`, ни `bin/corecrm`,
ни один сервис compose писем в ящик не клал.

**Следствие для человека, а не для дерева.** `corecrm ingest` в поднятом контуре
опрашивал пустой ящик и честно сообщал «ноль писем», а приёмка почтовых экранов
опиралась на письма, которых там нет. Отличить «ingest не работает» от «ящик
пуст» было НЕЧЕМ — и это цена, названная в `D35` до того, как её кто-нибудь
заплатил бы на приёмке.

ПОЧЕМУ ОТДЕЛЬНЫЙ ГЛАГОЛ, А НЕ ВЕТКА `corecrm seed`
---------------------------------------------------

Решение координатора (вариант «б»), и довод у него измеренный. План `07-18`
заплатил ТРИ правки за детерминизм `corecrm seed` — производные идентификаторы
цепочки приёма, приведение `created_at`, снятие очереди публикации, — и охраняет
его дайджест. Побочный эффект, зависящий от доступности IMAP, вернул бы
зависимость от окружения ровно туда, где её только что выкупили: `corecrm seed`
на машине без Dovecot либо отказывал бы, либо молча делал бы меньше.

ЧТО ИМЕННО ЗДЕСЬ ИЗМЕРЯЕТСЯ
----------------------------

Не «APPEND сработал» — это уже доказано `test_seed_mail.py` и без глагола. Здесь
доказывается ПУТЬ: письма кладёт продуктовая команда, а забирает их оттуда
продуктовая команда `corecrm ingest --once`, после чего они становятся строками
`app.mail_message` того же контура. Узел, остановившийся на счётчике папок, был
бы зелен и у глагола, кладущего письма в ящик, из которого никто не читает.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

imap_tools = pytest.importorskip("imap_tools")

from corecrm.cli import main  # noqa: E402
from corecrm.seed import mailseed  # noqa: E402
from corecrm.settings import get_settings  # noqa: E402
from tests.integration.conftest import DovecotImap  # noqa: E402
from tests.seed.test_seed_cli import _wipe_seed_tenant as wipe_seed_tenant  # noqa: E402
from tests.seed_identity_support import TEST_MASTER_SEED, small_test_dataset  # noqa: E402

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Порт, на котором заведомо никто не слушает. Нужен узлу недоступности: «IMAP
#: недоступен» обязано быть ОБСТАНОВКОЙ, а не выключенным контейнером, иначе узел
#: краснеет от состояния машины (правило фазы, записанное пять раз).
DEAD_PORT: Final = 1


@pytest.fixture(scope="module")
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module")
def seeded(migrated_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[uuid.UUID]:
    """Контур сида, загруженный НАСТОЯЩЕЙ командой один раз на модуль.

    Модульная область — цена, названная прямо (прецедент `test_channel_admin`):
    полная загрузка малого профиля стоит секунды, и платить её на каждый узел
    значило бы удлинять медленный прогон без единого нового утверждения.
    """
    out = tmp_path_factory.mktemp("mailseed") / "anchors.json"
    assert (
        main(
            [
                "--database-url",
                migrated_db,
                "seed",
                "--profile",
                "small",
                "--master-seed",
                str(TEST_MASTER_SEED),
                "--out-manifest",
                str(out),
            ]
        )
        == 0
    )
    tenant_id = small_test_dataset().tenant.id
    yield tenant_id
    wipe_seed_tenant(migrated_db, tenant_id)


@pytest.fixture
def box(
    seeded: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
    dovecot_imap: DovecotImap,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[str]:
    """Ящик контура, перенаправленный на Dovecot узлов, — СТРОКОЙ КОНФИГА.

    Второго входа у глагола нет и не заводится: координаты ящика живут в
    `app.mailbox`, и аргумент `--imap-host` был бы вторым домом того же факта —
    ровно тем, из-за которого письма уехали бы в один ящик, а `corecrm ingest`
    читал бы другой.

    **Свой login-пользователь на КАЖДЫЙ узел, а не на модуль.** Первая редакция
    делила ящик модулем — и два узла из четырёх покраснели на первом же прогоне
    по чужой причине: они предполагали письма, положенные СОСЕДНИМ узлом. Узел,
    чья обстановка построена другим узлом, зелен только при одном порядке
    исполнения, а порядок здесь не объявлен ничем. Цена свежего ящика измерена и
    мала: maildir заводит passdb static, дорогой здесь только сид — он и остался
    модульным.

    Пароль кладётся ФАЙЛОМ — строка конфига несёт путь, а не значение (решение
    №3 шапки STACK).
    """
    user = f"mailseed-{uuid.uuid4().hex[:12]}"
    secret = tmp_path_factory.mktemp("mailsecret") / "mail_password"
    secret.write_text(dovecot_imap.password, encoding="utf-8")
    owner.execute(
        "update app.mailbox set imap_host = %s, imap_port = %s, username = %s, password_file = %s"
        " where tenant_id = %s",
        (dovecot_imap.host, dovecot_imap.port, user, str(secret), seeded),
    )
    yield user


def _mailseed(dsn: str, verb: str, *argv: str) -> int:
    """Глагол ``mailseed`` — на контуре ТЕСТОВОЙ идентичности (критерий 17).

    Контур глагол выбирает мастер-сидом (идентификатор тенанта производен от
    него), и без флага он целился бы в демо-контур — тот, что ``corecrm seed``
    кладёт на базе разработки. Узел, которому нужен ЧУЖОЙ мастер-сид, передаёт
    свой флаг в ``argv``: он стоит позже, а у ``argparse`` побеждает последний.
    """
    return main(
        ["--database-url", dsn, "mailseed", verb, "--master-seed", str(TEST_MASTER_SEED), *argv]
    )


def _folder_counts(dovecot: DovecotImap, user: str, folders: set[str]) -> dict[str, int]:
    with imap_tools.MailBoxUnencrypted(dovecot.host, dovecot.port).login(
        user, dovecot.password
    ) as mb:
        return {
            folder: int(mb.folder.status(folder)["MESSAGES"])
            for folder in sorted(folders)
            if mb.folder.exists(folder)
        }


def _mail_rows(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> int:
    row = owner.execute(
        "select count(*) from app.mail_message where tenant_id = %s", (tenant_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Путь: письма сида доезжают до истории клиентов ПРОДУКТОВЫМИ командами
# ---------------------------------------------------------------------------


def test_the_verb_fills_the_box_that_ingest_then_empties_into_the_contour(
    migrated_db: str,
    seeded: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
    dovecot_imap: DovecotImap,
    box: str,
) -> None:
    """`corecrm mailseed append` → ящик не пуст → `corecrm ingest --once` → письма в контуре.

    Три звена, и ни одно не выводится из соседнего. Обстановка «до» доказывается:
    контур засеян, а `app.mail_message` пуст — сид писем в базу не кладёт вовсе
    (их обязан привести живой ingest), и это ровно то состояние, в котором
    человек не может отличить сломанный приём от пустого ящика.
    """
    mails = mailseed.build_mail(small_test_dataset())
    folders = {mail.folder for mail in mails}
    assert _mail_rows(owner, seeded) == 0, "в контуре уже есть письма — обстановки нет"
    empty = _folder_counts(dovecot_imap, box, folders)
    assert sum(empty.values()) == 0, f"ящик не пуст: {empty}"

    assert _mailseed(migrated_db, "append") == 0, "глагол отказал на исправном контуре"

    counts = _folder_counts(dovecot_imap, box, folders)
    assert sum(counts.values()) == len(mails), (
        f"в ящике {counts} писем, набор объявляет {len(mails)}: часть писем не доехала"
    )

    previous = os.environ.get("CORECRM_DATABASE_URL")
    os.environ["CORECRM_DATABASE_URL"] = migrated_db
    get_settings.cache_clear()
    try:
        assert main(["ingest", "--once"]) == 0
    finally:
        if previous is None:
            os.environ.pop("CORECRM_DATABASE_URL", None)
        else:
            os.environ["CORECRM_DATABASE_URL"] = previous
        get_settings.cache_clear()

    assert _mail_rows(owner, seeded) > 0, (
        "ingest прошёл по ящику, в котором лежат письма сида, и не привёл в контур ни одного: "
        "путь есть, но он никуда не ведёт"
    )


def test_a_second_run_of_the_verb_appends_nothing(
    migrated_db: str,
    dovecot_imap: DovecotImap,
    box: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Повторный вызов не плодит копий: сверка Message-ID, а не переливка папки.

    Свойство есть у `append_mail` с плана `03-07`, но у ГЛАГОЛА оно своё: глагол
    мог бы, например, чистить папку перед доливкой — и тогда он стирал бы флаги
    `\\Seen`, проставленные живым ingest'ом, то есть превращал бы повторный вызов
    в сброс ящика.

    Обстановку строит САМ узел, а не соседний: первая редакция читала ящик,
    наполненный узлом выше, и краснела от порядка исполнения, а не от кода.
    """
    mails = mailseed.build_mail(small_test_dataset())
    folders = {mail.folder for mail in mails}
    assert _mailseed(migrated_db, "append") == 0
    before = _folder_counts(dovecot_imap, box, folders)
    assert sum(before.values()) == len(mails), f"обстановки нет: в ящике {before}"
    capsys.readouterr()

    assert _mailseed(migrated_db, "append") == 0

    assert _folder_counts(dovecot_imap, box, folders) == before, (
        "повторный вызов изменил число писем в ящике"
    )
    printed = capsys.readouterr().out
    assert "доложено 0" in printed, f"повторный вызов не сказал СЛОВОМ, что нового нет: {printed}"


def test_the_list_says_out_loud_how_many_letters_lie_in_the_box(
    migrated_db: str,
    dovecot_imap: DovecotImap,
    box: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`corecrm mailseed list` называет ДВА числа: сколько в ящике и сколько объявил набор.

    Это и есть исполнение цены, названной в `D35`: одного числа мало — «в ящике
    ноль» и «набор объявляет ноль» требуют разных действий, а без второго числа
    человек не знает, что именно сломано.

    **Спрашивается ПУСТОЙ ящик, и это не оформление, а лечение холостого узла.**
    Первая редакция спрашивала наполненный — и проба срывом (снят вывод числа
    набора) оставила её ЗЕЛЁНОЙ: на полном ящике оба числа равны, и «44» в выводе
    давал счётчик ящика вместо счётчика набора. Случай №1 каталога, найденный
    пробой на собственном узле: утверждение держал ДРУГОЙ механизм. На пустом
    ящике числа расходятся (0 против 44), и подменить одно другим нечем — ровно
    та обстановка, ради которой глагол и написан.
    """
    mails = mailseed.build_mail(small_test_dataset())
    folders = {mail.folder for mail in mails}
    empty = _folder_counts(dovecot_imap, box, folders)
    assert sum(empty.values()) == 0, f"обстановки нет: ящик уже полон {empty}"
    capsys.readouterr()

    assert _mailseed(migrated_db, "list") == 0
    printed = capsys.readouterr().out

    assert str(len(mails)) in printed, (
        f"на ПУСТОМ ящике не названо число писем НАБОРА ({len(mails)}): человеку нечем "
        f"отличить «приём не работает» от «письма не клали». Напечатано: {printed}"
    )
    assert "ПУСТ" in printed, f"пустой ящик не назван словом: {printed}"

    assert _mailseed(migrated_db, "append") == 0
    counts = _folder_counts(dovecot_imap, box, folders)
    assert sum(counts.values()) == len(mails)
    capsys.readouterr()

    assert _mailseed(migrated_db, "list") == 0
    printed = capsys.readouterr().out
    for folder, count in counts.items():
        assert folder in printed, printed
        assert str(count) in printed, printed
    assert "ПУСТ" not in printed, (
        f"наполненный ящик всё ещё объявлен пустым: строка печатается безусловно. {printed}"
    )


# ---------------------------------------------------------------------------
# Недоступный IMAP — отказ ГРОМКИЙ и исполнимый, а не тихий пропуск
# ---------------------------------------------------------------------------


def test_an_unreachable_mailbox_is_a_loud_refusal_and_not_a_silent_skip(
    migrated_db: str,
    seeded: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
    box: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """IMAP не отвечает ⇒ код 78 и текст, называющий адрес и что делать.

    Тихий пропуск здесь был бы худшим из исходов, и это не вкус: человек,
    запустивший глагол на неподнятом контуре, получил бы нулевой код и пустой
    ящик — то есть ровно то состояние, ради различения которого глагол написан.
    Отказ КОНФИГУРАЦИИ (78), а не падение: контур собран неверно, процесс не
    сломан, — та же конвенция, что у `preflight` и у `channel set`.
    """
    row = owner.execute(
        "select imap_port from app.mailbox where tenant_id = %s", (seeded,)
    ).fetchone()
    assert row is not None
    live_port = int(row[0])
    owner.execute("update app.mailbox set imap_port = %s where tenant_id = %s", (DEAD_PORT, seeded))
    capsys.readouterr()
    try:
        code = _mailseed(migrated_db, "append")
        printed = capsys.readouterr()
    finally:
        # Безусловно: ящик оставлен сломанным сломал бы соседние узлы чужой
        # причиной (`D2` фазы — красный узел обязан быть отличим от сломанной
        # машины).
        owner.execute(
            "update app.mailbox set imap_port = %s where tenant_id = %s", (live_port, seeded)
        )

    assert code == 78, f"недоступный ящик вернул {code}: тихий пропуск вместо отказа"
    said = printed.out + printed.err
    assert str(DEAD_PORT) in said, f"отказ не называет адрес, по которому не достучались: {said}"
    assert "mailseed" in said, said


def test_a_contour_without_a_mailbox_is_refused_by_name(
    migrated_db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Незасеянный контур — отказ, называющий, что делать первым.

    Обстановка строится ЧУЖИМ мастер-сидом: идентификатор контура производен от
    него (`id_for("tenant", …, master=…)`), поэтому такого тенанта в базе нет ни
    при каком порядке узлов. Глагол обязан сказать «сначала `corecrm seed`», а не
    упасть исключением про пустую выборку и не промолчать нулевым кодом.
    """
    capsys.readouterr()
    code = _mailseed(migrated_db, "append", "--master-seed", "424242")
    said = capsys.readouterr()

    assert code == 78, f"глагол вернул {code} на контуре, которого нет"
    assert "seed" in (said.out + said.err), said.out + said.err


# ---------------------------------------------------------------------------
# Разбор: у глагола те же правила, что у `corecrm channel`
# ---------------------------------------------------------------------------


def test_the_verb_refuses_an_abbreviated_argument() -> None:
    """`--prof` разбором отвергается: `allow_abbrev=False`, как у `channel`.

    Сокращения один раз уже увезли значение секрета на экран (`07-18`), и новый
    глагол заводится СРАЗУ под тем же правилом, а не после второго случая.
    """
    from corecrm.cli import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["mailseed", "append", "--prof", "small"])


def test_the_verb_takes_no_password_value() -> None:
    """Пароля ящика аргументом не существует — только путь в `app.mailbox`.

    Тот же рубеж, что `T-07-18-01` у токена канала: значение, принятое
    аргументом, уезжает в историю шелла, в `ps` и в логи оболочки.
    """
    import argparse

    from corecrm.cli import build_parser

    parser = build_parser()
    root = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    verb = root.choices["mailseed"]
    nested = next(a for a in verb._actions if isinstance(a, argparse._SubParsersAction))
    options = {
        option
        for sub in nested.choices.values()
        for action in sub._actions
        for option in action.option_strings
    }
    assert options, "прибор не нашёл ни одного аргумента: он смотрит не туда"
    assert {"--profile", "--master-seed"} <= options, options
    assert not (options & {"--password", "--imap-password", "--secret"}), options
