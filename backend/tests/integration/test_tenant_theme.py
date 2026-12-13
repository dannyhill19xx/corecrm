"""Тема контура: команда ``tenant.set_theme``, ключи ``/api/me`` и ручка логотипа (план ``12-09``).

Критерий 2 фазы 12, PLAT-02 и PLAT-03; решения владельца B1 и B2; UI-SPEC § «Данные,
которые UI обязан получить», P12-15, P12-23, § Density 6 и 8.

**Задача 1 — запись.** Тема ставится ОДНОЙ командой шины, и команда отказывает ТЕМИ
ЖЕ строками, что проход ``tenant configure``: правила — ``app/theme/rules.py``
(план ``12-08``), второй формулировки нет. Отказ правила не меняет ни одной строки ни
в ``app.tenant_config``, ни в ``app.tenant_logo``, ни в ``app.action_log`` — узлы
сверяют ЧИСЛО строк трёх таблиц до и после, владельцем по адресу контура. Байты
логотипа в бессрочный журнал не попадают: в ``params`` — адрес ``logo_sha256``, а
поиск подстроки сигнатуры PNG и base64 начала файла по тексту ``params`` даёт ноль.

**Предел ЧТЕНИЯ логотипа ставит писатель** (``D-12-14``): правило взвешивает то, что
ему дали, а команда не раскрывает base64 длиннее предела — узлы держат это ловушкой
на ``png_size`` и счётчиком длины начала, отданного правилу.

Узлы идут по HTTP — тем путём, каким тему ставит поверхность ``api``: вход
администратора, ``POST /api/commands/tenant.set_theme`` с ключом идемпотентности.
Приборы входа и двух контуров — у ``test_auth`` импортом (второй онбординг разошёлся
бы с первым молча).
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from collections.abc import Iterator
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient, Response
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.app.bus import REDACTED
from corecrm.app.theme import rules
from corecrm.app.theme.rules import LOGO_MAX_BYTES
from tests.integration import test_auth
from tests.unit import test_image_header as logos

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login
ORIGIN: Final = test_auth.ORIGIN

app_role_url = test_auth.app_role_url
contour = test_auth.contour
neighbour = test_auth.neighbour
client = test_auth.client

pytestmark = [pytest.mark.db]

#: Имя команды и её адрес на поверхности ``api`` — одной строкой на оба.
COMMAND: Final = "tenant.set_theme"
COMMAND_PATH: Final = f"/api/commands/{COMMAND}"

#: Образец § Color дословно: светлая ``#2d5bd1``/``#ffffff``, тёмная ``#7aa5ff``/``#111111``.
#: Светлый акцент прислан ПРОПИСНЫМИ — хранится строчными (P12-04).
SAMPLE_ACCENT: Final[dict[str, dict[str, str]]] = {
    "light": {"accent": "#2D5BD1", "accent_foreground": "#FFFFFF"},
    "dark": {"accent": "#7aa5ff", "accent_foreground": "#111111"},
}
SAMPLE_STORED: Final = ("#2d5bd1", "#ffffff", "#7aa5ff", "#111111")

#: Логотип образца — 112 × 24, размер вордмарка скелета. Строится узлом (stdlib).
SAMPLE_LOGO: Final = logos.png(112, 24)

#: Три таблицы, число строк которых держат узлы отказа.
THEME_TABLES: Final[tuple[str, ...]] = ("app.tenant_config", "app.tenant_logo", "app.action_log")

#: Колонки темы строки конфигурации — в порядке ревизии ``0045``.
CONFIG_COLUMNS: Final = (
    "accent_light, accent_foreground_light, accent_dark, accent_foreground_dark,"
    " logo_sha256, logo_mime, logo_width, logo_height"
)


# ---------------------------------------------------------------------------
# Приборы
# ---------------------------------------------------------------------------


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им узлы СЧИТАЮТ строки по адресу контура, а не действуют."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _body(
    contour_id: uuid.UUID,
    *,
    accent: dict[str, dict[str, str]] | None = None,
    logo: bytes | None = None,
    reset: bool | None = None,
) -> dict[str, Any]:
    """Тело команды. Ключ уходит ТОЛЬКО названным — как его пришлёт вызывающий."""
    body: dict[str, Any] = {"contour_id": str(contour_id)}
    if accent is not None:
        body["accent"] = accent
    if logo is not None:
        body["logo"] = _b64(logo)
    if reset is not None:
        body["reset"] = reset
    return body


async def _send(http: AsyncClient, body: dict[str, Any], *, key: str | None = None) -> Response:
    return await http.post(
        COMMAND_PATH,
        json=body,
        headers={"Origin": ORIGIN, "Idempotency-Key": key or f"12-09-{uuid.uuid4()}"},
    )


async def _sign_in(http: AsyncClient, person: Person) -> None:
    http.cookies.clear()
    signed = await login(http, person)
    assert signed.status_code == 204, signed.text


def _rows(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Число строк трёх таблиц у контура — ОДНИМ запросом владельца по адресу."""
    counts: dict[str, int] = {}
    for table in THEME_TABLES:
        row = owner.execute(
            f"select count(*) from {table} where tenant_id = %s",
            (tenant_id,),
        ).fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


