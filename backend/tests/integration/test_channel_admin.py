"""CHAN-06/CHAN-07: у таблицы каналов появился ПРОДУКТОВЫЙ писатель — глагол администратора.

До этого плана `app.messenger_channel` не имела ни одного писателя: ревизия `0026`
завела таблицу и явно отказалась от backfill, а ни один план фазы не трогал `seed/`,
не заводил команду, CLI-глагол или эндпоинт записи. Следствие шло цепочкой:
`enabled` всегда ложь ⇒ `not_configured` навсегда ⇒ отправка отказывает ⇒ **текст
заглушки «Обратитесь к администратору» неисполним**, потому что администратору
нечего нажать.

**Неисполнимый текст в заглушке хуже отсутствующего:** он обещает путь, которого
нет. Поэтому глагол и текст — две половины одного обещания, и узел
`test_the_verb_says_it_is_the_administrator_the_stub_text_names` держит это
утверждение ПОД ПРОВЕРКОЙ, а не в прозе: объявление, оставшееся прозой, выпадает
молча вместе с первым рефакторингом докстроки (урок `07-03`).

ЧТО ЗДЕСЬ ДОКАЗЫВАЕТСЯ СКВОЗНЫМ УЗЛОМ, А НЕ ЧТЕНИЕМ ТАБЛИЦЫ
------------------------------------------------------------

Узлы включения и выключения спрашивают НЕ строку `app.messenger_channel`, а
`app.queries.channels.tenant_channels` — то есть ровно ту функцию, которая
отдаёт состояние человеку (Экран 26). Проверка строки в таблице зелена и у
реализации, чья запись до поверхности не доезжает (приём `07-03`: достижимость
ключа проверяется через ЖИВУЮ функцию выдачи, а не через таблицу рядом).

**Обе стороны обязательны.** Узел только на включение зелен у реализации,
которая ничего не выключает: `insert ... on conflict do update` с прибитым
`enabled = true` прошёл бы его целиком.

ПОЧЕМУ ПРО ТОКЕН УЗЕЛ РАЗБИРАЕТ ПАРСЕР, А НЕ ЧИТАЕТ ТЕКСТ
----------------------------------------------------------

`T-07-18-01`: значение токена, принятое аргументом, уезжает в историю шелла, в
список процессов (`ps`) и в логи оболочки. Утверждение «аргумента-значения не
существует» проверяется ОБХОДОМ живого парсера, а не поиском подстроки в
исходнике: строка `--token` в комментарии не аргумент, а аргумент, заведённый
через `add_argument` в другом месте файла, подстрокой не ищется. Рядом стоит
канарейка обеих половин: прибор обязан НАХОДИТЬ те аргументы, которые есть, —
иначе он зелен на пустом множестве (урок `07-03`).
"""

from __future__ import annotations

import argparse
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.app.messenger import stub as stub_home
from corecrm.app.queries.channels import (
    CallChannelState,
    MessagingChannelState,
    client_channels,
    tenant_channels,
)
from corecrm.app.telephony.ingest import CALL_CHANNEL
from corecrm.cli import (
    _ChannelRow,
    _cmd_channel_set,
    _tgingest_probe,
    _TgIngestState,
    build_parser,
    main,
)
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.seed.generator import MESSENGER_CHANNEL, MESSENGER_TOKEN_FILE, messenger_material
from tests.integration import test_auth, test_rls
from tests.seed.test_seed_cli import _wipe_seed_tenant as wipe_seed_tenant
from tests.seed_identity_support import TEST_MASTER_SEED, small_test_dataset

Contour = test_auth.Contour
app_role_url = test_auth.app_role_url
contour = test_auth.contour
database = test_rls.database

pytestmark = [pytest.mark.slow, pytest.mark.db]

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

TELEGRAM: Final = "telegram"
WHATSAPP: Final = "whatsapp"

#: Имена аргументов, принимающих ЗНАЧЕНИЕ секрета. Список закрытый и назван
#: поимённо, а не признаком «что-нибудь похожее на токен»: такой признак
#: совпадает с `--token-file` и запретил бы разрешённое (урок `07-05`:
#: суженный признак молчит и о чужом, и о своём).
FORBIDDEN_ARGUMENTS: Final[tuple[str, ...]] = (
    "--token",
    "--bot-token",
    "--api-token",
    "--secret",
    "--token-value",
)


# ---------------------------------------------------------------------------
# обстановка
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца: им узел СМОТРИТ в таблицу, а пишет глагол."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def tenant(contour: Contour, migrated_db: str) -> Iterator[Contour]:
    """Контур, из которого после узла убрана строка конфига канала.

    Уборка безусловная и своя: `wipe_domain` про каналы не знает, а строка,
    пережившая узел, сделала бы следующий узел зелёным по чужой причине.
    """
    yield contour
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        conn.execute("delete from app.messenger_channel where tenant_id = %s", (contour.tenant_id,))


@pytest.fixture
def token_file(tmp_path: Path) -> str:
    """Файл секрета контура. Непустой: пустой — ОТДЕЛЬНОЕ состояние (`07-11`)."""
    path = tmp_path / "telegram_token"
    path.write_text("1234567:AA-synthetic-token\n", encoding="utf-8")
    return str(path)


