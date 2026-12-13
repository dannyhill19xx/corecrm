"""Два процесса канала: приём опросом и отправка из очереди тенанта.

Предмет полосы — ПРОЦЕССЫ (``corecrm tgingest`` и ``corecrm tgsend``), а не
цепочка записи и не правило лимита: первую доказывает
``test_messenger_ingest.py``, второе — ``test_outbound_queue.py``. Здесь
доказывается то, чего оттуда не видно.

ЧТО ЛОВИТСЯ, ПО ОДНОМУ СИМПТОМУ НА УЗЕЛ
---------------------------------------

* **Курсор продвинулся ДО фиксации.** Симптом самый дорогой из возможных:
  входящее потеряно БЕЗВОЗВРАТНО — платформа считает апдейт принятым и больше
  его не отдаст. Узел строит подставную платформу, которая ПОДТВЕРЖДАЕТ
  апдейты по ``offset`` ровно так, как это делает Bot API, и роняет цепочку
  между записью и продвижением.
* **Повтор апдейта завёл вторую запись.** Считается ЧИСЛОМ строк: «дубля нет»
  зелено и там, где первая запись потерялась.
* **Заглушённый канал всё-таки опрошен.** Считается числом обращений к
  платформе, а не отсутствием ошибок.
* **Строка заглушки пишется на каждом обороте цикла.** Второй дом утонул бы в
  себе; частота объявлена ЧИСЛОМ и проверяется вторым проходом.
* **Отметка наблюдения (``last_seen_at``) не пишется.** Тогда ветка Экрана 26
  «Подключён · последнее сообщение …» непроизводима вовсе, а её узел зелен на
  обстановке, которой не бывает.
* **Процесс молча вышел, не найдя каналов.** Тихий выход неотличим от
  работающего приёма — то же правило, что у заглушки.
* **Вебхук установлен, а процесс опрашивает.** ``getUpdates`` и вебхук
  взаимоисключающи; без ранней проверки симптом «канал молчит» необъясним.
* **Константа лимита переехала в процесс.** Правило лимита живёт одним домом
  (``app/messenger/outbound.py``); число в цикле — второй дом, расходящийся
  молча.
* **Кто-то зовёт дверь забора мимо очереди.** Взаимная исключённость заборов
  стоит у ВЫЗЫВАЮЩЕГО (решение ``D13``), и остаточный риск ровно один: будущий
  вызывающий пойдёт в дверь напрямую. Гейт разбором исходников — здесь.
* **Строка застряла в состоянии отправки.** Процесс, умерший между забором и
  пометкой, держал бы чат навсегда: предикат двери не отдаёт чат, пока в нём
  есть попытка в полёте.

Настоящих сообщений наружу полоса не шлёт: транспорт подставной
(``httpx.MockTransport``), живая отправка — предмет приёмки координатора
(план ``07-17``).
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import re
import subprocess
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.app.messenger import outbound
from tests.boundary import test_delivery_contract as delivery
from tests.integration import test_agent_shadow, test_auth, test_telegram_send
from tests.unit.test_messenger_session import window_declarations

pytestmark = [pytest.mark.db]

# Фикстуры заимствуются, а не переписываются: второй дом формы разошёлся бы с
# первым молча (урок `D9`).
app_role_url = test_auth.app_role_url
database = test_agent_shadow.database
owner = test_telegram_send.owner

#: Таблица очереди — имя берётся у полосы двери по той же причине.
QUEUE_TABLE = test_telegram_send.QUEUE_TABLE

#: Чат подставной платформы. Целое, потому что другого адреса Bot API не
#: принимает (``send_message(chat_id: int)``).
CHAT_ID = -1001234

#: Корень исходников бэкенда: гейт обхода двери разбирает ВСЁ дерево ПРОДУКТА.
#:
#: Именно ``src``, а не ``backend``: полосы и ревизии зовут дверь законно
#: (``test_telegram_send`` доказывает её поведение поштучно, ``0027`` её создаёт),
#: и прибор, накрывший их, был бы красен на собственных доказательствах. Граница
#: объявлена, а не подразумевается; корень проверяется на невакуумность числом
#: разобранных модулей.
SRC_ROOT = pathlib.Path(cli.__file__).resolve().parents[1]

#: Дверь забора. Имя одно на весь гейт: разошедшиеся имена дали бы пробу,
#: которая ничего не стережёт.
CLAIM_DOOR = "app.outbound_claim"

#: Единственный законный вызывающий двери забора (решение ``D13``).
CLAIM_DOOR_HOME = "corecrm/app/messenger/outbound.py"


# ---------------------------------------------------------------------------
# Приборы разбора: признак ищется в РАЗОБРАННОМ коде, а не в тексте файла
# ---------------------------------------------------------------------------


def _limit_numbers() -> set[tuple[str, float]]:
    """Числа ПРАВИЛА отправки — из его единственного дома, а не переписанные сюда.

    Вид литерала (``int``/``float``) входит в ключ намеренно: окно лимита есть
    ``1.0``, и без различения вида прибор краснел бы на ``update_id + 1`` —
    то есть на арифметике курсора, к правилу отправки отношения не имеющей.
    """
    numbers = {
        ("float", float(outbound.MIN_INTERVAL_PER_CHAT_SECONDS)),
        ("int", float(outbound.MAX_SEND_ATTEMPTS)),
    }
    return numbers | {("float", float(step)) for step in outbound.RETRY_BACKOFF_SECONDS}


def _is_channel_name(name: str) -> bool:
    """Имя принадлежит процессам канала: ``_tg…``, ``TG_…``, ``_cmd_tg…``."""
    return name.lower().startswith(("_tg", "tg_", "_cmd_tg"))


def _channel_numbers(source: str) -> set[tuple[str, float]]:
    """Числовые литералы функций и констант КАНАЛА — по AST, а не по подстроке."""
    tree = ast.parse(source)
    regions: list[ast.AST] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if _is_channel_name(node.name):
                regions.append(node)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and _is_channel_name(t.id) for t in targets):
                regions.append(node)

    found: set[tuple[str, float]] = set()
    for region in regions:
        for node in ast.walk(region):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, int | float)
                and not isinstance(node.value, bool)
            ):
                kind = "int" if isinstance(node.value, int) else "float"
                found.add((kind, float(node.value)))
    return found


def _opens_the_claim_door(source: str) -> bool:
    """Зовёт ли этот исходник дверь забора.

    Строковая константа, стоящая ОТДЕЛЬНЫМ выражением (докстрока модуля, класса
    или функции), вызовом не является; комментарии в AST не попадают вовсе.
    Прибор, красный на объяснении двери, сначала сужают, а потом выключают.
    """
    tree = ast.parse(source)
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return any(
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and CLAIM_DOOR in node.value
        and id(node) not in prose
        for node in ast.walk(tree)
    )


# ---------------------------------------------------------------------------
# Подставная платформа: она ПОДТВЕРЖДАЕТ апдейты, а не просто отдаёт их
# ---------------------------------------------------------------------------


class FakePlatform:
    """Bot API настолько, насколько это нужно для утверждений о курсоре.

    **Подтверждение — несущая часть подделки, а не удобство.** Первоисточник:
    «Incoming updates are stored on the server until the bot receives them
    either way». Приём означает вызов ``getUpdates`` со СЛЕДУЮЩИМ ``offset``:
    до него апдейт лежит на сервере и будет выдан снова, после — исчезает
    навсегда. Подделка, отдающая один и тот же список бесконечно, сделала бы
    узел про потерю неспособным покраснеть — то есть холостым (случай №3
    каталога: узел построен так, что проба над ним не властна).
    """

    def __init__(self, updates: list[dict[str, Any]], *, webhook: str = "") -> None:
        self.pending = list(updates)
        self.webhook = webhook
        self.sent: list[dict[str, Any]] = []
        self.get_updates_calls = 0
        self.send_failures: list[dict[str, Any]] = []
        self._next_message_id = 900

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", maxsplit=1)[-1]
        payload = json.loads(request.content or b"{}")
        if method == "getWebhookInfo":
            return self._ok({"url": self.webhook})
        if method == "getMe":
            return self._ok({"id": 7, "is_bot": True, "username": "corecrm_test_bot"})
        if method == "getUpdates":
            return self._ok(self._updates(payload))
        if method == "sendMessage":
            return self._send(payload)
        return httpx.Response(404, json={"ok": False, "description": f"нет метода {method}"})

    def _updates(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        self.get_updates_calls += 1
        offset = payload.get("offset")
        if isinstance(offset, int):
            self.pending = [u for u in self.pending if int(u["update_id"]) >= offset]
        return list(self.pending)

    def _send(self, payload: dict[str, Any]) -> httpx.Response:
        if self.send_failures:
            failure = self.send_failures.pop(0)
            return httpx.Response(int(failure.get("status", 200)), json=failure["body"])
        self._next_message_id += 1
        self.sent.append(payload)
        return self._ok(
            {
                "message_id": self._next_message_id,
                "from": {"id": 7, "is_bot": True, "first_name": "CRM"},
                "chat": {"id": payload["chat_id"], "type": "private"},
                "date": int(datetime.now(UTC).timestamp()),
                "text": payload["text"],
            }
        )

    @staticmethod
    def _ok(result: Any) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": result})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def an_update(update_id: int, *, text: str = "Здравствуйте!", sender: int = 5551) -> dict[str, Any]:
    """Апдейт платформы. Форма — та же, что у записанных фикстур разбора."""
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": sender, "is_bot": False, "first_name": "Марина"},
            "chat": {"id": CHAT_ID, "type": "private"},
            "date": int(datetime.now(UTC).timestamp()),
            "text": text,
        },
    }


class Recorder:
    """Перехват ПИСАТЕЛЯ строк лога: узлу нужны поля, а не отрендеренный текст."""

    def __init__(self) -> None:
        self.lines: list[tuple[str, dict[str, object]]] = []

    def warning(self, event: str, **fields: object) -> None:
        self.lines.append((event, fields))

    def info(self, event: str, **fields: object) -> None:
        self.lines.append((event, fields))

    def error(self, event: str, **fields: object) -> None:
        self.lines.append((event, fields))

    def of(self, event: str) -> list[dict[str, object]]:
        return [fields for name, fields in self.lines if name == event]


# ---------------------------------------------------------------------------
# Обстановка
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Channel:
    """Тенант с включённым каналом и файлом секрета."""

    tenant_id: uuid.UUID
    token_file: pathlib.Path


def _wipe(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Уборка БЕЗУСЛОВНАЯ и в порядке, обратном внешним ключам (урок ``07-01``)."""
    conn.execute("alter table public.history_event disable trigger user")
    try:
        for statement in (
            f"delete from {QUEUE_TABLE} where tenant_id = %s",
            "delete from app.outbox where tenant_id = %s",
            "delete from public.content_span where tenant_id = %s",
            "delete from public.history_event where tenant_id = %s",
            "delete from app.messenger_message where tenant_id = %s",
            "delete from public.interaction where tenant_id = %s",
            "delete from public.identity where tenant_id = %s",
            "delete from public.contact where tenant_id = %s",
            "delete from public.client where tenant_id = %s",
            "delete from app.messenger_channel where tenant_id = %s",
            "delete from app.app_user where tenant_id = %s",
            "delete from app.tenant where id = %s",
        ):
            conn.execute(statement, (tenant_id,))
    finally:
        conn.execute("alter table public.history_event enable trigger user")