def _config(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[Any, ...] | None:
    return owner.execute(
        f"select {CONFIG_COLUMNS} from app.tenant_config where tenant_id = %s",
        (tenant_id,),
    ).fetchone()


def _refusal_lines(response: Response) -> list[str]:
    """Строки отказа проверки тела — без префикса pydantic ``Value error, ``."""
    assert response.status_code == 422, (
        f"ждали отказ проверки (422), получили {response.status_code}: {response.text[:400]}"
    )
    return [str(item["msg"]).removeprefix("Value error, ") for item in response.json()["detail"]]


def _ok(response: Response) -> int:
    assert response.status_code == 200, f"{response.status_code}: {response.text[:400]}"
    outcome = response.json()
    assert outcome["outcome"] == "ok", outcome
    return int(outcome["action_id"])


# ---------------------------------------------------------------------------
# Задача 1: команда
# ---------------------------------------------------------------------------


async def test_the_command_writes_the_sample_theme_and_journals_the_hash_not_the_bytes(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """K1: образец § Color и PNG 112 × 24 — строка конфигурации, байты, одна строка журнала.

    Акцент хранится строчными при прописном вводе; метаданные логотипа — те, что
    правило прочитало из заголовка. В ``params`` — ``logo_sha256``, а ключ ``logo``
    скрыт тем же механизмом, что пароль ``user.create``; сигнатуры PNG и base64
    начала файла в тексте ``params`` нет.
    """
    await _sign_in(client, contour.admin)
    before = _rows(owner, contour.tenant_id)

    action_id = _ok(
        await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO))
    )

    sha = _sha(SAMPLE_LOGO)
    assert _config(owner, contour.tenant_id) == (*SAMPLE_STORED, sha, "image/png", 112, 24)
    stored = owner.execute(
        "select mime, width, height, bytes from app.tenant_logo"
        " where tenant_id = %s and sha256 = %s",
        (contour.tenant_id, sha),
    ).fetchone()
    assert stored is not None, "байтов логотипа нет по адресу его хэша"
    assert (stored[0], stored[1], stored[2], bytes(stored[3])) == (
        "image/png",
        112,
        24,
        SAMPLE_LOGO,
    )

    after = _rows(owner, contour.tenant_id)
    assert after == {table: before[table] + 1 for table in THEME_TABLES}, (before, after)

    row = owner.execute(
        "select command, reversibility, params, params::text from app.action_log where id = %s",
        (action_id,),
    ).fetchone()
    assert row is not None
    command, reversibility, params, text = row
    params = params if isinstance(params, dict) else json.loads(params)
    assert (command, reversibility) == (COMMAND, "irreversible")
    assert params.get("logo") == REDACTED, f"ключ logo в params: {str(params.get('logo'))[:80]!r}"
    assert params.get("logo_sha256") == sha, params
    for needle in ("PNG", _b64(SAMPLE_LOGO)[:16], _b64(SAMPLE_LOGO)[-16:]):
        assert needle not in str(text), f"байты логотипа в бессрочном журнале: {needle!r} в params"