def _slug(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> str:
    row = owner.execute("select slug from app.tenant where id = %s", (tenant_id,)).fetchone()
    assert row is not None
    return str(row[0])


def _actor(tenant_id: uuid.UUID, user_id: uuid.UUID) -> Actor:
    return Actor(
        kind="human", id=UserId(user_id), tenant=TenantId(tenant_id), capabilities=frozenset()
    )


async def _reason(
    database: Database, tenant: Contour, channel: str
) -> stub_home.ChannelStubReason | None:
    """Причина заглушки, какой её видит ЧЕЛОВЕК на Экране 26."""
    async with database.unit_of_work(_actor(tenant.tenant_id, tenant.admin.user_id)) as uow:
        rows = await tenant_channels(uow)
    found = [row for row in rows if row.channel == channel]
    assert found, f"вкладка каналов не показала {channel}: узел не о том"
    return found[0].stub_reason


async def _usable(database: Database, tenant: Contour, channel: str) -> bool:
    """Можно ли каналом пользоваться — ``available`` Экрана 26 (декларация И подтверждение).

    С быстрой задачи ``261108-u11`` это ОТДЕЛЬНЫЙ ответ от причины заглушки:
    причина говорит, подключён ли канал (декларация владельца — одна функция на
    все вкладки), а ``available`` — подтвердил ли его процесс.
    """
    async with database.unit_of_work(_actor(tenant.tenant_id, tenant.admin.user_id)) as uow:
        rows = await tenant_channels(uow)
    found = [row for row in rows if row.channel == channel]
    assert found, f"вкладка каналов не показала {channel}: узел не о том"
    return found[0].available


def _confirmed(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, channel: str) -> None:
    """Процесс сходил в платформу и она ОТВЕТИЛА — вторая половина «канал работает».

    Ровно то, что пишет ``cli._tg_touch_channel``, и ровно та колонка, на которую
    ревизия ``0026`` выдала роли приложения колоночный грант: «наблюдение пишет
    процесс, декларацию пишет владелец».

    **Шаг появился здесь не для зелени, а потому что `D48` разделил обещание
    надвое.** Глагол администратора закрывает ДЕКЛАРАЦИЮ (канал включён, путь к
    секрету назван) и физически не может закрыть наблюдение: токен выдаёт
    платформа, а обёртка контура создаёт файл секрета ЗАГОТОВКОЙ НУЛЕВОЙ ДЛИНЫ
    (`D21`). До `D48` поверхность состояния читала только колонку — и потому
    объявляла работающим канал, о котором `tgingest` в ту же секунду писал
    `not_configured` (разрыв приёмки № 2).
    """
    owner.execute(
        "update app.messenger_channel set last_seen_at = now()"
        " where tenant_id = %s and channel = %s",
        (tenant_id, channel),
    )


def _set(migrated_db: str, *argv: str) -> int:
    return main(["--database-url", migrated_db, "channel", "set", *argv])


def _rows(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for row in owner.execute(
            "select channel, enabled, token_file from app.messenger_channel"
            " where tenant_id = %s order by channel",
            (tenant_id,),
        ).fetchall()
    ]


def _channel_arguments() -> dict[str, tuple[str, ...]]:
    """Аргументы каждого глагола `corecrm channel` — ОБХОДОМ живого парсера.

    Приватные атрибуты `argparse` здесь законны и являются предметом: узел
    утверждает свойство ПАРСЕРА, а не текста файла, и построить это утверждение
    иначе нечем — публичного обхода подпарсеров у `argparse` нет.
    """
    parser = build_parser()
    root = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    channel = root.choices["channel"]
    verbs = next(
        action for action in channel._actions if isinstance(action, argparse._SubParsersAction)
    )
    return {
        name: tuple(option for action in verb._actions for option in action.option_strings)
        for name, verb in verbs.choices.items()
    }


# ---------------------------------------------------------------------------
# Глагол — исполнение текста заглушки
# ---------------------------------------------------------------------------


def test_the_verb_says_it_is_the_administrator_the_stub_text_names() -> None:
    """Докстрока глагола объявляет, что он и есть вторая половина обещания.

    Проба срывом: фразу вычеркнули — узел покраснел. Без узла объявление выпало
    бы молча вместе с первым переписыванием докстроки, и следующий читатель не
    узнал бы, зачем глагол существует (приём `07-03`).
    """
    doc = _cmd_channel_set.__doc__ or ""
    assert "Обратитесь к администратору" in doc, (
        "докстрока глагола не называет текст заглушки, исполнением которого он является"
    )
    assert stub_home.ChannelStubReason.NOT_CONFIGURED.value in doc, (
        "докстрока не называет причину заглушки, которую глагол снимает"
    )


# ---------------------------------------------------------------------------
# Включение и выключение — обе стороны
# ---------------------------------------------------------------------------


async def test_turning_the_channel_on_stops_the_state_from_saying_not_configured(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """Включение глаголом ⇒ поверхность состояния перестаёт отдавать `not_configured`.

    Обстановка «до» проверяется, а не предполагается: узел, начинающийся с
    недоказанного `not_configured`, зелен и на дереве, где причина приходит
    откуда-то ещё.

    **Обещание глагола с `D48` состоит из ДВУХ половин, и узел проходит обе.**
    Администратор закрывает декларацию — заглушка уходит сразу: канал
    ПОДКЛЮЧЁН, и так же его называет «Здоровье» (быстрая задача ``261108-u11``,
    прочтение по ``CHAN-12``). Пользоваться им можно, когда процесс подтвердил,
    что платформа отвечает. Между половинами ``available`` ОСТАЁТСЯ ложным —
    экран не обещает того, чего процесс в ту же секунду не подтверждает, и это
    та часть `D48`, ради которой узел написан.
    """
    before = await _reason(database, tenant, TELEGRAM)
    assert before is stub_home.ChannelStubReason.NOT_CONFIGURED, (
        f"до включения причина {before!r}, ожидалась not_configured — обстановки нет"
    )

    code = _set(
        migrated_db,
        "--tenant",
        _slug(owner, tenant.tenant_id),
        "--channel",
        TELEGRAM,
        "--token-file",
        token_file,
        "--enable",
    )

    assert code == 0
    assert await _reason(database, tenant, TELEGRAM) is None, (
        "объявленный канал всё ещё «не подключён»: «Мессенджеры» снова говорят не то, "
        "что «Здоровье» (261108-u11)"
    )
    assert await _usable(database, tenant, TELEGRAM) is False, (
        "объявленный, но ещё не наблюдённый канал показан работающим — это и есть разрыв № 2: "
        "экран обещает то, чего процесс в ту же секунду не подтверждает"
    )

    _confirmed(owner, tenant.tenant_id, TELEGRAM)

    reason, usable = (
        await _reason(database, tenant, TELEGRAM),
        await _usable(database, tenant, TELEGRAM),
    )
    assert (reason, usable) == (None, True), (
        "канал включён глаголом и подтверждён процессом, а поверхность состояния не даёт им "
        "пользоваться: запись не доезжает до человека"
    )


async def test_turning_the_channel_off_brings_not_configured_back(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """`--disable` возвращает заглушку.

    Узел только на включение зелен у реализации, которая ничего не выключает, —
    поэтому обе стороны стоят здесь, а не одна.

    **Здесь же доказана вторая половина конъюнкции `D48`.** Наблюдение процесса
    в конфиге уже стоит и никуда не девается — и выключенный канал всё равно
    обязан стать заглушкой: наблюдение есть ПАМЯТЬ О ПРОШЛОМ и отменить решение
    администратора не вправе. Реализация, читающая только наблюдение, этот узел
    не проходит.
    """
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )
    _confirmed(owner, tenant.tenant_id, TELEGRAM)
    assert await _reason(database, tenant, TELEGRAM) is None

    assert _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--disable") == 0

    assert (
        await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.NOT_CONFIGURED
    ), "выключение не вернуло заглушку: администратор не может отключить канал, который включил"


async def test_enabling_whatsapp_changes_nothing_about_its_availability(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """`--channel whatsapp --enable` принимается, но канал остаётся заглушкой.

    Врождённая причина `no_public_endpoint` действует независимо от конфига:
    входящие Cloud API приходят ТОЛЬКО вебхуком на публичный сервер. Узел
    утверждает это явно — иначе администратор решит, что «включил», и будет
    ждать сообщений, которых закрытый контур принять не может.
    """
    code = _set(
        migrated_db,
        "--tenant",
        _slug(owner, tenant.tenant_id),
        "--channel",
        WHATSAPP,
        "--token-file",
        token_file,
        "--enable",
    )

    assert code == 0, "глагол отказал в записи конфига WhatsApp: отказ — не то, что нужно"
    assert _rows(owner, tenant.tenant_id) == [(WHATSAPP, True, token_file)], (
        "строка конфига WhatsApp не записана либо записана не так"
    )
    assert (
        await _reason(database, tenant, WHATSAPP) is stub_home.ChannelStubReason.NO_PUBLIC_ENDPOINT
    ), "включённый WhatsApp объявлен работающим — обещание, которого топология не исполнит"


# ---------------------------------------------------------------------------
# Запрет по праву — пятая причина заглушки получает ПИСАТЕЛЯ (D34)
# ---------------------------------------------------------------------------
#
# Ревизия `0026` положила колонку `forbidden_by_law`, а план `07-18` закрыл
# глаголом только две колонки конфига из трёх. Следствие названо в `D34`: одна
# из пяти причин Экрана 26 достижима ТОЛЬКО ручным SQL, то есть продуктом не
# производится вовсе. Это тот же класс, что `policy_uncertain` (`D3`), и ровно
# та болезнь, которую лечил сам `07-18`: механика построена, пути к ней нет.
#
# Узлы ниже спрашивают ЖИВУЮ поверхность состояния (`tenant_channels`, Экран 26),
# а не строку таблицы: запись, не доехавшая до человека, зелена по таблице и
# бесполезна (приём `07-03`, повторённый здесь дословно).


async def test_the_ban_by_law_reaches_the_screen_without_hand_written_sql(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """`--forbidden-by-law` ⇒ Экран 26 показывает пятую причину. Через ПРОДУКТ.

    Обстановка «до» доказывается, а не предполагается: канал сперва включён и
    заглушки не имеет вовсе. Узел, начинающийся с недоказанного состояния, зелен
    и на дереве, где причина приезжает откуда-то ещё.

    Весь путь — `corecrm channel set` и ничего больше: ни одного `update` руками.
    Это и есть предмет `D34` — не «колонка пишется», а «причина ПРОИЗВОДИТСЯ
    продуктом».
    """
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )
    _confirmed(owner, tenant.tenant_id, TELEGRAM)
    assert await _reason(database, tenant, TELEGRAM) is None, (
        "канал не включился — обстановки для запрета по праву нет"
    )

    code = _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--forbidden-by-law")

    assert code == 0, "глагол не принял запрет по праву"
    assert (
        await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW
    ), "запрет по праву не доехал до Экрана 26: пятая причина по-прежнему без производителя"


async def test_the_permission_takes_the_ban_back_off(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """`--permitted` снимает запрет. Вторая сторона того же утверждения.

    Узел только на запрет зелен у реализации, прибившей `forbidden_by_law = true`
    насмерть: запрет по праву — конфиг контура, а редакция акта меняется, и
    администратор, который не может взять запрет назад, чинит базу руками ровно
    так же, как чинил её до глагола.
    """
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
            "--forbidden-by-law",
        )
        == 0
    )
    _confirmed(owner, tenant.tenant_id, TELEGRAM)
    assert await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW

    assert _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--permitted") == 0

    assert await _reason(database, tenant, TELEGRAM) is None, (
        "запрет не снялся: администратор, поставивший его по ошибке, снова идёт в базу руками"
    )


async def test_a_later_set_that_does_not_name_the_ban_leaves_it_standing(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """Глагол правит НАЗВАННОЕ: смена пути к секрету запрет по праву не трогает.

    Утверждение уже стоит для `enabled` (`--disable` без `--token-file` обязан
    оставить путь на месте) и обязано стоять для третьей колонки по той же
    причине — но здесь цена выше: молчаливое снятие запрета означает канал,
    ВКЛЮЧЁННЫЙ вопреки акту, и узнать об этом человеку неоткуда.

    Именно этот узел краснеет у очевидной реализации: `do update set
    forbidden_by_law = excluded.forbidden_by_law` с умолчанием `false` снимает
    запрет при любой правке конфига.
    """
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
            "--forbidden-by-law",
        )
        == 0
    )
    assert await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW

    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
        )
        == 0
    )

    assert (
        await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW
    ), "правка пути к секрету сняла запрет по праву — канал включён вопреки акту, и молча"


