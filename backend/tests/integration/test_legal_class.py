"""Класс организации по 41-ФЗ: команда ``tenant.set_legal_class`` (план ``12-10``, критерий 19).

Решение владельца B5 («``regulated_41fz`` обязателен и без умолчания; ``true`` ставит
``forbidden_by_law`` Telegram и WhatsApp; класс заказчика кодом не угадывается») и решение
«41-ФЗ — один источник правды» (``12-CONTEXT.md`` § «Решено владельцем после
исследования»); UI-SPEC фазы 12 § «Достройка B», P12-17, P12-22.

**Уровень КОМАНДЫ.** Уровень файла (``tenant configure`` без поля — 78 и ноль строк)
принадлежит плану ``12-15`` и дополняет этот модуль; уровень ручного глагола
(``corecrm channel set`` против объявленного класса) — ``test_channel_admin.py``.

**Что здесь доказывается сквозным узлом, а не чтением таблицы.** Флаг в строке канала
зелен и у записи, которая до человека не доезжает. Поэтому узлы спрашивают ЖИВЫЕ
поверхности: ``channel_declarations`` (единственный читатель декларации), Экран 26
(``GET /api/settings/messengers``) и отказ ``telegram.send`` со строкой ``channel.stub``.

**P12-17 — несущий узел.** На свежем контуре строк ``app.messenger_channel`` нет. Запись,
ставящая флаг только существующим строкам, оставила бы свежий контур «не подключён ·
Обратитесь к администратору», то есть пригласила бы регулируемую организацию подключить
запрещённый ей канал. Узлы L1 и L2 начинаются с ДОКАЗАННОГО отсутствия строк.

**P12-22 — значение булево, и только булево.** Непустая строка ``"false"`` истинна везде,
где её однажды проверят на истинность; отказ проверки тела не оставляет ни строки канала,
ни строки конфигурации, ни строки журнала — узлы сверяют ЧИСЛО строк трёх таблиц.

Узлы идут по HTTP — тем путём, каким класс ставит поверхность ``api``; приборы входа и
двух контуров — у ``test_auth`` импортом (второй онбординг разошёлся бы с первым молча).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient, Response
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.tenants.onboarding import contour_id_for
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.integration import (
    test_auth,
    test_bus,
    test_rls,
    test_telegram_send,
    test_tenant_create,
)

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login
ORIGIN: Final = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour
client = test_auth.client
database = test_rls.database

pytestmark = [pytest.mark.db]

#: Имя команды и её адрес на поверхности ``api`` — одной строкой на оба.
COMMAND: Final = "tenant.set_legal_class"
COMMAND_PATH: Final = f"/api/commands/{COMMAND}"

TELEGRAM: Final = "telegram"
WHATSAPP: Final = "whatsapp"
CALL: Final = "call"

#: Три таблицы, число строк которых держат узлы отказа.
CLASS_TABLES: Final[tuple[str, ...]] = (
    "app.messenger_channel",
    "app.tenant_config",
    "app.action_log",
)

#: Путь к секрету в строке канала, положенной «как ``channel set``» — до команды.
TOKEN_FILE: Final = "/run/secrets/telegram_token"


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СЧИТАЮТ строки по адресу контура, а не действуют."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _body(contour_id: uuid.UUID, regulated: Any = ..., /) -> dict[str, Any]:
    """Тело команды. Без второго аргумента поля нет вовсе — как у забывшего его вызывающего."""
    body: dict[str, Any] = {"contour_id": str(contour_id)}
    if regulated is not ...:
        body["regulated_41fz"] = regulated
    return body


async def _send(http: AsyncClient, body: dict[str, Any]) -> Response:
    return await http.post(
        COMMAND_PATH,
        json=body,
        headers={"Origin": ORIGIN, "Idempotency-Key": f"12-10-{uuid.uuid4()}"},
    )


async def _sign_in(http: AsyncClient, person: Person) -> None:
    http.cookies.clear()
    signed = await login(http, person)
    assert signed.status_code == 204, signed.text


def _ok(response: Response) -> int:
    assert response.status_code == 200, f"{response.status_code}: {response.text[:400]}"
    outcome = response.json()
    assert outcome["outcome"] == "ok", outcome
    return int(outcome["action_id"])


def _counts(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Число строк трёх таблиц у контура — владельцем по адресу."""
    counts: dict[str, int] = {}
    for table in CLASS_TABLES:
        row = owner.execute(
            f"select count(*) from {table} where tenant_id = %s", (tenant_id,)
        ).fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