async def test_the_command_repeated_with_a_new_key_does_not_double_the_bytes(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """K2: тот же логотип вторым действием — строка байтов одна (адрес по содержимому)."""
    await _sign_in(client, contour.admin)
    body = _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO)
    _ok(await _send(client, body))
    before = _rows(owner, contour.tenant_id)
    _ok(await _send(client, body))
    after = _rows(owner, contour.tenant_id)

    assert after["app.tenant_logo"] == before["app.tenant_logo"] == 1, (before, after)
    assert after["app.tenant_config"] == 1
    assert after["app.action_log"] == before["app.action_log"] + 1


#: Три отказа контраста и отказ серого (§ Color, § Copywriting «Тема») — ДОСЛОВНО.
#: Вторая тема каждого случая — образец, чтобы отказ был ровно один.
ACCENT_REFUSALS: Final[dict[str, tuple[dict[str, dict[str, str]], str]]] = {
    "light-text-3-69": (
        {
            "light": {"accent": "#4c7dff", "accent_foreground": "#ffffff"},
            "dark": SAMPLE_ACCENT["dark"],
        },
        "theme.light: текст на акценте не читается — контраст 3,69:1 между "
        "accent_foreground #ffffff и accent #4c7dff, нужно не меньше 4,5:1",
    ),
    "light-text-3-16": (
        {
            "light": {"accent": "#00a17f", "accent_foreground": "#fbfbfb"},
            "dark": SAMPLE_ACCENT["dark"],
        },
        "theme.light: текст на акценте не читается — контраст 3,16:1 между "
        "accent_foreground #fbfbfb и accent #00a17f, нужно не меньше 4,5:1",
    ),
    "dark-merges-1-63": (
        {
            "light": SAMPLE_ACCENT["light"],
            "dark": {"accent": "#1f3a93", "accent_foreground": "#ffffff"},
        },
        "theme.dark: акцент сливается с поверхностью всплывающих слоёв — контраст 1,63:1 "
        "между accent #1f3a93 и #1f1f1f, нужно не меньше 3:1, иначе кольцо фокуса и полоса "
        "активного пункта станут невидимы",
    ),
    "foreground-not-grey": (
        {
            "light": {"accent": "#2d5bd1", "accent_foreground": "#fffff0"},
            "dark": SAMPLE_ACCENT["dark"],
        },
        "theme.light.accent_foreground: текст на акценте задаётся оттенком серого — три "
        "равные пары, например #ffffff или #111111",
    ),
}


@pytest.mark.parametrize(("accent", "line"), ACCENT_REFUSALS.values(), ids=ACCENT_REFUSALS.keys())
async def test_the_command_refuses_each_accent_with_the_rule_line_and_writes_nothing(
    client: AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    accent: dict[str, dict[str, str]],
    line: str,
) -> None:
    """K3, акцент: строка § Copywriting дословно, и только она; строк базы — ни одной."""
    await _sign_in(client, contour.admin)
    before = _rows(owner, contour.tenant_id)
    assert _refusal_lines(await _send(client, _body(contour.tenant_id, accent=accent))) == [line]
    assert _rows(owner, contour.tenant_id) == before


def _command_logo_name() -> str:
    from corecrm.app.commands.tenant_set_theme import LOGO_SHOWN_NAME

    return LOGO_SHOWN_NAME


@pytest.mark.parametrize(("make", "name", "lines"), logos.SEVEN.values(), ids=logos.SEVEN.keys())
async def test_the_command_refuses_each_logo_with_the_rule_line_and_writes_nothing(
    client: AsyncClient,
    contour: Contour,
    owner: psycopg.Connection[TupleRow],
    make: Any,
    name: str,
    lines: list[str],
) -> None:
    """K3, логотип: семь файлов § Density 6 — те же построители, что у правила (``12-08``).

    Имени файла у команды нет: строка называет логотип именем, объявленным командой
    (:data:`LOGO_SHOWN_NAME`), всё остальное в строке — дословно строка правила.
    """
    shown = _command_logo_name()
    expected = [item.replace(f"«{name}»", f"«{shown}»") for item in lines]
    await _sign_in(client, contour.admin)
    before = _rows(owner, contour.tenant_id)
    refused = await _send(client, _body(contour.tenant_id, logo=make()))
    assert _refusal_lines(refused) == expected
    assert _rows(owner, contour.tenant_id) == before