@pytest.fixture
def token_file(tmp_path: pathlib.Path) -> pathlib.Path:
    """Файл секрета с токеном. Значение в БД не живёт — только путь (``0026``)."""
    path = tmp_path / "telegram_token"
    path.write_text("777000:AA-test-token", encoding="utf-8")
    return path


@pytest.fixture
def channel(owner: psycopg.Connection[TupleRow], token_file: pathlib.Path) -> Iterator[Channel]:
    """Тенант с ВКЛЮЧЁННЫМ каналом. Включает владелец — путь администратора."""
    tenant_id = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"p-{tenant_id.hex[:12]}", "Тенант процессов"),
    )
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled, token_file)"
        " values (%s, 'telegram', true, %s)",
        (tenant_id, str(token_file)),
    )
    try:
        yield Channel(tenant_id, token_file)
    finally:
        _wipe(owner, tenant_id)


async def _rows_of(database: Any, channel: Channel) -> list[Any]:
    """Строки конфига ТОЛЬКО этого тенанта.

    Дверь читает кросс-тенантно (это её работа и предмет отдельного узла), а
    прогон полосы делит базу с чужими фикстурами — узел, ходящий по ЧУЖИМ
    каналам, мерил бы состояние соседей.
    """
    rows = await cli._tg_channels(database)
    return [row for row in rows if row.tenant_id == channel.tenant_id]