async def test_the_ban_stands_on_a_contour_that_never_configured_the_channel(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """Запрет ставится и там, где строки конфига ещё нет вовсе.

    Обстановка несущая и отдельная: заказчику, которому канал запрещён правом,
    настраивать его незачем, и требовать «сперва включите, чтобы запретить»
    значило бы требовать пути к секрету, которого у него нет и не будет.

    Проверяется ещё и ПРИОРИТЕТ: у такой строки действуют ДВЕ причины
    (`forbidden_by_law` и `not_configured`), а человеку по `P7-16` уезжает
    первая — «нельзя по закону», а не «обратитесь к администратору». Второе
    здесь было бы неисполнимым советом: администратор сделать ничего не может.
    """
    slug = _slug(owner, tenant.tenant_id)
    assert _rows(owner, tenant.tenant_id) == [], "строка конфига уже есть — узел не о том"

    code = _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--forbidden-by-law")

    assert code == 0, "глагол отказался запрещать канал, который никто не включал"
    assert (
        await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW
    ), "человеку уехало «обратитесь к администратору» там, где администратор бессилен"


def test_neither_half_of_the_ban_is_accepted_abbreviated() -> None:
    """`--forbidden` и `--permit` разбором отвергаются — как и всякое сокращение.

    `allow_abbrev=False` уже стоит у обоих глаголов, и новые флаги обязаны жить
    под тем же правилом, а не рядом с ним. Узел существует потому, что сокращение
    однажды уже въехало через умолчание стандартной библиотеки и увезло значение
    секрета на экран (`07-18`, решение 2): проверять надо ПАРСЕР, а не намерение.
    """
    for argv in (
        ["channel", "set", "--tenant", "demo", "--channel", TELEGRAM, "--forbidden"],
        ["channel", "set", "--tenant", "demo", "--channel", TELEGRAM, "--permit"],
    ):
        with pytest.raises(SystemExit):
            build_parser().parse_args(argv)


def test_the_ban_and_the_permission_cannot_be_named_in_one_breath() -> None:
    """Обе половины сразу — отказ разбора, а не молчаливый выбор последней.

    Тот же приём, что у `--enable`/`--disable`: «запрещено и разрешено
    одновременно» не состояние, и разобрать его «как получится» значило бы
    записать в конфиг то, чего администратор не говорил.
    """
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            [
                "channel",
                "set",
                "--tenant",
                "demo",
                "--channel",
                TELEGRAM,
                "--forbidden-by-law",
                "--permitted",
            ]
        )


# ---------------------------------------------------------------------------
# Объявленный класс по 41-ФЗ — один источник правды (план 12-10, критерий 19)
# ---------------------------------------------------------------------------
#
# Решение владельца после исследования: у контура с объявленным классом
# (`regulated_41fz` в `app.tenant_config`) ручной флаг права, ПРОТИВОРЕЧАЩИЙ
# классу, отказывает строкой, называющей класс; класс меняется только через
# `tenant configure`. Без этого глагол тихо снимал бы запрет с регулируемой
# организации (T-12-10-01), и два писателя одного факта разошлись бы молча.
#
# Класс объявляется НАСТОЯЩЕЙ командой шины — тем путём, каким его объявит
# `tenant configure`, — а не вставкой владельцем: узел о ручном глаголе обязан
# стоять на той обстановке, которую делает продукт.