async def test_the_command_reset_clears_the_theme_and_keeps_the_bytes(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """K4: явное снятие (P12-23) — восемь колонок темы ``null``, байты на месте.

    Байты неизменны и не удаляются: прежний образ строки конфигурации (``zz_audit``)
    находит их по ``logo_sha256`` — возврат темы = повторный прогон прежнего файла.
    """
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO)))
    _ok(await _send(client, _body(contour.tenant_id, reset=True)))

    assert _config(owner, contour.tenant_id) == (None,) * 8
    assert _rows(owner, contour.tenant_id)["app.tenant_logo"] == 1, "снятие темы удалило байты"


async def test_the_command_refuses_reset_with_a_theme_and_a_section_that_names_nothing(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """K4: ``reset`` вместе с акцентом — отказ; ни акцента, ни логотипа без ``reset`` — отказ."""
    from corecrm.app.commands.tenant_set_theme import NOTHING_NAMED, RESET_WITH_THEME

    await _sign_in(client, contour.admin)
    before = _rows(owner, contour.tenant_id)
    together = _body(contour.tenant_id, accent=SAMPLE_ACCENT, reset=True)
    assert _refusal_lines(await _send(client, together)) == [RESET_WITH_THEME]
    with_logo = _body(contour.tenant_id, logo=SAMPLE_LOGO, reset=True)
    assert _refusal_lines(await _send(client, with_logo)) == [RESET_WITH_THEME]
    assert _refusal_lines(await _send(client, _body(contour.tenant_id))) == [NOTHING_NAMED]
    nothing = _body(contour.tenant_id, reset=False)
    assert _refusal_lines(await _send(client, nothing)) == [NOTHING_NAMED]
    assert _rows(owner, contour.tenant_id) == before


async def test_the_command_section_is_declarative_whatever_is_not_named_is_cleared(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Раздел темы декларативен ЦЕЛИКОМ: акцент без логотипа снимает логотип, и наоборот."""
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO)))

    _ok(await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT)))
    assert _config(owner, contour.tenant_id) == (*SAMPLE_STORED, None, None, None, None)

    _ok(await _send(client, _body(contour.tenant_id, logo=SAMPLE_LOGO)))
    assert _config(owner, contour.tenant_id) == (
        None,
        None,
        None,
        None,
        _sha(SAMPLE_LOGO),
        "image/png",
        112,
        24,
    )


async def test_the_command_refuses_a_manager_by_right(
    client: AsyncClient, contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """K5: у менеджера нет ``tenant:theme`` — 403 до транзакции, строк ни одной."""
    await _sign_in(client, contour.manager)
    before = _rows(owner, contour.tenant_id)
    refused = await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT))
    assert refused.status_code == 403, refused.text
    assert _rows(owner, contour.tenant_id) == before


async def test_the_command_refuses_a_foreign_contour(
    client: AsyncClient,
    contour: Contour,
    neighbour: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """K5: ``contour_id`` соседа — объявленный отказ ДО записи; тема соседа не тронута.

    Шина оставляет строку журнала ``failed`` у контура СПРАШИВАЮЩЕГО — след попытки
    (``bus._record_failure``), как у ``tenant.create``; у соседа не меняется ничего.
    """
    from corecrm.app.commands.tenant_set_theme import FOREIGN_CONTOUR

    await _sign_in(client, contour.admin)
    mine, theirs = _rows(owner, contour.tenant_id), _rows(owner, neighbour.tenant_id)
    refused = await _send(client, _body(neighbour.tenant_id, accent=SAMPLE_ACCENT))
    assert refused.status_code == 400, refused.text
    assert refused.json() == {"detail": FOREIGN_CONTOUR}

    assert _rows(owner, neighbour.tenant_id) == theirs
    after = _rows(owner, contour.tenant_id)
    assert after == {**mine, "app.action_log": mine["app.action_log"] + 1}, (mine, after)
    failed = owner.execute(
        "select outcome from app.action_log where tenant_id = %s and command = %s",
        (contour.tenant_id, COMMAND),
    ).fetchall()
    assert [row[0] for row in failed] == ["failed"]


# --- предел чтения (D-12-14) --------------------------------------------------------------


def _validate(logo: str) -> Any:
    from corecrm.app.commands.tenant_set_theme import SetTenantTheme

    return SetTenantTheme.model_validate({"contour_id": str(uuid.uuid4()), "logo": logo})


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Длины байтов, отданных правилу; цепочка чанков — ловушка (она шла бы по началу)."""
    lengths: list[int] = []
    sniff = rules.sniff

    def counting(data: bytes) -> Any:
        lengths.append(len(data))
        return sniff(data)

    def trap(_data: bytes) -> tuple[int, int]:
        raise AssertionError("правило прошло цепочку чанков файла больше предела")

    monkeypatch.setattr(rules, "sniff", counting)
    monkeypatch.setattr(rules, "png_size", trap)
    return lengths


@pytest.mark.parametrize("wrapped", [False, True], ids=["one-line", "mime-wrapped"])
def test_the_command_does_not_open_a_logo_over_the_read_limit(
    handed: list[int], wrapped: bool
) -> None:
    """Мегабайт в base64 — строка веса с ИСТИННЫМ весом, а правило видит лишь начало.

    Вес считается по длине записи (знаки алфавита base64, переносы строк не в счёт),
    начало для типа — ``LOGO_HEAD_BYTES``; раскрыть мегабайт и пройти его цепочку
    значило бы прочитать в память всё, что прислал вызывающий, ДО отказа.
    """
    data = logos.png(640, 136, noise=True, total=1024 * 1024)
    encoded = base64.encodebytes(data).decode("ascii") if wrapped else _b64(data)
    with pytest.raises(ValidationError) as refused:
        _validate(encoded)
    errors = refused.value.errors()
    assert [str(item["msg"]).removeprefix("Value error, ") for item in errors] == [
        logos.weight_line(_command_logo_name(), 1024)
    ]
    assert handed and max(handed) <= rules.LOGO_HEAD_BYTES, handed


def test_the_command_tells_the_type_of_an_oversized_file_first(handed: list[int]) -> None:
    """Порядок правила сохранён и у большого файла: тип раньше веса (GIF в мегабайт)."""
    with pytest.raises(ValidationError) as refused:
        _validate(_b64(logos.GIF + bytes(1024 * 1024)))
    assert [str(item["msg"]).removeprefix("Value error, ") for item in refused.value.errors()] == [
        logos.other_line(_command_logo_name())
    ]
    assert max(handed) <= rules.LOGO_HEAD_BYTES


def test_the_command_read_limit_does_not_refuse_the_limit_itself() -> None:
    """Ровно 262 144 байта принимаются, переносы строк base64 — тоже; 262 145 — «257 КБ»."""
    exact = logos.png(112, 24, total=LOGO_MAX_BYTES)
    assert _validate(_b64(exact)).logo == exact
    assert _validate(base64.encodebytes(exact).decode("ascii")).logo == exact
    with pytest.raises(ValidationError) as refused:
        _validate(_b64(logos.png(112, 24, total=LOGO_MAX_BYTES + 1)))
    assert [str(item["msg"]).removeprefix("Value error, ") for item in refused.value.errors()] == [
        logos.weight_line(_command_logo_name(), 257)
    ]


# ---------------------------------------------------------------------------
# Задача 2: сессия отдаёт тему, ручка отдаёт логотип СВОЕГО контура
# ---------------------------------------------------------------------------

#: Адрес ручки логотипа (UI-SPEC § «Данные…»). Параметр ``v`` — только кэшу.
LOGO_PATH: Final = "/api/tenant/logo"

#: Заголовки ответа с байтами — дословно UI-SPEC § «Данные…» (T-12-09-03).
LOGO_HEADERS: Final[dict[str, str]] = {
    "x-content-type-options": "nosniff",
    "cache-control": "private, max-age=31536000, immutable",
    "content-security-policy": "default-src 'none'",
}

#: Тема соседа — ДРУГАЯ во всех четырёх значениях и в логотипе: ответ, перепутавший
#: контуры, обязан различаться любым из них.
NEIGHBOUR_ACCENT: Final[dict[str, dict[str, str]]] = {
    "light": {"accent": "#1f3a93", "accent_foreground": "#ffffff"},
    "dark": {"accent": "#19ebbf", "accent_foreground": "#0f0f0f"},
}
NEIGHBOUR_LOGO: Final = logos.png(120, 24)


def _expected_accent(accent: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Ответ ``/api/me`` — хранимая форма: строчные."""
    return {
        theme: {key: value.lower() for key, value in pair.items()} for theme, pair in accent.items()
    }


def _keys_anywhere(value: object) -> set[str]:
    """Все ключи JSON-тела на любой глубине — «ключа нет» значит нет нигде."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(str(key))
            found |= _keys_anywhere(item)
    elif isinstance(value, list):
        for item in value:
            found |= _keys_anywhere(item)
    return found


async def _me(http: AsyncClient) -> dict[str, Any]:
    response = await http.get("/api/me")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _who_got(response: Response) -> str:
    """Чем был ответ ручки логотипа — словами для сообщения узла."""
    if response.content == SAMPLE_LOGO:
        return "логотип ПЕРВОГО контура"
    if response.content == NEIGHBOUR_LOGO:
        return "логотип соседа"
    return f"код {response.status_code}"


async def test_me_carries_null_accent_and_logo_for_a_contour_without_a_theme(
    client: AsyncClient, contour: Contour
) -> None:
    """M1: темы нет — ключи ЕСТЬ, значения ``null`` (правило ``SystemVersion``)."""
    await _sign_in(client, contour.admin)
    body = await _me(client)
    assert "accent" in body and "logo" in body, f"ключей темы нет: {sorted(body)}"
    assert (body["accent"], body["logo"]) == (None, None)


def test_the_theme_keys_of_me_are_required_and_nullable_in_the_contract() -> None:
    """M1: в контракте оба ключа обязательны и допускают ``null`` — необязательных нет."""
    from corecrm.api.app import create_app

    schemas = create_app().openapi()["components"]["schemas"]
    me = schemas["Me"]
    for key, ref in (("accent", "TenantAccent"), ("logo", "TenantLogoRef")):
        assert key in me["properties"], f"в Me нет {key}: {sorted(me['properties'])}"
        assert key in me["required"], f"{key} объявлен необязательным"
        assert me["properties"][key]["anyOf"] == [
            {"$ref": f"#/components/schemas/{ref}"},
            {"type": "null"},
        ], me["properties"][key]
    assert sorted(schemas["TenantAccent"]["required"]) == ["dark", "light"]
    assert sorted(schemas["AccentPair"]["required"]) == ["accent", "accent_foreground"]
    assert sorted(schemas["TenantLogoRef"]["required"]) == ["height", "sha256", "width"]


async def test_me_carries_the_theme_once_it_is_set(client: AsyncClient, contour: Contour) -> None:
    """M2: после образца — четыре hex строчными и ``{sha256, width, height}`` логотипа."""
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO)))
    body = await _me(client)
    assert body["accent"] == _expected_accent(SAMPLE_ACCENT)
    assert body["logo"] == {"sha256": _sha(SAMPLE_LOGO), "width": 112, "height": 24}