def _channel_row(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[Any, ...]:
    row = conn.execute(
        "select enabled, token_file, last_seen_at from app.messenger_channel"
        " where tenant_id = %s and channel = 'telegram'",
        (tenant_id,),
    ).fetchone()
    assert row is not None
    return row


def _messages(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    return list(
        conn.execute(
            "select external_key, direction, body_text from app.messenger_message"
            " where tenant_id = %s order by occurred_at, id",
            (tenant_id,),
        )
    )


# ---------------------------------------------------------------------------
# tgingest: курсор, край в сутки, отметка наблюдения
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_tgingest_moves_the_cursor_only_after_the_commit(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Краш между записью и продвижением курсора не теряет входящее.

    **Порядок несущий, и цена обратного порядка названа числом.** Продвинуть
    курсор ДО фиксации значит подтвердить платформе приём того, что в базу не
    легло: апдейт удаляется на сервере и не приезжает больше НИКОГДА. После
    фиксации — значит в худшем случае перечитать, а повтор гасит ограничение
    ``(tenant_id, channel, external_key)``.

    Проба срывом (ставится руками на этот узел): перенести присваивание
    ``state.offsets[key]`` ВЫШЕ ``async with``. Второй проход получит от
    платформы пустой список, и узел покраснеет на числе строк.
    """
    from corecrm.app.messenger import ingest as messenger_ingest

    platform = FakePlatform([an_update(41)])
    state = cli._TgIngestState()
    rows = await _rows_of(database, channel)
    assert len(rows) == 1

    async def _falls(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("проба: цепочка упала до фиксации")

    monkeypatch.setattr(messenger_ingest, "record_message", _falls)
    await cli._tgingest_pass(
        database,
        rows=rows,
        state=state,
        stop=threading.Event(),
        transport=platform.transport,
    )
    assert _messages(owner, channel.tenant_id) == [], (
        "цепочка упала, а строка провенанса осталась — значит транзакция была не одна"
    )

    monkeypatch.undo()
    await cli._tgingest_pass(
        database,
        rows=rows,
        state=state,
        stop=threading.Event(),
        transport=platform.transport,
    )

    recorded = _messages(owner, channel.tenant_id)
    assert len(recorded) == 1, (
        f"после падения цепочки входящее не доехало вторым проходом: {recorded}. "
        "Курсор продвинулся до фиксации — апдейт подтверждён платформе и потерян"
    )
    assert recorded[0][0] == f"{CHAT_ID}:41"


@pytest.mark.slow
async def test_tgingest_replays_the_update_after_a_restart_without_a_duplicate(
    database: Any, owner: psycopg.Connection[TupleRow], channel: Channel
) -> None:
    """Перезапуск процесса перечитывает НЕподтверждённое и не создаёт дубля.

    Курсор процесса живёт в памяти и подтверждается платформе следующим
    запросом — значит смерть процесса откатывает его к последнему
    подтверждению. Дубля при этом не возникает: его гасит ограничение, а не
    проверка (CHAN-02).
    """
    platform = FakePlatform([an_update(42)])
    rows = await _rows_of(database, channel)

    await cli._tgingest_pass(
        database,
        rows=rows,
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )
    # Новое состояние — это и есть перезапуск процесса: курсора в памяти нет.
    await cli._tgingest_pass(
        database,
        rows=rows,
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )

    recorded = _messages(owner, channel.tenant_id)
    assert len(recorded) == 1, f"перевыдача записала вторую строку: {recorded}"
    assert platform.get_updates_calls == 2


@pytest.mark.slow
async def test_tgingest_writes_the_observation_mark_on_every_answer_of_the_platform(
    database: Any, owner: psycopg.Connection[TupleRow], channel: Channel
) -> None:
    """``last_seen_at`` пишется и тогда, когда входящих не было.

    Без писателя ветка Экрана 26 «Подключён · последнее сообщение …»
    непроизводима вовсе, а её узел был бы зелен на обстановке, которой не
    бывает. Отметка есть НАБЛЮДЕНИЕ: наблюдать его может только тот, кто ходил
    в платформу, — поэтому пишет её процесс, и колоночный грант ``0026``
    выдан ровно ему.
    """
    assert _channel_row(owner, channel.tenant_id)[2] is None

    platform = FakePlatform([])
    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )

    seen = _channel_row(owner, channel.tenant_id)[2]
    assert seen is not None, (
        "платформа ответила, а отметки нет: «Подключён · последнее сообщение» нечем нарисовать"
    )
    assert datetime.now(UTC) - seen < timedelta(minutes=5)


@pytest.mark.slow
async def test_tgingest_declares_the_day_limit_in_the_docstring_and_in_the_banner(
    database: Any, channel: Channel, capsys: pytest.CaptureFixture[str]
) -> None:
    """Край в сутки ОБЪЯВЛЕН, а не обнаружен, и одним текстом.

    Простой процесса дольше суток теряет входящие безвозвратно — это
    ограничение ПРОДУКТА, а не сюрприз у заказчика. Оно живёт одним текстом
    (:data:`corecrm.cli.TG_RETENTION_NOTICE`) в трёх домах: докстрока команды,
    баннер старта и учёт фазы (``07-VERIFICATION.md``, план ``07-17``).
    Здесь утверждаются первые два: третий дом ещё не существует, и узел о нём
    не врёт.
    """
    notice = cli.TG_RETENTION_NOTICE
    assert "24" in notice and "суток" in notice

    doc = " ".join((cli._cmd_tgingest.__doc__ or "").split())
    assert " ".join(notice.split()) in doc, (
        "докстрока команды не несёт объявленного края — значит человек, читающий "
        "`corecrm tgingest --help`, о нём не узнает"
    )

    platform = FakePlatform([])
    await cli._tgingest_banner(
        await _rows_of(database, channel), state=cli._TgIngestState(), transport=platform.transport
    )
    printed = capsys.readouterr().out
    assert notice in printed, f"баннер не назвал край в сутки: {printed}"


@pytest.mark.slow
async def test_tgingest_says_the_word_when_the_downtime_was_longer_than_the_day(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Простой дольше суток называется СЛОВОМ, а не выводится читателем.

    Отметка наблюдения даёт единственный способ узнать, что окно потеряно:
    процесс, поднятый после двухдневного простоя, обязан сказать об этом в
    баннере — иначе «канал работает» и «канала не было двое суток» выглядят
    одинаково.
    """
    owner.execute(
        "update app.messenger_channel set last_seen_at = now() - interval '50 hours'"
        " where tenant_id = %s",
        (channel.tenant_id,),
    )
    platform = FakePlatform([])
    await cli._tgingest_banner(
        await _rows_of(database, channel), state=cli._TgIngestState(), transport=platform.transport
    )

    printed = capsys.readouterr().out
    assert "дольше суток" in printed, f"о простое длиннее суток не сказано: {printed}"


def test_tgingest_takes_the_day_from_the_single_home_of_the_number() -> None:
    """Суток в процессе НЕ объявлено вторым домом — они берутся у окна сессии.

    Число совпадает не случайно: окно сессии найдено у ДВУХ платформ, и одна из
    двух цитат — ровно эта («updates … will not be kept longer than 24 hours»).
    Второе объявление разошлось бы с первым молча, поэтому его нет, и это
    утверждает ПРИБОР плана ``07-05``, а не глаз: детектор временных литералов
    зовётся здесь, а не переписывается.
    """
    found = window_declarations(pathlib.Path(cli.__file__).read_text("utf-8"), "cli.py")

    assert found == (), f"в процессе объявлено второе окно длиной в сутки: {found}"
    assert "SESSION_WINDOW" in pathlib.Path(cli.__file__).read_text("utf-8"), (
        "процесс не спрашивает единственный дом числа — значит сравнивает с чем-то своим"
    )


@pytest.mark.slow
async def test_tgingest_does_not_poll_a_stubbed_channel_and_repeats_the_line_by_the_declared_rate(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая точка эмиссии заглушки: в платформу не ходим, строку пишем.

    Частота ограничена ЧИСЛОМ (:data:`corecrm.cli._TG_STUB_REPEAT_SECONDS`):
    строка на каждый оборот цикла утопила бы второй дом в себе — то есть
    уничтожила бы ровно ту полноту, ради которой он ведётся.
    """
    owner.execute(
        "update app.messenger_channel set forbidden_by_law = true where tenant_id = %s",
        (channel.tenant_id,),
    )
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)

    platform = FakePlatform([an_update(43)])
    state = cli._TgIngestState()
    rows = await _rows_of(database, channel)
    for _ in range(2):
        await cli._tgingest_pass(
            database,
            rows=rows,
            state=state,
            stop=threading.Event(),
            transport=platform.transport,
        )

    assert platform.get_updates_calls == 0, (
        "заглушённый канал опрошен — заглушка, которая всё равно ходит в платформу, не заглушка"
    )
    stub_lines = recorder.of("channel.stub")
    assert len(stub_lines) == 1, (
        f"строк заглушки {len(stub_lines)} на два прохода: частота не ограничена"
    )
    assert stub_lines[0]["channel"] == "telegram"
    assert "forbidden_by_law" in stub_lines[0]["reasons"]  # type: ignore[operator]


@pytest.mark.slow
async def test_tgingest_treats_an_empty_secret_as_not_configured_and_says_so(
    database: Any, channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Пустой файл секрета — существующая форма отказа, а не падение процесса.

    Обёртка создаёт файл секрета ЗАГОТОВКОЙ (токен выдаёт платформа, продукт
    его не придумывает), и до того, как администратор положит в него токен,
    канал обязан остаться ``not_configured`` — то есть заглушённым с
    исполнимым советом, а не сломанным процессом.
    """
    channel.token_file.write_text("", encoding="utf-8")
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)

    platform = FakePlatform([an_update(44)])
    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )

    assert platform.get_updates_calls == 0
    stub_lines = recorder.of("channel.stub")
    assert stub_lines and stub_lines[0]["reason"] == "not_configured", stub_lines


def _confirm(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, *, ago: timedelta) -> None:
    """Наблюдение, снятое КОГДА-ТО: ровно то, что пишет ``cli._tg_touch_channel``."""
    conn.execute(
        "update app.messenger_channel set last_seen_at = %s"
        " where tenant_id = %s and channel = 'telegram'",
        (datetime.now(UTC) - ago, tenant_id),
    )


@pytest.mark.slow
async def test_the_process_takes_the_observation_back_when_the_secret_is_gone(
    database: Any, owner: psycopg.Connection[TupleRow], channel: Channel
) -> None:
    """У наблюдения появился ВТОРОЙ писатель: тот же процесс СНИМАЕТ отметку (`WR-01`).

    До этого узла писатель ``last_seen_at`` был один и он только ВЫСТАВЛЯЛ
    отметку. Значит предикат «канал работает» (`stub.channel_is_working`)
    отвечал на вопрос «платформа отвечала КОГДА-НИБУДЬ», а докстрока и `D48`
    читали его как «канал работает».

    **Отказ воспроизводим и достижим на живом контуре:** включить канал с
    рабочим токеном → дать ``tgingest`` один успешный проход → очистить файл
    секрета (ротация, пересоздание контура, `D21`). Дальше ``tgingest`` на
    каждом проходе пишет ``not_configured``, ``corecrm channel list`` печатает
    ``заглушка not_configured``, а Экран 26 говорит **«Подключён»** и даёт поле
    для набора текста, который никуда не уйдёт. Это дословно тот разъезд,
    который `D48` объявил закрытым, — только достижимый после ротации, а не на
    свежем контуре, и в списке названных цен `D48` этот случай НЕ назван.

    **Срока годности у отметки не заводится, и это решение.** Окно
    (``last_seen_at > now() - STALE_AFTER``) потребовало бы числа, которого
    никто не выбирал; второй писатель не вводит ни числа, ни нового рубежа:
    колоночный грант ``update (last_seen_at)`` ревизия ``0026`` процессу уже
    выдала, и граница «наблюдение пишет процесс» остаётся ровно той же.
    """
    _confirm(owner, channel.tenant_id, ago=timedelta(days=30))
    channel.token_file.write_text("", encoding="utf-8")

    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=FakePlatform([]).transport,
    )

    assert _channel_row(owner, channel.tenant_id)[2] is None, (
        "процесс написал `not_configured` и оставил наблюдение на месте: "
        "экран продолжит говорить «Подключён» про канал, которым нельзя ответить"
    )


@pytest.mark.slow
async def test_the_process_takes_the_observation_back_when_the_platform_refuses_the_token(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Токен отозван у @BotFather: платформа ОТВЕТИЛА и отвергла ⇒ отметка снимается.

    Вторая половина отказа `WR-01`, и она проходит мимо ветки заглушки: файл
    секрета на месте и не пуст, значит ``_tg_stub_reasons`` причин не находит и
    процесс идёт в платформу. Наблюдение снимает ответ платформы, а не догадка.
    """
    _confirm(owner, channel.tenant_id, ago=timedelta(hours=1))
    monkeypatch.setattr(cli, "log", Recorder())

    unauthorized = httpx.MockTransport(
        lambda _: httpx.Response(
            401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
        )
    )
    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=unauthorized,
    )

    assert _channel_row(owner, channel.tenant_id)[2] is None, (
        "платформа сказала «это не бот», а отметка наблюдения осталась: "
        "экран утверждает работоспособность по памяти о прошлом"
    )


@pytest.mark.slow
async def test_a_blink_of_the_network_does_not_take_the_observation_back(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ВТОРАЯ ПОЛОВИНА, без которой починка «снимать на любом отказе» была бы зелена.

    Различение не выдумано здесь — оно уже живёт в таксономии клиента:
    ``TelegramRejected`` значит «платформа ответила и отвергла»,
    ``TelegramUnreachable`` — «до платформы не дошли» (таймаут, DNS, TLS, 5xx).
    Во втором случае процесс НЕ НАБЛЮДАЛ ничего, и снимать чужое наблюдение он
    не вправе: иначе моргание сети переводило бы экран в `not_configured` —
    причину, которую администратор починить не может, потому что чинить нечего.

    Своя строка у этой обстановки есть и она пишется: ``channel.unavailable``.
    """
    _confirm(owner, channel.tenant_id, ago=timedelta(hours=1))
    before = _channel_row(owner, channel.tenant_id)[2]
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)

    down = httpx.MockTransport(lambda _: httpx.Response(503, text="bad gateway"))
    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=down,
    )

    assert _channel_row(owner, channel.tenant_id)[2] == before, (
        "сеть моргнула, а продукт списал наблюдение: экран объявит `not_configured` "
        "канал, у которого с настройкой всё в порядке"
    )
    assert recorder.of("tgingest.channel.unavailable"), recorder.lines