async def _declare_class(database: Database, tenant: Contour, regulated: bool) -> None:
    """Объявить класс контура командой ``tenant.set_legal_class`` от имени его администратора."""
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.tenant_set_legal_class import SetLegalClass
    from corecrm.domain.access import capability

    actor = Actor(
        kind="human",
        id=UserId(tenant.admin.user_id),
        tenant=TenantId(tenant.tenant_id),
        capabilities=frozenset({capability("tenant:legal_class")}),
    )
    await CommandBus(database).execute(
        SetLegalClass(contour_id=tenant.tenant_id, regulated_41fz=regulated),
        actor,
        idempotency_key=f"12-10-class-{uuid.uuid4()}",
    )


def _law_rows(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[object, ...]]:
    """Строки канала целиком, ВМЕСТЕ с запретом по праву — «не изменилась» сверяется по ним."""
    return [
        tuple(row)
        for row in owner.execute(
            "select channel, enabled, token_file, forbidden_by_law from app.messenger_channel"
            " where tenant_id = %s order by channel",
            (tenant_id,),
        ).fetchall()
    ]


@pytest.mark.parametrize("channel", [TELEGRAM, WHATSAPP])
async def test_the_permission_against_a_declared_regulated_class_is_refused_and_writes_nothing(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    capsys: pytest.CaptureFixture[str],
    channel: str,
) -> None:
    """H1: класс «регулируемая» объявлен — ``--permitted`` отказывает кодом 78, строка цела.

    Обстановка «до» доказывается: команда класса положила обе строки с запретом.
    Отказ — ОДНА строка stderr, дословно строка отказа глагола; сырого текста
    исключения в ней нет, потому что исключения нет вовсе.
    """
    await _declare_class(database, tenant, True)
    before = _law_rows(owner, tenant.tenant_id)
    assert [(row[0], row[3]) for row in before] == [(TELEGRAM, True), (WHATSAPP, True)], before
    capsys.readouterr()

    code = _set(
        migrated_db, "--tenant", _slug(owner, tenant.tenant_id), "--channel", channel, "--permitted"
    )

    assert code == 78, f"глагол снял запрет с регулируемой организации: код {code}"
    assert _law_rows(owner, tenant.tenant_id) == before, "строка канала изменилась при отказе"
    from corecrm.cli import _class_declared_refusal

    lines = capsys.readouterr().err.strip().splitlines()
    assert lines == [_class_declared_refusal(True, channel)], lines
    assert "регулируемая организация" in lines[0]
    assert "нерегулируемая" not in lines[0]
    assert "corecrm tenant configure" in lines[0]
    assert (
        await _reason(database, tenant, channel) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW
    ), "Экран 26 перестал показывать запрет по праву"


async def test_the_ban_against_a_declared_unregulated_class_is_refused_and_writes_nothing(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """H2: класс «нерегулируемая» объявлен — ``--forbidden-by-law`` отказывает кодом 78.

    На свежем контуре ``false`` строк канала не рождает; отказ глагола тоже не рождает
    ни одной — «не изменилось» здесь означает «строк по-прежнему нет».
    """
    await _declare_class(database, tenant, False)
    assert _law_rows(owner, tenant.tenant_id) == [], "обстановка «до» не та"
    capsys.readouterr()

    code = _set(
        migrated_db,
        "--tenant",
        _slug(owner, tenant.tenant_id),
        "--channel",
        TELEGRAM,
        "--forbidden-by-law",
    )

    assert code == 78, f"глагол запретил канал вопреки объявленному классу: код {code}"
    assert _law_rows(owner, tenant.tenant_id) == [], "отказ родил строку канала"
    from corecrm.cli import _class_declared_refusal

    lines = capsys.readouterr().err.strip().splitlines()
    assert lines == [_class_declared_refusal(False, TELEGRAM)], lines
    assert "нерегулируемая организация" in lines[0]
    assert "corecrm tenant configure" in lines[0]


async def test_what_agrees_with_the_declared_class_still_passes(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    token_file: str,
) -> None:
    """H3: класс «регулируемая» — согласный ``--forbidden-by-law`` и правка без флага права идут.

    Включение и путь к секрету класс не решает: глагол правит их как сегодня, а
    запрет остаётся как был (правка НАЗВАННОГО).
    """
    await _declare_class(database, tenant, True)
    slug = _slug(owner, tenant.tenant_id)

    assert _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--forbidden-by-law") == 0
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )

    assert _law_rows(owner, tenant.tenant_id) == [
        (TELEGRAM, True, token_file, True),
        (WHATSAPP, False, None, True),
    ]


@pytest.mark.parametrize("config_row", [False, True], ids=["no-config-row", "class-null"])
async def test_without_a_declared_class_both_flags_work_as_before(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    config_row: bool,
) -> None:
    """H4: класс не объявлен — строки конфигурации нет либо ``regulated_41fz`` пуст.

    ``null`` и ``false`` — РАЗНЫЕ ответы (``0045``): «не объявлено» глагол не судит, и
    оба флага работают так же, как до плана ``12-10``.
    """
    if config_row:
        owner.execute("insert into app.tenant_config (tenant_id) values (%s)", (tenant.tenant_id,))
    slug = _slug(owner, tenant.tenant_id)

    assert _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--forbidden-by-law") == 0
    assert await _reason(database, tenant, TELEGRAM) is stub_home.ChannelStubReason.FORBIDDEN_BY_LAW
    assert _set(migrated_db, "--tenant", slug, "--channel", TELEGRAM, "--permitted") == 0
    assert _law_rows(owner, tenant.tenant_id) == [(TELEGRAM, False, None, False)]


def test_the_class_refusal_speaks_cp1251_and_names_the_class_and_the_way_out() -> None:
    """Строка отказа кодируется в cp1251 и называет класс, флаг, канал и ``tenant configure``.

    Консоль оператора на Windows бывает однобайтовой (``D-12-01``): строка, которая не
    кодируется, падает ``UnicodeEncodeError`` ровно там, где объясняет отказ.
    """
    from corecrm.app.commands.tenant_set_legal_class import LEGAL_CLASS_NAMES
    from corecrm.cli import _class_declared_refusal

    for regulated, flag in ((True, "--permitted"), (False, "--forbidden-by-law")):
        for channel, label in ((TELEGRAM, "Telegram"), (WHATSAPP, "WhatsApp")):
            line = _class_declared_refusal(regulated, channel)
            line.encode("cp1251")
            assert f"«{LEGAL_CLASS_NAMES[regulated]}»" in line, line
            assert flag in line and label in line, line
            assert "corecrm tenant configure" in line, line
            assert " — " in line and not line.endswith("."), line


# ---------------------------------------------------------------------------
# Секрет — путём, а не значением
# ---------------------------------------------------------------------------