async def test_the_contour_choice_and_the_anonymous_version_carry_no_theme(
    client: AsyncClient, contour: Contour, neighbour: Contour
) -> None:
    """M3 (B2, T-12-09-02): до входа бренд не узнаётся — ни в 409, ни в ``/api/system/version``.

    Тема поставлена ОБОИМ контурам до вопроса: отсутствие ключей в пустом контуре
    ничего не доказывало бы. Ищутся и ключи на любой глубине, и сами значения —
    адреса обоих логотипов и все восемь hex.
    """
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO)))
    await _sign_in(client, neighbour.admin)
    theirs = _body(neighbour.tenant_id, accent=NEIGHBOUR_ACCENT, logo=NEIGHBOUR_LOGO)
    _ok(await _send(client, theirs))
    client.cookies.clear()
    await test_auth.create_person_as(
        client, neighbour.admin, email=contour.admin.email, password=contour.admin.password
    )
    needles = {
        _sha(SAMPLE_LOGO),
        _sha(NEIGHBOUR_LOGO),
        *SAMPLE_STORED,
        *(value for pair in NEIGHBOUR_ACCENT.values() for value in pair.values()),
    }

    asked = await login(client, contour.admin)
    assert asked.status_code == 409, asked.text
    version = await client.get("/api/system/version")
    assert version.status_code == 200, version.text

    for where, response in (("409 выбора контура", asked), ("/api/system/version", version)):
        assert not {"accent", "logo"} & _keys_anywhere(response.json()), (
            f"{where} несёт ключ темы: {sorted(_keys_anywhere(response.json()))}"
        )
        leaked = sorted(needle for needle in needles if needle in response.text.lower())
        assert leaked == [], f"{where} называет тему контура до входа: {leaked}"