@pytest.mark.slow
async def test_tgingest_refuses_to_poll_while_a_webhook_is_installed(
    database: Any, channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Вебхук проверяется ПРИ СТАРТЕ: без этого «канал молчит» необъясним.

    Это же и рубеж: установленный вебхук — чужой путь входящих в контур
    (``T-07-02-02``). Адрес чужого вебхука в отказ не попадает — он уезжает в
    лог, и знать его читателям отказа незачем.
    """
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    platform = FakePlatform([an_update(45)], webhook="https://someone.example/hook")

    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )

    assert platform.get_updates_calls == 0, "опрос пошёл при установленном вебхуке"
    assert recorder.of("tgingest.channel.unavailable"), recorder.lines


@pytest.mark.slow
async def test_tgingest_does_not_wedge_the_channel_on_a_malformed_update(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Испорченный апдейт не останавливает канал и НЕ МОЛЧИТ.

    Не сдвинуть курсор значило бы упереться в него навсегда: платформа
    перевыдаёт его каждый проход, а всё, что за ним, теряется по истечении
    суток. Цена выбранного порядка названа: реплика пропущена, и о ней есть
    строка лога с номером апдейта.
    """
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    broken = an_update(46)
    del broken["message"]["message_id"]
    platform = FakePlatform([broken, an_update(47)])

    await cli._tgingest_pass(
        database,
        rows=await _rows_of(database, channel),
        state=cli._TgIngestState(),
        stop=threading.Event(),
        transport=platform.transport,
    )

    assert recorder.of("tgingest.update.malformed"), recorder.lines
    recorded = _messages(owner, channel.tenant_id)
    assert len(recorded) == 1, f"канал заклинило на испорченной реплике: {recorded}"
    assert recorded[0][0] == f"{CHAT_ID}:47"


@pytest.mark.slow
async def test_tgingest_reads_the_channels_of_all_tenants_through_the_declared_door(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Channel,
    token_file: pathlib.Path,
) -> None:
    """Конфиг читается кросс-тенантно и ТОЛЬКО дверью — форма ``app.mailbox_list``.

    Прямого ``select`` у процесса нет по построению: без tenant-GUC роль
    приложения видит ноль строк, и «процесс работает, каналов не находит» было
    бы тихим состоянием.
    """
    neighbour = uuid.uuid4()
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (neighbour, f"n-{neighbour.hex[:12]}", "Сосед"),
    )
    owner.execute(
        "insert into app.messenger_channel (tenant_id, channel, enabled, token_file)"
        " values (%s, 'telegram', true, %s)",
        (neighbour, str(token_file)),
    )
    try:
        seen = {row.tenant_id for row in await cli._tg_channels(database)}
        assert {channel.tenant_id, neighbour} <= seen

        async with database.unit_of_work(cli._ingest_actor(cli._INGEST_NO_TENANT)) as uow:
            cursor = await uow.execute("select count(*) from app.messenger_channel")
            row = await cursor.fetchone()
        assert row is not None and row[0] == 0, (
            "процесс увидел строки конфига мимо двери — значит его видимость шире объявленной"
        )
    finally:
        _wipe(owner, neighbour)