def test_no_verb_of_the_channel_takes_the_value_of_a_token() -> None:
    """Ни у одного глагола `corecrm channel` нет аргумента со ЗНАЧЕНИЕМ секрета.

    `T-07-18-01`: значение, принятое аргументом, уезжает в историю шелла и в
    список процессов. Утверждение проверяется разбором парсера — см. докстроку
    модуля.
    """
    arguments = _channel_arguments()
    assert arguments, "глаголов у `corecrm channel` не нашлось: прибор смотрит не туда"
    for verb, options in arguments.items():
        offenders = sorted(set(options) & set(FORBIDDEN_ARGUMENTS))
        assert not offenders, (
            f"глагол `channel {verb}` принимает значение секрета аргументом {offenders}: "
            f"оно уедет в историю шелла и в `ps`"
        )


def test_the_prober_of_arguments_finds_the_arguments_that_do_exist() -> None:
    """Канарейка обеих половин: прибор находит то, что ЕСТЬ.

    Без неё узел выше зелен на пустом множестве — достаточно опечатки в имени
    подкоманды, и он перестанет смотреть куда-либо вовсе, оставшись зелёным.
    """
    arguments = _channel_arguments()
    assert "set" in arguments and "list" in arguments, f"глаголы: {sorted(arguments)}"
    assert "--token-file" in arguments["set"], (
        "прибор не видит законный `--token-file` — значит он не увидел бы и запрещённого"
    )
    assert {"--tenant", "--channel"} <= set(arguments["set"]), arguments["set"]
    # Обе половины запрета по праву (`D34`) — здесь же, а не своим прибором:
    # канарейка утверждает, что прибор видит ВСЕ законные аргументы глагола, и
    # аргумент, о котором она не знает, однажды приедет мимо неё.
    assert {"--forbidden-by-law", "--permitted"} <= set(arguments["set"]), arguments["set"]


def test_a_token_value_on_the_command_line_is_refused_by_the_parser() -> None:
    """`--token <значение>` не разбирается. Вторая половина того же утверждения.

    Отсутствие аргумента в списке и отказ разбора — разные факты, и различие
    здесь НЕ теоретическое: на первом прогоне этот узел покраснел. `argparse`
    по умолчанию принимает однозначно сокращённые имена, а `--token` —
    однозначный префикс `--token-file`; значение секрета разбиралось успешно и
    уезжало в текст отказа на экран. `T-07-18-01`, въехавший через умолчание
    стандартной библиотеки: аргумента со значением токена в коде нет, а
    командная строка его принимала. Лечение — `allow_abbrev=False`.
    """
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["channel", "set", "--tenant", "demo", "--channel", TELEGRAM, "--token", "1234:AA"]
        )


def test_neither_verb_of_the_channel_accepts_an_abbreviated_argument() -> None:
    """Сокращения выключены у ОБОИХ глаголов, а не у того, на котором поймали.

    Узел на одном `set` зелен у правки, поставившей `allow_abbrev=False` только
    туда, где покраснело: `channel list --tena X` продолжал бы разбираться, и
    следующий секретоподобный аргумент приехал бы в `list` бесплатно.
    """
    for argv in (
        ["channel", "set", "--tena", "demo", "--channel", TELEGRAM],
        ["channel", "list", "--tena", "demo"],
    ):
        with pytest.raises(SystemExit):
            build_parser().parse_args(argv)


#: Значение, набранное там, где ждут ПУТЬ. Форма токена Bot API — `<id>:<секрет>`,
#: и ни одной косой черты в ней нет: именно поэтому администратор, перепутавший
#: значение с путём, получает от файловой системы отказ, а не файл.
TOKEN_TYPED_AS_A_PATH: Final = "8123456:AAHfake-token-value-never-in-a-log"