def _channels(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> dict[str, tuple[bool, str | None, bool]]:
    """Строки канала контура: ``канал -> (enabled, token_file, forbidden_by_law)``."""
    return {
        str(channel): (bool(enabled), token_file, bool(forbidden))
        for channel, enabled, token_file, forbidden in owner.execute(
            "select channel, enabled, token_file, forbidden_by_law from app.messenger_channel"
            " where tenant_id = %s order by channel",
            (tenant_id,),
        ).fetchall()
    }


def _declared_class(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> object:
    """``regulated_41fz`` строки конфигурации; строки нет — маркер ``"нет строки"``."""
    row = owner.execute(
        "select regulated_41fz from app.tenant_config where tenant_id = %s", (tenant_id,)
    ).fetchone()
    return "нет строки" if row is None else row[0]


def _lay_telephony(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[Any, ...]:
    """Строка телефонии контура — чтобы «звонок не тронут» сверялся с СУЩЕСТВУЮЩЕЙ строкой."""
    owner.execute(
        "insert into app.telephony_config (tenant_id, notice_text, retention_days)"
        " values (%s, %s, %s)",
        (tenant_id, "Разговор записывается", 90),
    )
    return _telephony(owner, tenant_id)


def _telephony(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[Any, ...]:
    row = owner.execute(
        "select notice_text, retention_days, updated_at from app.telephony_config"
        " where tenant_id = %s",
        (tenant_id,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def _actor(contour: Contour) -> Actor:
    return Actor(
        kind="human",
        id=UserId(contour.admin.user_id),
        tenant=TenantId(contour.tenant_id),
        capabilities=frozenset(),
    )


async def _screen_26(http: AsyncClient) -> dict[str, str | None]:
    """Причина заглушки каждого канала, какой её видит человек на Экране 26."""
    response = await http.get("/api/settings/messengers")
    assert response.status_code == 200, response.text
    return {str(row["channel"]): row["stub_reason"] for row in response.json()}


def _refusal(response: Response) -> None:
    assert response.status_code == 422, (
        f"ждали отказ проверки тела (422), получили {response.status_code}: {response.text[:400]}"
    )


# ---------------------------------------------------------------------------
# L1 — `true` на свежем контуре
# ---------------------------------------------------------------------------


async def test_true_on_a_fresh_contour_forbids_both_messengers_in_one_journalled_action(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """L1: две строки канала (``enabled = false``, запрет правом), класс, ОДНА строка журнала.

    Обстановка «до» доказывается: строк канала у свежего контура нет, класса нет.
    Строка телефонии положена до команды и сверяется до и после — 41-ФЗ адресует
    мессенджеры из перечня, у звонка своя правовая оговорка.
    """
    await _sign_in(client, contour.admin)
    telephony = _lay_telephony(owner, contour.tenant_id)
    assert _channels(owner, contour.tenant_id) == {}, "контур не свежий — узел не о P12-17"
    assert _declared_class(owner, contour.tenant_id) == "нет строки"
    before = _counts(owner, contour.tenant_id)

    action_id = _ok(await _send(client, _body(contour.tenant_id, True)))

    assert _channels(owner, contour.tenant_id) == {
        TELEGRAM: (False, None, True),
        WHATSAPP: (False, None, True),
    }, "запрет по праву не лёг обоим мессенджерам свежего контура (P12-17)"
    assert _declared_class(owner, contour.tenant_id) is True
    after = _counts(owner, contour.tenant_id)
    assert after == {
        "app.messenger_channel": before["app.messenger_channel"] + 2,
        "app.tenant_config": before["app.tenant_config"] + 1,
        "app.action_log": before["app.action_log"] + 1,
    }, (before, after)
    assert _telephony(owner, contour.tenant_id) == telephony, "41-ФЗ тронул строку звонка"

    row = owner.execute(
        "select command, reversibility, outcome, params from app.action_log where id = %s",
        (action_id,),
    ).fetchone()
    assert row is not None
    command, reversibility, outcome, params = row
    params = params if isinstance(params, dict) else json.loads(params)
    assert (command, reversibility, outcome) == (COMMAND, "irreversible", "ok")
    assert params.get("regulated_41fz") is True, params

    images = owner.execute(
        "select op from audit.change_log where table_name = 'app.tenant_config' and action_id = %s",
        (action_id,),
    ).fetchall()
    assert [image[0] for image in images] == ["I"], (
        f"образ строки конфигурации с номером действия: {images} — смена класса без следа"
    )


async def test_true_leaves_the_switch_and_the_secret_of_an_existing_channel_alone(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """L1b: включённый Telegram с путём к секрету — команда правит ТОЛЬКО запрет по праву.

    ``enabled`` и ``token_file`` прикладной роли не выданы (``0045``, S5): ветка ``do
    update`` с ними упала бы правом, а без них обязана оставить их как были.
    """
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled, token_file)"
        " values (%s, %s, true, %s)",
        (contour.tenant_id, TELEGRAM, TOKEN_FILE),
    )
    await _sign_in(client, contour.admin)

    _ok(await _send(client, _body(contour.tenant_id, True)))

    assert _channels(owner, contour.tenant_id) == {
        TELEGRAM: (True, TOKEN_FILE, True),
        WHATSAPP: (False, None, True),
    }


# ---------------------------------------------------------------------------
# L2 — декларация и заглушка
# ---------------------------------------------------------------------------


async def test_true_reaches_the_declaration_and_screen_26_as_the_law_stub_not_as_unconfigured(
    client: AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """L2: ``channel_declarations`` — запрет правом и «не объявлен»; Экран 26 — причина права.

    До команды Экран 26 показывает свежему контуру ``not_configured`` у Telegram — ровно
    ту заглушку, которая после команды обязана смениться основанием права, а не остаться.
    """
    from corecrm.app.queries.channels import channel_declarations

    await _sign_in(client, contour.admin)
    assert (await _screen_26(client))[TELEGRAM] == "not_configured", "обстановка «до» не та"

    _ok(await _send(client, _body(contour.tenant_id, True)))

    async with database.unit_of_work(_actor(contour)) as uow:
        found = await channel_declarations(uow)
    for channel in (TELEGRAM, WHATSAPP):
        assert (found[channel].forbidden_by_law, found[channel].declared) == (True, False), (
            channel,
            found[channel],
        )
    assert found[CALL].forbidden_by_law is False, "41-ФЗ доехал до звонка"

    screen = await _screen_26(client)
    assert (screen[TELEGRAM], screen[WHATSAPP]) == ("forbidden_by_law", "forbidden_by_law"), screen


# ---------------------------------------------------------------------------
# L3 — отправка
# ---------------------------------------------------------------------------


async def test_true_makes_telegram_send_refuse_on_the_ground_of_law(
    client: AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L3: ответ клиенту в сессию Telegram — отказ, и строка ``channel.stub`` называет право.

    Текст отказа у всех причин один (``CHANNEL_IS_STUBBED``); основание несёт строка
    эксплуатации: первая причина — ``forbidden_by_law`` (а не ``not_configured``, которая
    стояла бы у свежего контура без команды), источник — акт.
    """
    from corecrm.app.commands import telegram_send

    written: list[tuple[str, dict[str, object]]] = []

    class Recorder:
        def warning(self, event: str, **fields: object) -> None:
            written.append((event, fields))

    monkeypatch.setattr(telegram_send, "log", Recorder())
    client_id = test_bus.seed_client(owner, contour)
    interaction_id = test_telegram_send._session(owner, contour.tenant_id, client_id)
    await _sign_in(client, contour.admin)

    _ok(await _send(client, _body(contour.tenant_id, True)))

    refused = await client.post(
        "/api/commands/telegram.send",
        json={
            "client_id": str(client_id),
            "interaction_id": str(interaction_id),
            "body": "Счёт направим завтра.",
        },
        headers={"Origin": ORIGIN, "Idempotency-Key": f"12-10-tg-{uuid.uuid4()}"},
    )
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == telegram_send.CHANNEL_IS_STUBBED

    stub_lines = [fields for event, fields in written if event == "channel.stub"]
    assert stub_lines, f"строки channel.stub нет: {written}"
    assert stub_lines[0]["channel"] == TELEGRAM
    assert stub_lines[0]["reason"] == "forbidden_by_law", stub_lines[0]
    assert "41-ФЗ" in str(stub_lines[0].get("source")), stub_lines[0]
    queued = owner.execute(
        "select count(*) from app.outbound_message where tenant_id = %s", (contour.tenant_id,)
    ).fetchone()
    assert queued == (0,), "запрещённый правом канал принял строку в очередь"


# ---------------------------------------------------------------------------
# L4 — `false`
# ---------------------------------------------------------------------------


async def test_false_on_a_contour_without_channel_rows_creates_none(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """L4: ``false`` на свежем контуре — класс записан, строк канала НЕ появилось.

    Отсутствие строки и так значит «правом не запрещено»; строка, рождённая ``false``,
    была бы декларацией канала, которой никто не делал.
    """
    await _sign_in(client, contour.admin)
    before = _counts(owner, contour.tenant_id)

    _ok(await _send(client, _body(contour.tenant_id, False)))
    _ok(await _send(client, _body(contour.tenant_id, False)))

    assert _channels(owner, contour.tenant_id) == {}
    assert _declared_class(owner, contour.tenant_id) is False
    after = _counts(owner, contour.tenant_id)
    assert after["app.messenger_channel"] == before["app.messenger_channel"] == 0, after
    assert after["app.action_log"] == before["app.action_log"] + 2, (before, after)


async def test_false_after_true_takes_the_law_off_both_rows(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """L4: ``true``, затем ``false`` — флаги сняты у обеих строк, класс ``false``.

    Строки остаются (``enabled = false``): Экран 26 показывает обычное состояние
    канала — у Telegram «не подключён», у WhatsApp его врождённую причину.
    """
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, True)))

    _ok(await _send(client, _body(contour.tenant_id, False)))

    assert _channels(owner, contour.tenant_id) == {
        TELEGRAM: (False, None, False),
        WHATSAPP: (False, None, False),
    }
    assert _declared_class(owner, contour.tenant_id) is False
    screen = await _screen_26(client)
    assert (screen[TELEGRAM], screen[WHATSAPP]) == ("not_configured", "no_public_endpoint"), screen


# ---------------------------------------------------------------------------
# L5 — только булево
# ---------------------------------------------------------------------------

#: Значения, которые не являются ответом «да» или «нет» — P12-22 и B5 («умолчания нет»).
NOT_A_BOOLEAN: Final[dict[str, Any]] = {
    "string-true": "true",
    "string-false": "false",
    "number-one": 1,
    "number-zero": 0,
    "null": None,
    "missing": ...,
}


@pytest.mark.parametrize("value", NOT_A_BOOLEAN.values(), ids=NOT_A_BOOLEAN.keys())
async def test_anything_but_a_boolean_is_refused_and_changes_no_row(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow], value: Any
) -> None:
    """L5: строка, число, ``null`` или отсутствие поля — отказ проверки тела, строк ноль."""
    await _sign_in(client, contour.admin)
    before = _counts(owner, contour.tenant_id)

    _refusal(await _send(client, _body(contour.tenant_id, value)))

    assert _counts(owner, contour.tenant_id) == before


# ---------------------------------------------------------------------------
# Право и чужой контур
# ---------------------------------------------------------------------------


async def test_a_manager_is_refused_by_right_and_changes_no_row(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """У менеджера нет ``tenant:legal_class`` — 403 до транзакции, строк ни одной."""
    await _sign_in(client, contour.manager)
    before = _counts(owner, contour.tenant_id)
    refused = await _send(client, _body(contour.tenant_id, True))
    assert refused.status_code == 403, refused.text
    assert _counts(owner, contour.tenant_id) == before


async def test_a_foreign_contour_is_refused_and_the_neighbour_keeps_its_channels(
    client: AsyncClient,
    contour: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """``contour_id`` соседа — объявленный отказ ДО записи; у соседа не изменилось ничего.

    Шина оставляет строку журнала ``failed`` у контура СПРАШИВАЮЩЕГО (``bus._record_failure``),
    как у ``tenant.create`` и ``tenant.set_theme``.
    """
    from corecrm.app.commands.tenant_set_legal_class import FOREIGN_CONTOUR

    await _sign_in(client, contour.admin)
    mine, theirs = _counts(owner, contour.tenant_id), _counts(owner, neighbour.tenant_id)

    refused = await _send(client, _body(neighbour.tenant_id, True))

    assert refused.status_code == 400, refused.text
    assert refused.json() == {"detail": FOREIGN_CONTOUR}
    assert _counts(owner, neighbour.tenant_id) == theirs
    assert _channels(owner, neighbour.tenant_id) == {}
    after = _counts(owner, contour.tenant_id)
    assert after == {**mine, "app.action_log": mine["app.action_log"] + 1}, (mine, after)


# ---------------------------------------------------------------------------
# Уровень ФАЙЛА — `corecrm tenant configure` (план 12-15, UI-SPEC § Density 7)
# ---------------------------------------------------------------------------
#
# Свежий контур кладёт ПРОХОД `create_tenant` (слаг → идентификатор), класс объявляет файл
# через подкоманду — тем путём, каким его объявит поставка. Узлы медленные: контур, команды
# шины, уборка `loader.wipe_tenant` — только testcontainers.

#: Строка отказа поля — UI-SPEC § Copywriting «Класс по 41-ФЗ» ДОСЛОВНО.
FILE_REGULATED_MISSING: Final = (
    "regulated_41fz: поле обязательно и умолчания не имеет — true, если заказчик госорган, "
    "финансовая организация или субъект НПС (Федеральный закон № 41-ФЗ от 1 апреля 2025 года), "
    "иначе false"
)
FILE_PREFIX: Final = "tenant configure: "

laid = test_tenant_create.laid


def _configure(
    url: str, monkeypatch: pytest.MonkeyPatch, slug: str, directory: Path, text: str
) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "tenant.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    monkeypatch.setenv("CORECRM_DATABASE_URL", url)
    monkeypatch.delenv("CORECRM_CONFIGURE_SHOWN_PATH", raising=False)
    get_settings.cache_clear()
    try:
        return cli.main(
            ["--database-url", url, "tenant", "configure", "--slug", slug, "--from", str(path)]
        )
    finally:
        get_settings.cache_clear()


def _said(text: str) -> list[str]:
    return [line[len(FILE_PREFIX) :] for line in text.splitlines() if line.startswith(FILE_PREFIX)]


def _fresh(
    url: str, monkeypatch: pytest.MonkeyPatch, laid: list[uuid.UUID]
) -> tuple[str, uuid.UUID]:
    """Свежий контур — подкомандой ``tenant create``: тем путём, каким его кладёт поставка."""
    slug = f"l-{uuid.uuid4().hex[:12]}"
    contour_id = contour_id_for(slug)
    laid.append(contour_id)
    created = test_tenant_create._run_cli(url, monkeypatch, *test_tenant_create._cli_args(slug))
    assert created == 0, "контур не лёг"
    return slug, contour_id


def _class_rows(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[Any]:
    return owner.execute(
        "select params from app.action_log where tenant_id = %s and command = %s"
        " and outcome = 'ok' order by id",
        (tenant_id, COMMAND),
    ).fetchall()


@pytest.mark.slow
def test_file_level_a_no_field_refuses_78_and_changes_no_channel_and_no_journal_row(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Критерий 19 (а). Файл без ``regulated_41fz`` — код 78, строка с именем поля и критерием,
    ноль изменённых строк в ``app.messenger_channel`` и ``app.action_log``.

    **Проба срывом:** умолчание ``false`` у поля в валидаторе — этот узел краснеет.
    """
    slug, contour_id = _fresh(app_role_url, monkeypatch, laid)
    before = _counts(owner, contour_id)
    everywhere = owner.execute("select count(*) from app.messenger_channel").fetchone()
    capsys.readouterr()

    code = _configure(
        app_role_url, monkeypatch, slug, tmp_path / "a", '[pipeline]\nstages = ["Заявка"]\n'
    )

    refused = capsys.readouterr()
    lines = _said(refused.err)
    print("(a) stderr:", refused.err, sep="\n")
    assert code == 78, refused.out
    assert FILE_REGULATED_MISSING in lines, lines
    assert lines[-1] == "ничего не применено — ошибок в файле: 1", lines
    assert _counts(owner, contour_id) == before
    assert owner.execute("select count(*) from app.messenger_channel").fetchone() == everywhere
    assert _channels(owner, contour_id) == {}


@pytest.mark.slow
def test_file_level_b_true_forbids_both_messengers_by_law_with_a_journal_row(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Критерий 19 (б). ``true`` — строка части, флаг по праву у обоих каналов, строка журнала."""
    slug, contour_id = _fresh(app_role_url, monkeypatch, laid)
    capsys.readouterr()

    code = _configure(app_role_url, monkeypatch, slug, tmp_path / "b", "regulated_41fz = true\n")

    lines = _said(capsys.readouterr().out)
    print("(b) stdout:", *lines, sep="\n")
    assert code == 0
    assert (
        "  1. Класс по 41-ФЗ — регулируемая организация: Telegram и WhatsApp запрещены правом —"
        " применено этим прогоном"
    ) in lines, lines
    assert {channel: row[2] for channel, row in _channels(owner, contour_id).items()} == {
        TELEGRAM: True,
        WHATSAPP: True,
    }
    rows = _class_rows(owner, contour_id)
    assert len(rows) == 1 and rows[0][0]["regulated_41fz"] is True, rows
    assert _declared_class(owner, contour_id) is True


@pytest.mark.slow
def test_file_level_c_false_lifts_the_ban_and_names_the_class_it_was(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Критерий 19 (в). ``false`` после ``true`` — флаги сняты, строка называет прежний класс."""
    slug, contour_id = _fresh(app_role_url, monkeypatch, laid)
    first = _configure(app_role_url, monkeypatch, slug, tmp_path / "t", "regulated_41fz = true\n")
    assert first == 0
    capsys.readouterr()

    code = _configure(app_role_url, monkeypatch, slug, tmp_path / "f", "regulated_41fz = false\n")

    lines = _said(capsys.readouterr().out)
    print("(c) stdout:", *lines, sep="\n")
    assert code == 0
    assert (
        "  1. Класс по 41-ФЗ — нерегулируемая организация: Telegram и WhatsApp правом не"
        " запрещены — применено этим прогоном (было: регулируемая организация)"
    ) in lines, lines
    assert {channel: row[2] for channel, row in _channels(owner, contour_id).items()} == {
        TELEGRAM: False,
        WHATSAPP: False,
    }
    assert [row[0]["regulated_41fz"] for row in _class_rows(owner, contour_id)] == [True, False]


@pytest.mark.slow
def test_file_level_d_a_quoted_true_is_refused_and_changes_no_row(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Критерий 19 (г). ``"true"`` строкой — отказ (P12-22): непустая строка истинна везде."""
    slug, contour_id = _fresh(app_role_url, monkeypatch, laid)
    before = _counts(owner, contour_id)
    capsys.readouterr()

    code = _configure(app_role_url, monkeypatch, slug, tmp_path / "d", 'regulated_41fz = "true"\n')

    lines = _said(capsys.readouterr().err)
    print("(d) stderr:", *lines, sep="\n")
    assert code == 78
    assert lines[1:] == [
        'regulated_41fz: ожидается true или false без кавычек — в файле «"true"»',
        "ничего не применено — ошибок в файле: 1",
    ], lines
    assert _counts(owner, contour_id) == before