async def test_tgingest_says_the_absence_of_channels_and_never_exits_silently(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Каналов нет — не ошибка, но и не молчание (то же правило, что у заглушки).

    Тихий выход неотличим от работающего приёма: человек, поднявший контур,
    увидел бы «сервис запущен» и ноль сообщений — и искал бы причину в
    платформе.

    Пустой ответ двери подставляется, а не ожидается от базы: полоса делит базу
    с чужими фикстурами, и узел, зелёный лишь тогда, когда соседи прибрались,
    мерил бы порядок прогона.
    """

    async def _no_channels(_db: Any) -> list[Any]:
        return []

    monkeypatch.setattr(cli, "_tg_channels", _no_channels)
    code = await cli._tgingest_cycles(None, once=True, stop=threading.Event(), transport=None)

    printed = capsys.readouterr().out
    assert code == 0
    assert "каналов" in printed and "нет" in printed, printed


# ---------------------------------------------------------------------------
# tgsend: единственное место эффекта, правило одним домом, застрявшая строка
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    """Клиент с ОТКРЫТОЙ сессией канала: в неё и ляжет ответ человека."""

    tenant_id: uuid.UUID
    client_id: uuid.UUID
    interaction_id: uuid.UUID


@pytest.fixture
async def door(app_role_url: str) -> AsyncIterator[psycopg.AsyncConnection[TupleRow]]:
    """Соединение ОТПРАВИТЕЛЯ: роль приложения, autocommit, БЕЗ tenant-GUC.

    Ровно то, чем ходит процесс: вся видимость кросс-тенантного отправителя есть
    три definer-двери ревизии ``0027``. Уборка безусловна (урок ``07-01``).
    """
    conn = await psycopg.AsyncConnection.connect(app_role_url, autocommit=True)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
def session(owner: psycopg.Connection[TupleRow], channel: Channel) -> Session:
    """Открытая сессия с одной входящей репликой — обстановка ответа человека."""
    user_id, client_id, contact_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    interaction_id = uuid.uuid4()
    # Минутой раньше: человек отвечает, ПРОЧИТАВ. Момент реплики платформа
    # датирует секундами, и «ровно сейчас» у обеих сторон дало бы порядок,
    # решаемый округлением, а не временем.
    occurred = datetime.now(UTC) - timedelta(minutes=1)
    owner.execute(
        "insert into app.app_user (id, tenant_id, email, display_name) values (%s, %s, %s, %s)",
        (user_id, channel.tenant_id, f"u-{user_id.hex[:10]}@example.test", "Менеджер"),
    )
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
        " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
        (
            client_id,
            channel.tenant_id,
            "ООО «Ветропарк»",
            "Ветропарк",
            f"{uuid.uuid4().int % 10**10:010d}",
            user_id,
        ),
    )
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, channel.tenant_id, client_id, "Марина Соколова"),
    )
    owner.execute(
        "insert into public.interaction (id, tenant_id, client_id, contact_id, channel,"
        " direction, occurred_at, body, record_class)"
        " values (%s, %s, %s, %s, 'telegram', 'in', %s, %s, 'observed')",
        (interaction_id, channel.tenant_id, client_id, contact_id, occurred, "Здравствуйте!"),
    )
    owner.execute(
        "insert into app.messenger_message (id, tenant_id, channel, external_key, chat_key,"
        " direction, sender_key, sender_display, body_text, body_offset, raw, occurred_at,"
        " classification, interaction_id)"
        " values (%s, %s, 'telegram', %s, %s, 'in', %s, %s, %s, 0, %s::jsonb, %s, 'history', %s)",
        (
            uuid.uuid4(),
            channel.tenant_id,
            f"{CHAT_ID}:1",
            str(CHAT_ID),
            "5551",
            "Марина Соколова",
            "Здравствуйте!",
            '{"update_id": 1}',
            occurred,
            interaction_id,
        ),
    )
    return Session(channel.tenant_id, client_id, interaction_id)


def _enqueue(
    conn: psycopg.Connection[TupleRow],
    session: Session,
    body: str,
    *,
    chat_key: str = str(CHAT_ID),
    state: str = "queued",
    claimed_ago: timedelta | None = None,
) -> int:
    """Строка очереди, положенная ВЛАДЕЛЬЦЕМ (её кладёт команда `telegram.send`)."""
    row = conn.execute(
        f"insert into {QUEUE_TABLE} (tenant_id, channel, chat_key, body, state, interaction_id,"
        " claimed_at) values (%s, 'telegram', %s, %s, %s, %s, %s) returning id",
        (
            session.tenant_id,
            chat_key,
            body,
            state,
            session.interaction_id,
            None if claimed_ago is None else datetime.now(UTC) - claimed_ago,
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _queue_state(conn: psycopg.Connection[TupleRow], row_id: int) -> tuple[Any, ...]:
    row = conn.execute(
        f"select state, attempts, failure, sent_at, not_before from {QUEUE_TABLE} where id = %s",
        (row_id,),
    ).fetchone()
    assert row is not None
    return row


async def _channel_map(database: Any, channel: Channel) -> dict[tuple[uuid.UUID, str], Any]:
    """Конфиг ТОЛЬКО этого тенанта — по тому же доводу, что и у ``_rows_of``."""
    return {(row.tenant_id, row.channel): row for row in await _rows_of(database, channel)}


@pytest.mark.slow
async def test_tgsend_records_the_reply_into_the_same_session_and_only_then_marks_it_sent(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Channel,
    session: Session,
) -> None:
    """Отправитель — ЕДИНСТВЕННОЕ место эффекта, и он же пишет реплику.

    Цепочка CHAN-01 одна на оба направления: ушедшее сообщение дописывается в ТУ
    ЖЕ сессию тем же ``record_message``, что и входящие. Второй записи об одной
    отправке не существует — строки ленты у команды нет намеренно (``07-06``).

    Порядок «запись раньше метки, обе в одной транзакции» выбран таблицей
    исходов, а не вкусом: краш между отправкой и меткой даёт повторную попытку
    (at-least-once, названо честно планом ``07-08``), краш между меткой и
    записью дал бы ушедшее сообщение, которого нет в истории, — и это ХУЖЕ,
    потому что молчит.
    """
    platform = FakePlatform([])
    row_id = _enqueue(owner, session, "Счёт направим завтра.")

    handled = await cli._tgsend_pass(
        database,
        door,
        channels=await _channel_map(database, channel),
        state=cli._TgSendState(),
        transport=platform.transport,
    )

    assert handled == 1
    assert [sent["text"] for sent in platform.sent] == ["Счёт направим завтра."]
    assert _queue_state(owner, row_id)[0] == "sent"

    replies = _messages(owner, channel.tenant_id)
    assert [(direction, body) for _key, direction, body in replies] == [
        ("in", "Здравствуйте!"),
        ("out", "Счёт направим завтра."),
    ], replies

    body = owner.execute(
        "select body from public.interaction where id = %s", (session.interaction_id,)
    ).fetchone()
    assert body is not None and "Счёт направим завтра." in body[0], (
        "реплика ушла клиенту и не легла в сессию — история молчит о том, что человек ответил"
    )


@pytest.mark.slow
async def test_tgsend_keeps_the_order_within_one_chat_on_three_messages(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Channel,
    session: Session,
) -> None:
    """Сообщения одного чата уходят В ПОРЯДКЕ ПОСТАНОВКИ.

    Порядок держит дверь (``order by not_before, id`` плюс предикат
    сериализации), а не цикл: отправитель, восстанавливающий порядок у себя, был
    бы вторым домом правила и разошёлся бы с дверью при двух отправителях.
    """
    platform = FakePlatform([])
    bodies = ["Первое", "Второе", "Третье"]
    for body in bodies:
        _enqueue(owner, session, body)

    channels = await _channel_map(database, channel)
    state = cli._TgSendState()
    for _ in range(40):
        await cli._tgsend_pass(
            database, door, channels=channels, state=state, transport=platform.transport
        )
        if len(platform.sent) == len(bodies):
            break
        await asyncio.sleep(0.2)

    assert [sent["text"] for sent in platform.sent] == bodies, (
        f"порядок в чате не сохранён: {[sent['text'] for sent in platform.sent]}"
    )


@pytest.mark.slow
async def test_tgsend_sees_no_row_of_any_tenant_without_the_declared_doors(
    owner: psycopg.Connection[TupleRow], door: Any, channel: Channel, session: Session
) -> None:
    """Без дверей отправитель не видит НИ ОДНОЙ строки очереди.

    Прямого ``select`` у процесса нет по построению: без tenant-GUC RLS отдаёт
    ноль строк, и «отправитель работает, очередь не разбирается» было бы тихим
    состоянием (Pitfall 6).
    """
    _enqueue(owner, session, "Ответ, который никто не увидит мимо двери")

    cursor = await door.execute(f"select count(*) from {QUEUE_TABLE}")
    seen = await cursor.fetchone()
    assert seen is not None and seen[0] == 0

    claimed = await outbound.claim(door, limit=10)
    assert [row.id for row in claimed if row.tenant_id == channel.tenant_id], (
        "дверь не вернула строку, которую сама же и обязана вернуть — узел вакуумен"
    )


@pytest.mark.slow
async def test_tgsend_delegates_a_platform_refusal_to_the_single_home_of_the_rule(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Channel,
    session: Session,
) -> None:
    """Отказ платформы решает ``outbound.after_failure``, а не процесс.

    Процесс ВЫЗЫВАЕТ правило, а не повторяет его: пауза платформы (429) бьёт
    нашу лестницу, предел попыток и ключ провала — всё это принадлежит
    единственному дому (``07-08``).
    """
    platform = FakePlatform([])
    platform.send_failures.append(
        {"status": 400, "body": {"ok": False, "error_code": 400, "description": "chat not found"}}
    )
    row_id = _enqueue(owner, session, "Уйдёт со второй попытки")

    await cli._tgsend_pass(
        database,
        door,
        channels=await _channel_map(database, channel),
        state=cli._TgSendState(),
        transport=platform.transport,
    )

    state, attempts, failure, sent_at, not_before = _queue_state(owner, row_id)
    assert state == "queued", "первая неудача не должна быть терминальной при пределе 5"
    assert attempts == 1
    assert failure is None and sent_at is None
    assert not_before > datetime.now(UTC), "отсрочка не поставлена — лестница не применена"


@pytest.mark.slow
async def test_tgsend_fails_the_row_with_channel_unreachable_when_the_channel_is_stubbed(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Channel,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ТРЕТЬЯ точка эмиссии: строка забрана, а канал заглушён.

    Строка не отправляется, пишется событие заглушки, сообщение уходит в
    ``failed`` с ``channel_unreachable`` — то есть человек увидит, что оно не
    ушло, а эксплуатация получит все действующие причины.
    """
    owner.execute(
        "update app.messenger_channel set forbidden_by_law = true where tenant_id = %s",
        (channel.tenant_id,),
    )
    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    platform = FakePlatform([])
    row_id = _enqueue(owner, session, "Этому каналу писать нельзя")

    await cli._tgsend_pass(
        database,
        door,
        channels=await _channel_map(database, channel),
        state=cli._TgSendState(),
        transport=platform.transport,
    )

    assert platform.sent == [], "заглушённый канал всё-таки получил сообщение"
    state, _attempts, failure, _sent_at, _not_before = _queue_state(owner, row_id)
    assert (state, failure) == ("failed", outbound.FAILURE_CHANNEL_UNREACHABLE)
    assert recorder.of("channel.stub"), recorder.lines


@pytest.mark.slow
async def test_tgsend_marks_the_row_sent_even_when_the_mirror_broke(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Channel,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отказ ЗАПИСИ после фактической отправки не превращается в повторную отправку.

    Сообщение уже у клиента, и истина важнее зеркала — тот же довод, которым
    ``email.send`` не роняет команду на отказе APPEND в Sent. Строка обязана
    стать ``sent``, иначе чат остался бы заперт строкой в полёте, а следующая
    попытка отправила бы сообщение второй раз — и отменить его нечем.
    """
    from corecrm.app.messenger import ingest as messenger_ingest

    recorder = Recorder()
    monkeypatch.setattr(cli, "log", recorder)

    async def _falls(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("проба: зеркало сломалось после отправки")

    monkeypatch.setattr(messenger_ingest, "record_message", _falls)
    platform = FakePlatform([])
    row_id = _enqueue(owner, session, "Ушло, но не отразилось")

    await cli._tgsend_pass(
        database,
        door,
        channels=await _channel_map(database, channel),
        state=cli._TgSendState(),
        transport=platform.transport,
    )

    assert len(platform.sent) == 1
    assert _queue_state(owner, row_id)[0] == "sent"
    assert recorder.of("tgsend.record.failed"), recorder.lines


@pytest.mark.slow
async def test_tgsend_declares_the_reply_as_a_deed_of_a_human(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Channel,
    session: Session,
) -> None:
    """Актор реплики — ЧЕЛОВЕК, и это единственное такое место фазы.

    Строку очереди кладёт только команда ``telegram.send``, а у неё
    ``surfaces = {"api"}``: agent-поверхности нет ни у одного канала (локед-
    решение фазы, держат три существующих гейта). Значит отправитель реплики
    ровно одного вида, и происхождение события обязано это назвать — иначе
    предел глубины каскада (``AGENT-11``) считал бы человеческий ответ
    системным.
    """
    from corecrm.app.commands.telegram_send import SendTelegramMessage

    assert SendTelegramMessage.Meta.surfaces == frozenset({"api"}), (
        "у команды появилась agent-поверхность — посылка про человека больше не верна"
    )
    assert cli._TG_REPLY_ORIGIN.actor_kind == "human"
    assert cli._TG_REPLY_ORIGIN.depth == 0

    platform = FakePlatform([])
    _enqueue(owner, session, "Ответ человека")
    await cli._tgsend_pass(
        database,
        door,
        channels=await _channel_map(database, channel),
        state=cli._TgSendState(),
        transport=platform.transport,
    )
    assert len(platform.sent) == 1


@pytest.mark.slow
async def test_a_stuck_sending_row_is_returned_to_the_queue_and_the_chat_unlocks(
    owner: psycopg.Connection[TupleRow], door: Any, database: Any, session: Session
) -> None:
    """Строка, застрявшая в полёте, держит чат — и её возвращает сторож.

    Предикат двери намеренно не отдаёт чат, пока в нём есть попытка в полёте:
    иначе перезапуск отправителя выдал бы вторую реплику поверх первой. Цена —
    процесс, умерший МЕЖДУ забором и пометкой, запирает чат НАВСЕГДА. Это тот же
    класс, что заклинивший потребитель фазы 6, и лечится он не молитвой, а
    сторожем: строка старше :data:`outbound.STUCK_AFTER` возвращается в очередь
    той же дверью пометки.
    """
    stuck = _enqueue(
        owner,
        session,
        "Забрана и брошена",
        state="sending",
        claimed_ago=outbound.STUCK_AFTER * 2,
    )
    waiting = _enqueue(owner, session, "Стоит за ней")

    blocked = await outbound.claim(door, limit=10)
    assert [row.id for row in blocked if row.id == waiting] == [], (
        "дверь отдала чат, в котором есть попытка в полёте — второй реплики поверх "
        "первой не должно быть"
    )

    async with database.unit_of_work(cli._ingest_actor(session.tenant_id)) as uow:
        returned = await outbound.requeue_stuck(uow)
    assert stuck in returned, returned
    assert _queue_state(owner, stuck)[0] == "queued"

    # Чат разблокирован: дверь снова отдаёт этот чат. Цена возврата названа
    # ЗДЕСЬ, а не в прозе: дверь пометки датирует `not_before` МОМЕНТОМ
    # ВОЗВРАТА, поэтому вернувшаяся строка встаёт в КОНЕЦ очереди своего чата —
    # сохранить её место могла бы только третья ревизия, запрещённая правилом
    # нумерации. Повтор попытки при этом входит в объявленную гарантию очереди
    # (at-least-once на выходе, `07-08`), а вечного возврата не бывает: счётчик
    # попыток растит забор, и предел наступит.
    unlocked = await outbound.claim(door, limit=10)
    mine = [row.id for row in unlocked if row.tenant_id == session.tenant_id]
    assert mine == [waiting], (
        f"после возврата чат отдал {mine}: ожидалась строка, стоявшая за застрявшей"
    )
    after = await outbound.claim(door, limit=10)
    assert [row.id for row in after if row.tenant_id == session.tenant_id] == [], (
        "чат отдал вторую строку в том же заборе — сериализация по чату сломана"
    )


def test_the_sender_holds_no_constant_of_the_limit_or_of_the_ceiling() -> None:
    """Правило лимита живёт ОДНИМ домом, и в процессе его чисел нет.

    Прибор сужен намеренно, и цена сужения названа: он разбирает ТОЛЬКО функции
    и константы каналов (``_tg*``, ``TG_*``), а не весь ``cli.py``. Причина
    ИЗМЕРЕНА, а не предположена — в модуле уже стоят два законных литерала ``5``
    (``_ACTIVITY_REVERT_EVERY`` сида и индекс кортежа в напоминаниях), и широкий
    прибор был бы красен навсегда на принятом коде. Обе половины сужения
    проверяет канарейка ниже.
    """
    forbidden = _limit_numbers()
    found = _channel_numbers(pathlib.Path(cli.__file__).read_text("utf-8"))

    assert not (found & forbidden), (
        f"в процессах канала стоят числа правила отправки: {sorted(found & forbidden)}. "
        "Правило живёт в app/messenger/outbound.py; копия в цикле расходится с ним молча"
    )


def test_the_detector_of_the_limit_constants_catches_and_lets_the_legal_through() -> None:
    """Канарейка ОБЕИХ половин: прибор ловит подсаженное и молчит на законном."""
    assert _channel_numbers("def _tgsend_pass():\n    return 5\n") & _limit_numbers()
    assert _channel_numbers("_TG_PAUSE = 30.0\n") & _limit_numbers()

    # Законная половина: то же число ВНЕ процессов канала прибор не трогает —
    # это объявленная граница, а не слепота.
    assert not (_channel_numbers("def _seed_activity():\n    return 5\n") & _limit_numbers())
    # И пауза поллинга законна: она не про лимит, и в наборе правила её нет.
    assert not (_channel_numbers("_TG_IDLE_SECONDS = 15\n") & _limit_numbers())


def test_the_claim_door_has_one_caller_and_nothing_sends_around_it() -> None:
    """Гейт обхода двери забора (решение ``D13``): вызывающий ровно один.

    Взаимная исключённость заборов стоит у ВЫЗЫВАЮЩЕГО, а не в теле двери —
    перенос требовал бы третьей ревизии, запрещённой правилом нумерации, а
    инвариант уже соблюдён и ИЗМЕРЕН (0 нарушающих пар из 3). Остаточный риск
    ровно один: будущий вызывающий пойдёт в дверь МИМО ``outbound.claim``, и
    дверь этого не проверит — она про порядок и блокировки, а не про то, кто её
    открыл. Прецедент формы — сторож порядка веток ``06-06``.

    Признак ищется в РАЗОБРАННОМ коде, а не в тексте файла: докстрока,
    объясняющая дверь, — не вызов, и гейт, красный на собственном объяснении,
    сначала сужают, а потом выключают (правило фазы 6, случай был дважды).
    """
    modules = sorted(SRC_ROOT.rglob("*.py"))
    assert len(modules) > 100, f"гейт разобрал подозрительно мало модулей: {len(modules)}"
    offenders = {
        path.relative_to(SRC_ROOT).as_posix()
        for path in modules
        if _opens_the_claim_door(path.read_text("utf-8"))
    }

    assert offenders == {CLAIM_DOOR_HOME}, (
        f"дверь забора открывают мимо очереди: {sorted(offenders)}. "
        "Единственный законный вызывающий — app/messenger/outbound.py: только он "
        "берёт advisory-лок, без которого два отправителя забирают один чат"
    )


def test_the_door_detector_catches_a_call_and_lets_the_prose_through() -> None:
    """Канарейка ОБЕИХ половин гейта обхода.

    Односторонняя проба слепа (урок ``06-16``): прибор, который ловит всё,
    красен на объяснении двери, а прибор, который не ловит ничего, зелен всегда.
    """
    assert _opens_the_claim_door('SQL = "select * from app.outbound_claim(%s, %s)"\n')
    assert _opens_the_claim_door(
        'async def go(c):\n    await c.execute("select app.outbound_claim(1, %s)")\n'
    )
    assert not _opens_the_claim_door('"""Дверь app.outbound_claim открывается очередью."""\n')
    assert not _opens_the_claim_door("# app.outbound_claim зовётся только из очереди\n")


# ---------------------------------------------------------------------------
# Контур: два сервиса без портов, СОЗДАВАЕМЫЙ секрет, ни одного нового консюмера
# ---------------------------------------------------------------------------

#: Корень репозитория: отсюда читаются `compose.yaml` и обёртка.
REPO_ROOT = SRC_ROOT.parents[1]

#: Файл поставки и обёртка «одной команды».
COMPOSE = REPO_ROOT / "compose.yaml"
WRAPPER = REPO_ROOT / "bin" / "corecrm"

#: Дерево воркера — второй пакет продукта. Консюмеры живут в ОБОИХ, и гейт,
#: считающий только бэкенд, не увидел бы индексатора.
WORKER_ROOT = REPO_ROOT / "worker" / "src"

#: Сервисы канала, заводимые этим планом.
CHANNEL_SERVICES = ("tgingest", "tgsend")

#: Имя секрета с токеном бота. Одно на compose, обёртку и узел.
TOKEN_SECRET = "telegram_token"

#: Все подкоманды `corecrm`, которые поднимает контур. Список ЗАКРЫТЫЙ и
#: сверяется равенством в обе стороны: сервис без команды и команда без сервиса
#: одинаково подозрительны — первый не поднимется, вторая не запустится никогда.
CONTOUR_COMMANDS = frozenset(
    {
        "migrate",
        "serve",
        "ingest",
        "tgingest",
        "tgsend",
        "relay",
        "agent",
        "docparse",
        # Фаза 9 (план 09-09). Отдельная подкоманда, а не задача внутри
        # `docparse`, и довод арифметический: у расшифровки таймаут 2320 с
        # против 660 у разбора, свой домен отказа (формат записи и веса) и свой
        # КЛАСС очереди — `stt` стоит ПОСЛЕДНИМ по рангу. Совмести их — и первый
        # же длинный звонок оборвал бы разбор чужим таймаутом.
        "transcribe",
        # Фаза 9 (план 09-20). Приёмник событий АТС — ПЕРВЫЙ процесс контура,
        # чей источник не JetStream, а сокет чужой системы, и отсюда всё
        # остальное: у сокета нет курсора, перевыдачи нет, переподключение —
        # свой бюджет попыток внутри процесса. Совмещение с `transcribe` дало
        # бы одному из двух чужую политику переподключения. Список пришёл сюда
        # КРАСНЫМ вместе с сервисом — ровно так закрытый список и обязан расти.
        "ari",
        # Фаза 10 (план 10-15). Сметание просроченных предпросмотров импорта.
        # Отдельная подкоманда, и довод — ПРЯМОЙ ответ на пробел `D-09-28`
        # фазы 9: `expire_awaiting_recordings` там был написан, проверен и НЕ
        # ЗВАН НИКЕМ, потому что дома вызывающего у него не было. Здесь дом
        # выбран до кода — периодический проход с интервалом `_SWEEP_SECONDS`,
        # объявленный сервисом `sweep` в `compose.yaml`. Совмещать его не с
        # чем: у него нет ни очереди, ни сокета, только часы. Список пришёл
        # сюда КРАСНЫМ вместе с сервисом — ровно так закрытый список и растёт.
        "sweep",
        # Фаза 10 (план 10-16). Фоновый разбор файлов импорта. Отдельная
        # подкоманда, и довод ЧИСЛОВОЙ, а не вкусовой: у сметания интервал
        # 600 с, потому что его предмет мерится ЧАСАМИ (срок предпросмотра —
        # 24), а разбор мерится вниманием человека, который смотрит на
        # «Загружается», — десять минут там означают отказ продукта, а не
        # задержку. Совмещать с `docparse` нечем: у того durable-консюмер
        # JetStream и свой таймаут воркера, а у разбора очередь — колонка
        # состояния в той же строке. Список пришёл сюда КРАСНЫМ вместе с
        # сервисом — ровно так закрытый список и растёт.
        "importparse",
        # Фаза 12.1 (план 12.1-20, критерий 7). Проверка весов поставки — одноразовый сервис
        # `weights` под профилем `tools`: `up` его не поднимает, его зовут `bin/corecrm up` перед
        # подъёмом и `bin/corecrm weights check|verify`. Процессом он не является — печатает
        # недостающие файлы весов и множество пропуска и выходит. Совмещать не с чем: ему не
        # нужны ни база, ни сеть, а `migrate` несёт секрет владельца. Список пришёл сюда
        # КРАСНЫМ вместе с сервисом — ровно так закрытый список и растёт.
        "weights",
    }
)

#: Durable-консюмеры очереди. Список ЗАКРЫТЫЙ, и растёт он ПИСЬМЕННО.
#:
#: Довод — живой дефект ``D12``: потребитель не переживает пересев базы, очередь
#: копит неисполнимые сообщения, предела перевыдач нет, и лечение адресовано
#: фазе 11. Каждое новое имя добавляет фазе 11 работы, поэтому имя добавляется
#: не потому, что «появился новый процесс», а потому, что у него ДРУГОЙ ПРЕДМЕТ
#: чтения.
#:
#: **Фаза 7 имени НЕ добавила, и это было её решением:** канал публикует ТО ЖЕ
#: ``interaction.created``, и второй читатель того же subject'а не нужен.
#:
#: **Фаза 8 имя ДОБАВИЛА (план 08-04), и добавила через КРАСНЫЙ этот узел.**
#: ``docparse`` читает ДРУГОЕ событие — ``document.attach``, — которого не
#: читает никто: индексатор фильтрует ``interaction.created``, агент его же.
#: Слить разбор с одним из них значило бы либо заставить индексатор ждать
#: одиннадцатиминутного разбора, либо дать ходу агента фильтр, на который он не
#: рассчитан. **Цена названа и не сглажена:** фаза 11 получает ТРЕТЬЕГО
#: потребителя с тем же дефектом ``D12`` — и узнаёт об этом отсюда, а не из
#: инцидента.
#: **Фаза 9 имя ДОБАВИЛА (план 09-09), и добавила через КРАСНЫЙ этот узел —
#: в полном прогоне, а не при написании.** ``stttranscribe`` читает ЧЕТВЁРТОЕ
#: событие — ``call.attach_recording``, — которого не читает никто: индексатор
#: фильтрует ``interaction.created``, агент его же, разбор — ``document.attach``.
#: Слить расшифровку с разбором значило бы дать одному из двух чужой таймаут
#: (2320 с против 660), а первый же длинный звонок оборвал бы соседа. **Цена
#: названа и не сглажена:** фаза 11 получает ЧЕТВЁРТОГО потребителя с тем же
#: дефектом ``D12`` — и узнаёт об этом отсюда, а не из инцидента.
DURABLE_CONSUMERS = {
    "corecrm/adapters/agent_consumer.py": "agent",
    "corecrm/adapters/doc_consumer.py": "docparse",
    "corecrm/adapters/stt_consumer.py": "stttranscribe",
    "corecrm_worker/events.py": "indexer",
}


def _compose_secrets(text: str) -> set[str]:
    """Имена в СЕКЦИИ ``secrets:`` файла поставки.

    Разбор построчный и той же формы, что у гейта поставки
    (``tests/boundary/test_delivery_contract.py``): комментарии снимаются, ключ
    верхнего уровня открывает секцию, имя с двумя пробелами и без значения — её
    запись. Списки ``- db_app_password`` внутри сервисов под шаблон не попадают:
    у них дефис и другой отступ.
    """
    inside = False
    names: set[str] = set()
    for line in delivery.without_comments(text.splitlines()):
        if delivery.TOP_LEVEL_SECTION.match(line):
            inside = line.startswith("secrets:")
            continue
        entry = delivery.SERVICE_HEADER.match(line)
        if inside and entry is not None:
            names.add(entry.group(1))
    return names


def _wrapper_secrets(text: str) -> set[str]:
    """Имена, которые СОЗДАЁТ ``ensure_secrets()`` обёртки.

    Читается тело функции, а не весь файл: объявление ``ensure_secret`` внутри
    самой функции-помощника и упоминание имени в комментарии созданием не
    являются.
    """
    body = text.split("ensure_secrets() {", maxsplit=1)[1].split("\n}", maxsplit=1)[0]
    creators = {"ensure_secret", "ensure_placeholder_secret"}
    names: set[str] = set()
    for line in body.splitlines():
        words = line.split("#", maxsplit=1)[0].split()
        if len(words) >= 2 and words[0] in creators:
            names.add(words[1])
    return names


#: Bind-монтаж каталога секретов: ``./.secrets/<имя>:<путь в контейнере>[:режим]``.
SECRET_DIR_MOUNT = re.compile(r"\./\.secrets/([a-z0-9_]+):(/run/secrets/[a-z0-9_]+)(:ro)?\b")


def _compose_secret_dirs(text: str) -> dict[str, str]:
    """Каталоги ``.secrets/<имя>``, смонтированные сервисам: имя → режим (``ro`` или ``rw``)."""
    found: dict[str, str] = {}
    for line in delivery.without_comments(text.splitlines()):
        for match in SECRET_DIR_MOUNT.finditer(line):
            found[match.group(1)] = "ro" if match.group(3) else "rw"
    return found


def _wrapper_secret_dirs(text: str) -> set[str]:
    """Каталоги, которые СОЗДАЁТ ``ensure_secrets()`` обёртки (``ensure_secret_dir <имя>``)."""
    body = text.split("ensure_secrets() {", maxsplit=1)[1].split("\n}", maxsplit=1)[0]
    names: set[str] = set()
    for line in body.splitlines():
        words = line.split("#", maxsplit=1)[0].split()
        if len(words) >= 2 and words[0] == "ensure_secret_dir":
            names.add(words[1])
    return names


def _durable_names(root: pathlib.Path, package: str) -> dict[str, str]:
    """Объявленные имена durable-консюмеров: ``путь → имя``."""
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text("utf-8"))
        except (SyntaxError, UnicodeDecodeError):  # pragma: no cover
            continue
        for node in tree.body:
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            if not targets:
                continue
            names = [t.id for t in targets if isinstance(t, ast.Name) and "DURABLE" in t.id]
            value = node.value
            if names and isinstance(value, ast.Constant) and isinstance(value.value, str):
                found[path.relative_to(root).as_posix()] = value.value
    assert package in " ".join(found), f"гейт не нашёл ни одного консюмера в {root}"
    return found


def _compose_commands(text: str) -> dict[str, str]:
    """Сервис → подкоманда ``corecrm``, которую он поднимает."""
    commands: dict[str, str] = {}
    for service in delivery.declared_services(text):
        for line in delivery.service_block(text, service):
            found = re.search(r'command:\s*\["corecrm",\s*"([a-z-]+)"', line)
            if found is not None:
                commands[service] = found.group(1)
    return commands


def _cli_commands() -> set[str]:
    """Подкоманды, которые ЗНАЕТ разбор аргументов. Читается живой парсер."""
    parser = cli.build_parser()
    for action in parser._subparsers._group_actions:
        if action.choices:
            return set(action.choices)
    raise AssertionError("у `corecrm` не нашлось подкоманд — прибор сломан")


def _wrapper_functions() -> str:
    """Функции обёртки, вырезанные ЦЕЛИКОМ: узел исполняет настоящий код.

    Копия текста в узле была бы вторым домом обёртки и разошлась бы с ней молча.
    Отсутствие любой из функций — ValueError, то есть красный узел, а не тихо
    пустая строка.
    """
    text = WRAPPER.read_text("utf-8")
    wanted = (
        "die",
        "info",
        "generate_secret",
        "clear_docker_artifact",
        "ensure_secret",
        "ensure_placeholder_secret",
        "ensure_secret_dir",
        "ensure_secrets",
    )
    opener, closer = chr(10), chr(10) + "}" + chr(10)
    cut: list[str] = []
    for name in wanted:
        start = text.index(opener + name + "() {")
        end = text.index(closer, start)
        cut.append(text[start : end + len(closer)])
    return "".join(cut)


def test_the_compose_stands_both_channel_services_without_ports_and_without_the_token() -> None:
    """Два сервиса канала: ни одной секции ``ports`` и ни одного токена в окружении.

    ``ports`` нет потому, что процессам НЕЧЕГО слушать: приём идёт исходящими
    соединениями. Это прямое исполнение «данные не покидают контур», а не
    экономия строк.

    Токена нет в ``environment`` потому, что окружение контейнера читается
    ``docker inspect`` любым, кто дотянулся до хоста; секрет приезжает файлом, а
    строка конфига ссылается на него полем ``token_file``.
    """
    text = COMPOSE.read_text("utf-8")
    services = delivery.declared_services(text)

    for service in CHANNEL_SERVICES:
        assert service in services, f"сервиса {service} нет в поставке: {services}"
        block = delivery.without_comments(delivery.service_block(text, service))
        assert not any(line.strip().startswith("ports:") for line in block), (
            f"у {service} есть секция ports — процессу канала нечего слушать, и открытый "
            "порт был бы обратным направлением соединения"
        )
        assert any(TOKEN_SECRET in line for line in block), (
            f"{service} не подключает секрет {TOKEN_SECRET} — токен взять неоткуда"
        )
        environment = "\n".join(block).split("environment:", maxsplit=1)[-1].split("secrets:")[0]
        assert TOKEN_SECRET not in environment, (
            f"токен уехал в environment {service}: его увидит `docker inspect` любой на хосте"
        )


def test_the_compose_and_the_wrapper_declare_the_same_set_of_secrets() -> None:
    """Множества секретов compose и обёртки РАВНЫ — в обе стороны.

    Обе половины несущие, и цена у каждой своя: секрет, ОБЪЯВЛЕННЫЙ и не
    создаваемый, роняет ``docker compose up`` ЦЕЛИКОМ (отсутствующий файл — отказ
    на этапе разбора конфигурации, то есть регрессия ``OPS-01``, не проявляемая
    ни одним узлом фазы); создаваемый и не объявленный — мусор в ``.secrets/``,
    который никто не читает и который выглядит как рабочая настройка.
    """
    declared = _compose_secrets(COMPOSE.read_text("utf-8"))
    created = _wrapper_secrets(WRAPPER.read_text("utf-8"))

    assert declared, "гейт не нашёл секции secrets — сломан разбор, а не поставка"
    assert declared == created, (
        f"списки секретов разошлись: объявлено и не создаётся {sorted(declared - created)}, "
        f"создаётся и не объявлено {sorted(created - declared)}"
    )
    assert TOKEN_SECRET in declared


def test_the_compose_and_the_wrapper_agree_on_the_secret_directories_and_mount_them_read_only() -> (
    None
):
    """Каталоги секретов (пароли АТС контуров, план ``12.1-12``): compose ↔ обёртка, только чтение.

    Довод узла выше, перенесённый на каталог: каталог, смонтированный и не создаваемый,
    docker создаст сам — от root и пустым, и на Linux оператор не положит в него пароль без
    sudo; создаваемый и не смонтированный — мусор, выглядящий как настройка. Режим — ТОЛЬКО
    чтение: процесс приёма пароль читает, а писать в каталог секретов ему незачем.
    """
    mounted = _compose_secret_dirs(COMPOSE.read_text("utf-8"))
    created = _wrapper_secret_dirs(WRAPPER.read_text("utf-8"))

    assert "ari" in mounted, f"каталог паролей АТС не смонтирован ни одному сервису: {mounted}"
    assert set(mounted) == created, (
        f"каталоги секретов разошлись: смонтировано {sorted(mounted)}, создаётся {sorted(created)}"
    )
    writable = sorted(name for name, mode in mounted.items() if mode != "ro")
    assert not writable, f"каталог секретов смонтирован на запись: {writable}"
    assert "ari_password" not in _compose_secrets(COMPOSE.read_text("utf-8")), (
        "прежний секрет одного пароля ARI на процесс остался в поставке рядом с каталогом"
    )


def test_the_compose_secret_detectors_catch_both_halves() -> None:
    """Канарейка ОБОИХ приборов: односторонняя проба слепа (урок ``06-16``)."""
    assert _compose_secrets("secrets:\n  db_owner_password:\n    file: ./x\n") == {
        "db_owner_password"
    }
    # Список секретов ВНУТРИ сервиса — не объявление секрета.
    assert _compose_secrets("services:\n  api:\n    secrets:\n      - db_app_password\n") == set()
    assert _wrapper_secrets("ensure_secrets() {\n    ensure_secret db_app_password\n}\n") == {
        "db_app_password"
    }
    assert _wrapper_secrets(
        "ensure_secrets() {\n    ensure_placeholder_secret telegram_token\n}\n"
    ) == {"telegram_token"}
    assert _wrapper_secrets("ensure_secrets() {\n    # ensure_secret ghost\n}\n") == set()
    # Каталоги секретов (план 12.1-12): монтаж с режимом и без, создание и комментарий.
    assert _compose_secret_dirs('      - "./.secrets/ari:/run/secrets/ari:ro"\n') == {"ari": "ro"}
    assert _compose_secret_dirs("      - ./.secrets/ari:/run/secrets/ari\n") == {"ari": "rw"}
    assert _compose_secret_dirs("      # - ./.secrets/ari:/run/secrets/ari:ro\n") == {}
    assert _wrapper_secret_dirs("ensure_secrets() {\n    ensure_secret_dir ari x\n}\n") == {"ari"}
    assert _wrapper_secret_dirs("ensure_secrets() {\n    # ensure_secret_dir ari\n}\n") == set()


def test_the_wrapper_of_the_compose_creates_the_token_secret_as_a_blank_and_says_so(
    tmp_path: pathlib.Path,
) -> None:
    """Токен бота — не пароль, который продукт придумывает: его выдаёт платформа.

    Поэтому файл создаётся ЗАГОТОВКОЙ и обёртка говорит об этом словом, а не
    молча генерирует случайный hex, который никогда не заработает: администратор
    увидел бы «секрет создан» и «канал не работает» одновременно и не связал бы
    одно с другим. Форма отказа при пустом файле — существующая: канал остаётся
    ``not_configured``, и это честно (узел
    ``test_tgingest_treats_an_empty_secret_as_not_configured_and_says_so``).

    Проверяется ИСПОЛНЕНИЕМ обёртки, а не чтением: `sh` в дереве есть, и узел,
    читающий текст скрипта, зелен и на скрипте, который его не выполняет.
    """
    done = subprocess.run(
        [
            "sh",
            "-c",
            f'set -eu; SECRETS_DIR="{tmp_path.as_posix()}"; '
            + _wrapper_functions()
            + "\nensure_secrets\n",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="backslashreplace",
    )

    assert done.returncode == 0, done.stderr
    created = tmp_path / TOKEN_SECRET
    assert created.exists(), f"обёртка не создала файл секрета: {sorted(tmp_path.iterdir())}"
    assert created.read_text("utf-8") == "", (
        "в файл секрета положен случайный hex — токен выдаёт платформа, и такой "
        "секрет не заработает никогда"
    )
    assert "BotFather" in done.stdout, (
        f"обёртка создала заготовку молча: {done.stdout}. Человек не узнает, что от него "
        "требуется положить туда токен"
    )
    # Каталог паролей АТС контуров (план 12.1-12) — тем же исполнением: пустой и со словом.
    pbx_dir = tmp_path / "ari"
    assert pbx_dir.is_dir() and not any(pbx_dir.iterdir()), (
        f"обёртка не создала пустой каталог паролей АТС: {sorted(tmp_path.iterdir())}"
    )
    assert "ari.conf" in done.stdout, f"каталог паролей АТС создан молча: {done.stdout}"


def test_the_wrapper_of_the_compose_clears_the_directory_docker_leaves_in_place_of_a_secret(
    tmp_path: pathlib.Path,
) -> None:
    """Каталог на месте файла секрета убирается, а не принимается за секрет.

    **Довод плана ОПРОВЕРГНУТ ЗАМЕРОМ, и это записано, а не поправлено молча.**
    План утверждал, что отсутствующий файл секрета роняет ``docker compose up``
    целиком. Замер 2026-09-08 (Docker 29.7.2, Compose v5.5.0) показал другое:
    контур поднимается, а docker СОЗДАЁТ по этому пути каталог и монтирует его
    в ``/run/secrets``. Отказ становится тихим — процесс читает каталог вместо
    токена, канал остаётся не настроенным, и причина не видна ни в одном логе.
    Хуже того, прежняя проверка ``[ -e ]`` приняла бы этот каталог за
    существующий секрет и НИКОГДА не создала бы заготовку.
    """
    ghost = tmp_path / TOKEN_SECRET
    ghost.mkdir()

    done = subprocess.run(
        [
            "sh",
            "-c",
            f'set -eu; SECRETS_DIR="{tmp_path.as_posix()}"; '
            + _wrapper_functions()
            + chr(10)
            + "ensure_secrets"
            + chr(10),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="backslashreplace",
    )

    assert done.returncode == 0, done.stderr
    assert ghost.is_file(), (
        f"каталог docker'а принят за секрет: {done.stdout}. Заготовка не создана, и канал "
        "останется не настроенным без единой строки о причине"
    )
    assert ghost.read_text("utf-8") == ""


def test_the_set_of_durable_consumers_grows_only_in_writing() -> None:
    """Множество durable-консюмеров равно ОБЪЯВЛЕННОМУ — в обе стороны.

    Довод — живой дефект ``D12``: потребитель не переживает пересев базы, очередь
    копит неисполнимые сообщения, предела перевыдач нет, процесс молча мёртв, а
    интерфейс показывает его живым. Лечение адресовано фазе 11, и КАЖДОЕ имя
    добавляет ей работы.

    **Фаза 7 имени не добавила** (канал публикует то же ``interaction.created``)
    — и узел тогда назывался «число не выросло вместе с каналом». **Фаза 8
    добавила третье имя** (``docparse``, план 08-04) и пришла сюда КРАСНОЙ, а не
    дописала список заранее: ровно так закрытый список и обязан расти. Причина
    своя и названа у объявления — ``docparse`` читает ДРУГОЕ событие
    (``document.attach``), которого не читает никто.

    Узел переименован вместе с предметом: «не выросло» было утверждением про
    фазу 7 и на фазе 8 стало бы ложным обещанием. Утверждение теперь про
    ПИСЬМЕННОСТЬ роста, и оно переживёт четвёртое имя.

    **Обещание исполнилось: фаза 9 добавила ЧЕТВЁРТОЕ имя** (``stttranscribe``,
    план 09-09), узел покраснел в полном прогоне, имя дописано с причиной, а
    формулировка не тронута ни словом. Причина своя и та же по форме:
    расшифровка читает ``call.attach_recording``, которого не читает никто.
    """
    found = (
        _durable_names(SRC_ROOT, "agent_consumer")
        | _durable_names(SRC_ROOT, "doc_consumer")
        | _durable_names(SRC_ROOT, "stt_consumer")
        | _durable_names(WORKER_ROOT, "events")
    )

    assert found == DURABLE_CONSUMERS, (
        f"множество durable-консюмеров разошлось с объявленным: {found} != "
        f"{DURABLE_CONSUMERS}. Новое имя добавляется ПИСЬМЕННО, с причиной, и "
        f"вместе с ним фаза 11 получает ещё одного потребителя с дефектом D12"
    )


def test_every_compose_command_exists_in_the_cli_and_both_new_ones_are_offered() -> None:
    """Списки команд CLI и сервисов поставки согласованы — равенством.

    Сервис, поднимающий несуществующую подкоманду, падает в рестарт-петлю с
    кодом 2; подкоманда, которую не поднимает ни один сервис, не работает у
    заказчика вовсе — и оба состояния выглядят как «контур поднят».
    """
    text = COMPOSE.read_text("utf-8")
    commands = _compose_commands(text)
    known = _cli_commands()

    assert set(commands.values()) == set(CONTOUR_COMMANDS), (
        f"команды поставки разошлись с объявленными: {sorted(set(commands.values()))} != "
        f"{sorted(CONTOUR_COMMANDS)}"
    )
    unknown = {service: name for service, name in commands.items() if name not in known}
    assert not unknown, f"сервис поднимает неизвестную подкоманду: {unknown}"
    for service in CHANNEL_SERVICES:
        assert commands.get(service) == service, (
            f"сервис {service} поднимает не свою команду: {commands.get(service)}"
        )
    assert {"tgingest", "tgsend"} <= known, f"подкоманд канала нет в справке: {sorted(known)}"