async def test_the_logo_route_answers_401_404_and_200_with_the_headers(
    client: AsyncClient, contour: Contour
) -> None:
    """M4: без сессии — 401; логотипа нет — 404; есть — 200, байты и заголовки дословно."""
    from corecrm.api.clients import NOT_FOUND_DETAIL

    client.cookies.clear()
    anonymous = await client.get(LOGO_PATH, params={"v": _sha(SAMPLE_LOGO)})
    assert anonymous.status_code == 401, f"{anonymous.status_code}: {anonymous.text[:200]}"

    await _sign_in(client, contour.admin)
    missing = await client.get(LOGO_PATH, params={"v": _sha(SAMPLE_LOGO)})
    assert (missing.status_code, missing.json()) == (404, {"detail": NOT_FOUND_DETAIL})

    _ok(await _send(client, _body(contour.tenant_id, logo=SAMPLE_LOGO)))
    found = await client.get(LOGO_PATH, params={"v": _sha(SAMPLE_LOGO)})
    assert found.status_code == 200, found.text[:200]
    assert found.content == SAMPLE_LOGO
    assert found.headers["content-type"] == "image/png"
    for name, value in LOGO_HEADERS.items():
        assert found.headers.get(name) == value, f"{name}: {found.headers.get(name)!r}"

    _ok(await _send(client, _body(contour.tenant_id, reset=True)))
    cleared = await client.get(LOGO_PATH, params={"v": _sha(SAMPLE_LOGO)})
    assert cleared.status_code == 404, "снятая тема по-прежнему отдаёт логотип"