def test_a_secret_typed_where_a_path_is_expected_never_reaches_the_output(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`T-07-18-01`, ВТОРАЯ половина: значение не уезжает в stderr и в логи контура.

    Первая половина (`--token` как сокращение `--token-file`) закрыта
    `allow_abbrev=False` и стоит под узлом выше. Вторая — та, что названа в
    комментарии плана дословно: «значение секрета уезжало в `args.token_file`,
    **а оттуда — в текст отказа на экран**». Отказ печатался так::

        channel set: файл секрета '8123456:AAH…' не читается
        ([Errno 2] No such file or directory: '8123456:AAH…').

    Значение печаталось ДВАЖДЫ — своим `!r` и внутри `str(OSError)`, потому что
    `FileNotFoundError` всегда несёт имя файла. В поставке глагол запускается
    `bin/corecrm channel`, то есть внутри `docker compose run`, и stderr уезжает
    в `docker compose logs` и в файл лога демона — где живёт дольше, чем история
    шелла. CWE-532 на самом секрете канала.

    **Узел смотрит ОБА потока, а не только stderr.** Печать, переехавшая из
    stderr в stdout, — это та же строка в том же `docker compose logs`, и узел,
    стерегущий один поток, пропустил бы переезд молча.

    **Канарейка обязательна:** без утверждения «глагол вообще что-то сказал»
    узел зелен на пустом выводе — например у правки, которая молча проглотила
    отказ. Ровно тот класс, что урок `07-03`.
    """
    code = _set(
        migrated_db,
        "--tenant",
        _slug(owner, tenant.tenant_id),
        "--channel",
        TELEGRAM,
        "--token-file",
        TOKEN_TYPED_AS_A_PATH,
        "--enable",
    )
    captured = capsys.readouterr()

    assert code != 0, "значение токена принято как путь: строка конфига записана"
    assert captured.err.strip(), "глагол промолчал — узел зелен на пустом выводе, а не на починке"
    assert TOKEN_TYPED_AS_A_PATH not in captured.err, (
        f"значение секрета напечатано в stderr и уедет в `docker compose logs`: {captured.err!r}"
    )
    assert TOKEN_TYPED_AS_A_PATH not in captured.out, (
        f"значение секрета напечатано в stdout: {captured.out!r}"
    )
    assert _rows(owner, tenant.tenant_id) == [], "отказ напечатан, а строка всё равно записана"


async def test_the_banner_of_the_process_does_not_echo_the_secret_it_could_not_read() -> None:
    """ТОТ ЖЕ класс во ВТОРОМ доме: баннер `tgingest`, а не глагол администратора.

    Починка одной строки `channel set` закрывает вход, но не класс. Цикл приёма
    печатает состояние каждого канала в stdout контейнера, и ветка «секрет не
    прочитан» возвращала `str(OSError)` — то есть имя файла, которым колонка
    `token_file` и является. Пока значение в колонку попасть не может (глагол
    его отвергает), это защита в глубину; но дом у правила должен быть тот же,
    иначе следующий писатель колонки откроет дефект заново — бесплатно и молча.

    Утверждается ФАКТ печати, а не форма: строка обязана назвать, что секрет не
    прочитан, и обязана НЕ назвать его значение.
    """
    row = _ChannelRow(
        tenant_id=uuid.uuid4(),
        channel=TELEGRAM,
        token_file=TOKEN_TYPED_AS_A_PATH,
        forbidden_by_law=False,
        last_seen_at=None,
    )

    fact = await _tgingest_probe(row, state=_TgIngestState(), transport=None)

    assert "секрет" in fact, f"ветка «секрет не прочитан» не сработала: {fact!r}"
    assert TOKEN_TYPED_AS_A_PATH not in fact, (
        f"значение секрета уехало в баннер процесса и в `docker compose logs`: {fact!r}"
    )


def test_a_token_file_that_does_not_exist_writes_no_row(
    migrated_db: str, tenant: Contour, owner: psycopg.Connection[TupleRow], tmp_path: Path
) -> None:
    """Путь, которого нет, — отказ с внятным текстом, а не запись, которая молча не сработает.

    Строка `enabled = true` с путём в пустоту выглядит рабочим каналом на
    Экране 26 и не работает в процессе приёма: заглушка, полученная отсутствием
    файла, — ровно та тихая заглушка, которую продукт запрещает.
    """
    missing = str(tmp_path / "нет-такого-файла")

    code = _set(
        migrated_db,
        "--tenant",
        _slug(owner, tenant.tenant_id),
        "--channel",
        TELEGRAM,
        "--token-file",
        missing,
        "--enable",
    )

    assert code != 0, "глагол принял путь, которого нет"
    assert _rows(owner, tenant.tenant_id) == [], (
        "отказ напечатан, а строка всё равно записана: канал объявлен включённым без секрета"
    )


def test_enabling_without_any_token_file_is_refused(
    migrated_db: str, tenant: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Включить канал, не назвав файл секрета, нельзя — ни строки в таблице.

    Отдельный узел от предыдущего: «путь неверен» и «пути нет вовсе» — разные
    входы, и второй проходит мимо проверки файла по построению.
    """
    code = _set(
        migrated_db,
        "--tenant",
        _slug(owner, tenant.tenant_id),
        "--channel",
        TELEGRAM,
        "--enable",
    )

    assert code != 0, "канал включён без пути к секрету: работать ему нечем"
    assert _rows(owner, tenant.tenant_id) == []


# ---------------------------------------------------------------------------
# Тенант — slug либо uuid
# ---------------------------------------------------------------------------


def test_the_tenant_is_named_by_slug_as_well_as_by_uuid(
    migrated_db: str, tenant: Contour, owner: psycopg.Connection[TupleRow], token_file: str
) -> None:
    """Глагол кросс-тенантный: контур называется человеческим slug ИЛИ uuid.

    Оба входа несущие: uuid администратор берёт из отчёта сида, slug — из шапки
    интерфейса, и путь, принимающий только один из них, заставляет искать второй
    ручным запросом к базе.
    """
    assert (
        _set(
            migrated_db,
            "--tenant",
            _slug(owner, tenant.tenant_id),
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )
    assert _rows(owner, tenant.tenant_id) == [(TELEGRAM, True, token_file)]

    assert (
        _set(
            migrated_db,
            "--tenant",
            str(tenant.tenant_id),
            "--channel",
            TELEGRAM,
            "--disable",
        )
        == 0
    )
    assert _rows(owner, tenant.tenant_id) == [(TELEGRAM, False, token_file)], (
        "обращение по uuid не нашло тот же контур, что обращение по slug"
    )


def test_an_unknown_tenant_is_refused_by_name(migrated_db: str, tmp_path: Path) -> None:
    """Неизвестный контур — отказ, называющий, что искали.

    Молчаливый нуль здесь читался бы как «включено»: администратор опечатался в
    slug и остался бы ждать сообщений в контуре, которого нет.
    """
    path = tmp_path / "token"
    path.write_text("x\n", encoding="utf-8")
    code = _set(
        migrated_db,
        "--tenant",
        "нет-такого-контура",
        "--channel",
        TELEGRAM,
        "--token-file",
        str(path),
        "--enable",
    )
    assert code != 0


# ---------------------------------------------------------------------------
# Список
# ---------------------------------------------------------------------------


def test_the_list_prints_the_state_the_reason_and_the_last_answer(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    token_file: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`channel list` называет ТРИ вещи: что включено, причину заглушки и последний ответ.

    Причина берётся у единственного дома приоритета (`stub_reason`), а не
    печатается рядом своим выражением: второй дом правила разошёлся бы с
    Экраном 26 молча, и администратор чинил бы то, что не чинится.
    """
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )
    capsys.readouterr()

    code = main(["--database-url", migrated_db, "channel", "list", "--tenant", slug])
    printed = capsys.readouterr().out

    assert code == 0
    assert TELEGRAM in printed, printed
    assert token_file in printed, "путь к файлу секрета не назван: чинить нечего"
    assert "—" in printed or "-" in printed, printed


def test_the_list_says_out_loud_that_a_channel_has_never_answered(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    token_file: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`last_seen_at` пуст ⇒ печатается словами, а не пустым местом.

    Пустая колонка читается как «не успел посмотреть», а не как «канал не
    отвечал ни разу», и различие здесь несущее: второе означает, что процесс
    приёма не запускался вовсе.
    """
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )
    capsys.readouterr()

    assert main(["--database-url", migrated_db, "channel", "list", "--tenant", slug]) == 0
    printed = capsys.readouterr().out

    assert "не отвечал" in printed, printed


def test_the_list_without_a_tenant_covers_every_contour(
    migrated_db: str,
    tenant: Contour,
    owner: psycopg.Connection[TupleRow],
    token_file: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Без `--tenant` список кросс-тенантный: конфиг контуров заводит администратор контура."""
    slug = _slug(owner, tenant.tenant_id)
    assert (
        _set(
            migrated_db,
            "--tenant",
            slug,
            "--channel",
            TELEGRAM,
            "--token-file",
            token_file,
            "--enable",
        )
        == 0
    )
    capsys.readouterr()

    assert main(["--database-url", migrated_db, "channel", "list"]) == 0
    printed = capsys.readouterr().out

    assert slug in printed, printed


# ---------------------------------------------------------------------------
# Сид: канал включён и переписка в контуре есть — ПРОДУКТОВЫМ путём
# ---------------------------------------------------------------------------
#
# Механизмы выше отвечают на вопрос «чем администратор включает канал». Узлы
# ниже — на другой: «откуда в поднятом контуре берётся мессенджерная
# переписка». До плана `07-18` ответа не было ни у одного из двух вопросов, и
# следствие шло цепочкой: блок «Каналы» на карточке не отрисовывался вовсе
# (P7-20 требует идентичности), а замеры плотности и приёмка экранов были
# неисполнимы без живого канала, которого может не быть.


@pytest.fixture(scope="module")
def seeded_contour(
    migrated_db: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[uuid.UUID]:
    """Контур сида, загруженный НАСТОЯЩЕЙ командой один раз на модуль.

    Модульная область — цена, названная прямо: полная загрузка малого профиля
    стоит секунды, и платить её на каждый узел значило бы сделать медленный
    прогон ещё медленнее без единого нового утверждения.
    """
    out = tmp_path_factory.mktemp("seeded") / "anchors.json"
    argv = [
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
    assert main(argv) == 0
    tenant_id = small_test_dataset().tenant.id
    yield tenant_id
    wipe_seed_tenant(migrated_db, tenant_id)


def _seed_admin(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    """Учётка администратора контура сида — ею узел СМОТРИТ поверхностями."""
    row = owner.execute(
        "select u.id from app.app_user u"
        "  join app.role r on r.id = u.role_id"
        " where u.tenant_id = %s and r.code = 'admin'",
        (tenant_id,),
    ).fetchone()
    assert row is not None, "в контуре сида нет администратора — узел не о том"
    return uuid.UUID(str(row[0]))


async def test_the_seed_names_the_secret_and_says_not_configured_until_a_process_confirms(
    seeded_contour: uuid.UUID, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Сид объявляет ПУТЬ к секрету — и честно говорит `not_configured`, пока токена нет.

    **Утверждение переписано `D48`, а не ослаблено, и вот замер, который его
    переписал.** Прежняя редакция требовала «свежий контур сида НЕ отдаёт
    `not_configured`», и была зелена ровно потому, что читала ту же колонку,
    которая лгала: на живом контуре приёмки Экран 26 показывал «Telegram ·
    Подключён», а `tgingest` и `corecrm channel list` в ту же секунду писали
    `not_configured` — файл секрета был ЗАГОТОВКОЙ НУЛЕВОЙ ДЛИНЫ, потому что
    токен выдаёт платформа, а обёртка контура создаёт заготовку (`D21`).

    Сид не может пообещать работающий канал и не притворяется, что может. Он
    обещает исполнимое: строка конфига есть, путь к секрету назван, и как только
    процесс сходит в платформу и она ответит — каналом можно пользоваться. Обе
    половины утверждаются здесь, потому что узел на одной из них зелен либо у
    продукта, заглушившего канал навсегда, либо у прежней лжи.

    **С быстрой задачи ``261108-u11`` канал сида — ПОДКЛЮЧЁН и НЕ подтверждён**,
    а не `not_configured`: причина заглушки — декларация владельца, одна функция
    на «Мессенджеры» и «Здоровье» (прочтение по ``CHAN-12``). Несущая половина
    `D48` цела — ``available`` ложно, экран не говорит «работает». Цена названа:
    процесс на заготовке секрета пишет в лог `not_configured`, экран — «Подключён
    · успеха ещё не было»; расходится причина, не утверждение «работает».
    """
    actor = _actor(seeded_contour, _seed_admin(owner, seeded_contour))
    async with database.unit_of_work(actor) as uow:
        rows = {row.channel: row for row in await tenant_channels(uow)}

    seeded = rows[MESSENGER_CHANNEL]
    assert (seeded.stub_reason, seeded.available) == (None, False), (
        f"свежий контур сида: причина {seeded.stub_reason!r}, available={seeded.available} — "
        f"ожидались «подключён» и «пользоваться нельзя»: токена в контуре нет, и экран не "
        f"вправе обещать работающий канал"
    )
    assert rows[WHATSAPP].stub_reason is stub_home.ChannelStubReason.NO_PUBLIC_ENDPOINT, (
        "второй канал реестра перестал быть объявленной заглушкой"
    )
    row = owner.execute(
        "select token_file from app.messenger_channel where tenant_id = %s and channel = %s",
        (seeded_contour, MESSENGER_CHANNEL),
    ).fetchone()
    assert row is not None and str(row[0]) == MESSENGER_TOKEN_FILE, (
        "путь к файлу секрета в конфиге канала не тот, что объявлен контуром"
    )

    # Вторая половина: обещание сида ИСПОЛНИМО — подтверждение процесса снимает
    # заглушку, и никаких других действий для этого не требуется.
    _confirmed(owner, seeded_contour, MESSENGER_CHANNEL)
    async with database.unit_of_work(actor) as uow:
        after = {row.channel: row for row in await tenant_channels(uow)}
    confirmed = after[MESSENGER_CHANNEL]
    assert (confirmed.stub_reason, confirmed.available) == (None, True), (
        "процесс подтвердил канал, а пользоваться им нельзя: путь администратора ведёт в тупик"
    )


async def test_the_seeded_contour_shows_the_channel_block_on_a_card(
    seeded_contour: uuid.UUID, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Блок «Каналы» на карточке ОТРИСУЕТСЯ: есть идентичность И есть сессия.

    Именно это утверждение было неисполнимо до плана: `client_channels`
    возвращает пустой список, пока у клиента нет идентичности с провенансом
    (P7-20), и без сессий в сиде блок не появлялся ни на одной карточке контура.

    ПОЛОВИН ДВЕ, ПОТОМУ ЧТО ФОРМ СТРОКИ ДВЕ (`D-09-34`)
    ----------------------------------------------------

    Узел написан планом `07-18`, когда у блока «Каналы» был ОДИН источник, и
    спрашивал `state.interaction_id` у всего, что вернул `client_channels`. План
    `09-14` завёл вторую форму строки (`CallChannelState`), план `09-21` научил
    сид класть звонки продуктовой цепочкой — и первый же сидовый звонок уронил
    узел `AttributeError`. Зелен он был по ОТСУТСТВИЮ ПРЕДМЕТА, а не по
    исполнению утверждения: это пятый экземпляр класса дефекта, который фаза 9
    предъявила четырьмя.

    **Починка фильтром `state.channel == MESSENGER_CHANNEL` запрещена, и отказ
    записан в `D-09-34`:** соседнее утверждение о множестве каналов стало бы
    истинным ПО ПОСТРОЕНИЮ ФИЛЬТРА, то есть один зелёный-по-конструкции узел
    сменился бы другим. Поэтому строки делятся ПО ФОРМЕ, а множество имён
    спрашивается с КАЖДОЙ половины: строка, приехавшая не в своей форме, красит
    узел, а не проскакивает мимо фильтра.

    У половины разговоров утверждается ОТСУТСТВИЕ полей переписки, а не их
    значение. Признак формы — НАЛИЧИЕ поля (докстрока `CallChannelState`):
    `null` в `last_call_at` означает «звонков ещё не было», а отсутствие поля —
    «этот канал перепиской не занимается». `interaction_id` у строки «Звонок»
    нет намеренно: доступное имя строки-кнопки у продукта одно — «открыть
    переписку», — а разговор перепиской не является, и кнопка с неверным
    доступным именем хуже отсутствия кнопки. Сломался узел ровно об это поле,
    поэтому оно здесь и утверждается.
    """
    material = messenger_material(small_test_dataset())
    assert material, "профиль сида не объявляет ни одной мессенджерной сессии"
    hosts = {session.client_key for session in material}

    cards = owner.execute(
        "select id from public.client where tenant_id = %s order by id",
        (seeded_contour,),
    ).fetchall()
    assert cards, "в контуре сида нет клиентов"

    actor = _actor(seeded_contour, _seed_admin(owner, seeded_contour))
    written: list[MessagingChannelState] = []
    spoken: list[CallChannelState] = []
    async with database.unit_of_work(actor) as uow:
        for (client_id,) in cards:
            listed = await client_channels(uow, client_id=ClientId(uuid.UUID(str(client_id))))
            for state in listed:
                # Разбор по ФОРМЕ, а не по имени канала: имя внутри строки блока
                # — это второй `if`, начало третьего (`P8-02`), и ровно он сделал
                # бы утверждения ниже вакуумными.
                if isinstance(state, CallChannelState):
                    spoken.append(state)
                else:
                    written.append(state)

    assert written or spoken, (
        "ни у одной карточки контура нет строки канала — блок «Каналы» не "
        "отрисуется, и замеры плотности неисполнимы"
    )

    # Половина ПЕРЕПИСКИ — четыре утверждения плана `07-18`, суженные до своей
    # формы и ни одним не ослабленные.
    assert {row.channel for row in written} == {MESSENGER_CHANNEL}, written
    assert len(written) == len(hosts), (
        f"строк канала {len(written)} при {len(hosts)} носителях: часть носителей "
        f"осталась без переписки, либо переписка попала не тем клиентам"
    )
    assert all(row.interaction_id is not None for row in written), (
        "строка канала без сессии — кнопка «открыть переписку» вела бы в пустоту"
    )
    assert not [row for row in written if hasattr(row, "last_call_at")], (
        "строка переписки спрашивает дату разговора: различие двух пустых "
        "состояний — «переписки ещё не было» против «звонков ещё не было» — "
        "потеряно"
    )

    # Половина РАЗГОВОРОВ — предмет, которого у узла не было до плана `09-21`.
    assert spoken, (
        "у сидового контура нет ни одной строки «Звонок»: с плана `09-21` сид "
        "кладёт звонки цепочкой приёма, и вторая форма строки блока «Каналы» "
        "обязана быть достижима — иначе половина ниже зелена по отсутствию "
        "предмета, ровно как был зелен весь этот узел"
    )
    assert {row.channel for row in spoken} == {CALL_CHANNEL}, spoken
    assert not [row for row in spoken if hasattr(row, "interaction_id")], (
        "строка «Звонок» несёт сессию: она стала бы кнопкой с доступным именем "
        "«открыть переписку», а разговор перепиской не является — скринридер "
        "прочитал бы неправду"
    )
    assert not [row for row in spoken if hasattr(row, "last_message_at")], (
        "строка «Звонок» несёт дату реплики: форма строки перестала быть "
        "признаком источника, и развилка существительного («Переписка с…» "
        "против «Последний звонок…») больше не выбирается формой ответа"
    )


def test_the_sessions_of_the_seed_grew_by_the_chain_and_not_by_insertion(
    seeded_contour: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Вторая реплика ДОПИСАНА в то же взаимодействие, со смещением из продукта.

    Это и есть проверяемое следствие «положено цепочкой». Вставка мимо цепочки
    дала бы либо второе взаимодействие на тот же разговор, либо реплику с
    нулевым смещением — и оба дефекта молчат: они не падают, а сдвигают
    подсветку цитаты и режут корпус.

    Числа сверяются с МАТЕРИАЛОМ, а не с константой: профиль объявляет число
    сессий и носителей, и узел, знающий своё число наизусть, покраснел бы на
    правке профиля вместо правки цепочки.
    """
    material = messenger_material(small_test_dataset())
    expected_replies = sum(len(session.replies) for session in material)

    replies = owner.execute(
        "select count(*), count(interaction_id), count(nullif(body_offset, 0))"
        "  from app.messenger_message where tenant_id = %s",
        (seeded_contour,),
    ).fetchone()
    assert replies is not None
    total, linked, shifted = (int(value) for value in replies)

    assert total == expected_replies, (
        f"реплик в провенансе {total}, материал объявляет {expected_replies}: "
        f"часть реплик не доехала до базы"
    )
    assert linked == total, "реплика без ссылки на сессию — собеседник не был опознан"
    assert shifted == total - len(material), (
        f"реплик со смещением {shifted}: ожидалось {total - len(material)} "
        f"(все, кроме первых в каждой сессии). Нулевое смещение у второй реплики "
        f"сдвигает подсветку цитаты и молчит"
    )

    sessions = owner.execute(
        "select count(*) from public.interaction where tenant_id = %s and channel = %s",
        (seeded_contour, MESSENGER_CHANNEL),
    ).fetchone()
    assert sessions is not None
    assert int(sessions[0]) == len(material), (
        f"взаимодействий канала {sessions[0]} при {len(material)} сессиях материала — "
        f"сессия, не выросшая второй репликой, это два отдельных разговора"
    )


def test_the_seed_leaves_no_event_of_the_bus_behind(
    seeded_contour: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Очередь публикации после сида ПУСТА, хотя цепочка событие публикует.

    Цена названа прямо: цепочка приёма публикует `interaction.created`, потому
    что в живом канале событие несущее. У сида инвалидация СВОЯ и явная
    (`D-30`, `bump_index_epochs`), и она накрывает каждого клиента, поэтому
    оставленные события были бы вторым путём того же — а сид объявлен не
    порождающим событий шины.
    """
    row = owner.execute(
        "select count(*) from app.outbox where tenant_id = %s", (seeded_contour,)
    ).fetchone()
    assert row is not None
    assert int(row[0]) == 0, (
        f"после сида в очереди публикации {row[0]} строк: проход сессий оставил события, "
        f"и повторный `corecrm seed` перестанет быть повторяемым по существу"
    )


# ---------------------------------------------------------------------------
# Исполнимость обещания В ПОСТАВКЕ, а не только в репозитории
# ---------------------------------------------------------------------------


def test_the_contour_wrapper_routes_the_verb_and_mounts_the_secret() -> None:
    """`bin/corecrm channel` существует, ходит контейнером владельца и монтирует секрет.

    Узел про ПОСТАВКУ, а не про репозиторий, и разница здесь несущая. Текст
    заглушки отправляет к администратору КОНТУРА, а администратор контура знает
    `bin/corecrm`, а не порядок аргументов `docker compose run`. Глагол,
    достижимый только тем, кто помнит имя служебного сервиса, исполняет обещание
    ровно настолько, насколько его исполняла бы инструкция «сходите в базу».

    Проверяются ТРИ вещи, и ни одна не следует из другой: команда разбирается
    обёрткой (иначе `bin/corecrm channel` печатает «неизвестная команда»), она
    идёт через сервис `migrate` (у `api` ровно секрет ПРИКЛАДНОЙ роли, а запись
    конфига требует владельца) и секрет монтируется по тому же пути, что у
    процессов канала (два разных пути к одному секрету разошлись бы молча).
    """
    wrapper = (REPO_ROOT / "bin" / "corecrm").read_text("utf-8")
    assert "channel) cmd_channel" in wrapper, (
        "обёртка контура не разбирает `channel`: обещание заглушки исполнимо только из репозитория"
    )
    assert "migrate corecrm channel" in wrapper, (
        "глагол идёт не через сервис `migrate` — запись конфига канала требует роли "
        "владельца, а у `api` её нет и быть не должно"
    )
    assert MESSENGER_TOKEN_FILE in wrapper, (
        f"обёртка не монтирует секрет по пути {MESSENGER_TOKEN_FILE}: проверка пути "
        f"в глаголе отказала бы на исправном контуре"
    )
    assert "bin/corecrm channel" in wrapper.split("set -eu")[0], (
        "команды нет в справке обёртки — для человека, открывшего её, она не существует"
    )