async def test_the_logo_route_answers_the_stored_mime_of_a_webp(
    client: AsyncClient, contour: Contour
) -> None:
    """M4: тип ответа — СОХРАНЁННЫЙ тип, а не догадка: WebP отдаётся ``image/webp``."""
    webp = logos.webp("vp8l.webp")
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, logo=webp)))
    found = await client.get(LOGO_PATH, params={"v": _sha(webp)})
    assert (found.status_code, found.headers.get("content-type")) == (200, "image/webp")
    assert found.content == webp


async def test_two_contours_two_themes_each_session_reads_its_own(
    client: AsyncClient, contour: Contour, neighbour: Contour
) -> None:
    """M5 (§ Density 8, форма P11-05): две сессии, два тенанта, один контур.

    Сессия соседа получает СВОЙ акцент; по адресу логотипа — свой логотип или 404, и
    никогда байты первого контура, даже с адресом первого в ``v``.
    """
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, accent=SAMPLE_ACCENT, logo=SAMPLE_LOGO)))
    mine = _sha(SAMPLE_LOGO)

    await _sign_in(client, neighbour.admin)
    before = await client.get(LOGO_PATH, params={"v": mine})
    assert before.status_code == 404, f"сосед без логотипа получил {_who_got(before)}"
    assert (await _me(client))["accent"] is None

    theirs_body = _body(neighbour.tenant_id, accent=NEIGHBOUR_ACCENT, logo=NEIGHBOUR_LOGO)
    _ok(await _send(client, theirs_body))
    theirs = _sha(NEIGHBOUR_LOGO)
    body = await _me(client)
    assert body["accent"] == _expected_accent(NEIGHBOUR_ACCENT)
    assert body["logo"] == {"sha256": theirs, "width": 120, "height": 24}
    for v in (mine, theirs):
        got = await client.get(LOGO_PATH, params={"v": v})
        assert (got.status_code, got.content) == (200, NEIGHBOUR_LOGO), (
            f"сессия соседа по v={v[:12]}… получила {_who_got(got)}"
        )

    await _sign_in(client, contour.admin)
    body = await _me(client)
    assert body["accent"] == _expected_accent(SAMPLE_ACCENT)
    assert body["logo"] == {"sha256": mine, "width": 112, "height": 24}
    got = await client.get(LOGO_PATH, params={"v": theirs})
    assert (got.status_code, got.content) == (200, SAMPLE_LOGO), _who_got(got)


@pytest.mark.parametrize(
    "query",
    [None, "", "not-a-hash", "0" * 64],
    ids=["no-v", "empty-v", "garbage-v", "zero-hash-v"],
)
async def test_the_v_parameter_never_chooses_the_bytes(
    client: AsyncClient, contour: Contour, query: str | None
) -> None:
    """M6: ``v`` любой — те же байты своего контура; параметр нужен только кэшу браузера."""
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, logo=SAMPLE_LOGO)))
    params = None if query is None else {"v": query}
    got = await client.get(LOGO_PATH, params=params)
    assert (got.status_code, got.content) == (200, SAMPLE_LOGO)


#: Ответ по адресу, который НЕ называет текущий логотип: байты те же, кэш — никакой
#: (WR-B03 = WR-F01). Остальные два заголовка безопасности — те же, что у ``LOGO_HEADERS``.
UNBOUND_HEADERS: Final[dict[str, str]] = {
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'",
}


async def test_the_logo_route_marks_immutable_only_the_address_of_its_own_bytes(
    client: AsyncClient, contour: Contour
) -> None:
    """M7 (WR-B03 = WR-F01). Логотип A сменили на B: адрес ``?v=A`` не кэширует байты B.

    Вкладка держит ``/api/me`` с ``logo.sha256 = A``; администратор ставит B; ``<img>``
    просит ``?v=A``. Ручка отдаёт байты B (выбирает их RLS, а не ``v``, — T-12-09-01), и с
    заголовком ``immutable`` браузер хранил бы их под адресом A год: после возврата темы к
    A этот браузер показывал бы B. Адрес без ``v`` содержимого не называет вовсе.
    ``immutable`` — только когда ``v`` равен хэшу отданных байтов.
    """
    await _sign_in(client, contour.admin)
    _ok(await _send(client, _body(contour.tenant_id, logo=SAMPLE_LOGO)))
    _ok(await _send(client, _body(contour.tenant_id, logo=NEIGHBOUR_LOGO)))

    for params in ({"v": _sha(SAMPLE_LOGO)}, {"v": "not-a-hash"}, None):
        stale = await client.get(LOGO_PATH, params=params)
        assert (stale.status_code, stale.content) == (200, NEIGHBOUR_LOGO), params
        seen = {name: stale.headers.get(name) for name in UNBOUND_HEADERS}
        assert seen == UNBOUND_HEADERS, f"адрес {params} не называет отданные байты: {seen}"

    current = await client.get(LOGO_PATH, params={"v": _sha(NEIGHBOUR_LOGO)})
    assert (current.status_code, current.content) == (200, NEIGHBOUR_LOGO)
    for name, value in LOGO_HEADERS.items():
        assert current.headers.get(name) == value, f"{name}: {current.headers.get(name)!r}"
