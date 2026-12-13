"""ПРОДУКТОВЫЙ гейт второго дома заглушки: три названные точки ЗОВУТ писателя.

ЧЕМ ЭТОТ ГЕЙТ ОТЛИЧАЕТСЯ ОТ МОДУЛЬНОГО, И ПОЧЕМУ ИХ ДВА
-------------------------------------------------------

``tests/boundary/test_channel_stub_homes.py`` (план ``07-03``) доказывает
МОДУЛЬ: что каждая из пяти причин достижима в обоих домах ПРИ ВЫЗОВЕ
:func:`~corecrm.app.messenger.stub.stub_reason` и
:func:`~corecrm.app.messenger.stub.emit_channel_stub`. Он честно объявляет, чего
НЕ доказывает: зовёт ли продукт писателя вообще. На день его написания живых
точек эмиссии было НОЛЬ, и адрес продуктового узла был назван письменно — этот
файл.

Различие не академическое, и оно проверяемо: снятие вызова в любой из трёх
точек оставляет модульный гейт ЗЕЛЁНЫМ и красит этот. Это случай №4 каталога
холостых проб («проба адресована не тому дому»), закрытый не рассуждением, а
вторым прибором.

**Строка утверждается ПЕРЕХВАТОМ ПИСАТЕЛЯ, а не чтением исходников.** Узел
подменяет объект-логгер того модуля, который обязан писать, и смотрит ПОЛЯ
строки. Разбор исходников стоит рядом второй половиной и отвечает на другой
вопрос — «а писателем ли она написана»: перехват один зелен и на
``log.warning("channel.stub", …)``, поставленном мимо
:func:`~corecrm.app.messenger.stub.emit_channel_stub`, а такой писатель
разойдётся полями с настоящим при первой же новой причине.

ГРАНИЦА ДОКАЗАТЕЛЬСТВА ЭТОГО ГЕЙТА
----------------------------------

Он доказывает, что ТРИ НАЗВАННЫЕ точки зовут писателя, и не доказывает, что
других мест, где заглушку следовало бы объявить, не существует. Список точек —
:data:`~corecrm.app.messenger.stub.STUB_EMISSION_SITES`, и он объявлен
константой ровно затем, чтобы четвёртая точка добавлялась письменно. Эндпоинты
состояния точкой эмиссии НЕ являются намеренно: чтение состояния — не обращение
к каналу, и строка на каждый рендер вкладки настроек утопила бы лог тем самым
событием, ради которого он ведётся.
"""

from __future__ import annotations

import ast
import pathlib
import re
import uuid
from typing import Any

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.app.messenger import stub
from tests.integration import test_messenger_processes as processes
from tests.integration import test_telegram_send as command_polygon

pytestmark = [pytest.mark.db]

# Обстановки заимствуются у полос, которые их уже строят: третий онбординг
# тенанта разошёлся бы с первыми двумя молча (урок `D9`).
app_role_url = command_polygon.app_role_url
contour = command_polygon.contour
domain = command_polygon.domain
database = command_polygon.database
owner = command_polygon.owner
token_file = processes.token_file
channel = processes.channel
session = processes.session
door = processes.door

#: Корень исходников продукта — тот же, что у гейта обхода двери.
SRC_ROOT = processes.SRC_ROOT

#: Имя писателя строки. Одно на весь гейт.
WRITER = "emit_channel_stub"

#: Ключ строки, которую пишет ТОЛЬКО писатель.
STUB_EVENT = "channel.stub"


def _site_address(site: str) -> tuple[pathlib.Path, str | None]:
    """Адрес точки эмиссии из её объявления: путь и, если назван, вход процесса.

    Константа объявляет точки прозой с адресом в начале
    (``cli.py::tgsend — забор очереди …``), и адрес читается разбором строки, а
    не переписывается сюда вторым списком: второй список разошёлся бы с первым
    молча — ровно тот дефект, против которого константа и заведена.
    """
    head = site.split(" ", maxsplit=1)[0]
    path, _, entry = head.partition("::")
    return SRC_ROOT / "corecrm" / path, entry or None


def _functions_calling(source: str, name: str) -> set[str]:
    """Функции, ВНУТРИ которых зовётся ``name`` — по AST, а не по подстроке."""
    tree = ast.parse(source)
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call) and (
                (isinstance(inner.func, ast.Name) and inner.func.id == name)
                or (isinstance(inner.func, ast.Attribute) and inner.func.attr == name)
            ):
                found.add(node.name)
    return found


def _writes_the_line_itself(source: str) -> bool:
    """Пишет ли модуль строку ``channel.stub`` МИМО писателя.

    Признак — вызов чего угодно с первым позиционным аргументом-константой
    ``channel.stub``, кроме самого писателя. Докстрока, называющая ключ, вызовом
    не является: гейт, красный на объяснении, живёт недолго.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        first = node.args[0]
        if not isinstance(first, ast.Constant) or first.value != STUB_EVENT:
            continue
        target = node.func
        if isinstance(target, ast.Name) and target.id == WRITER:
            continue
        if isinstance(target, ast.Attribute) and target.attr == WRITER:
            continue
        return True
    return False


# ---------------------------------------------------------------------------
# Три обстановки: по одной на каждую точку эмиссии
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_the_command_site_writes_the_line_when_a_human_answers_a_stubbed_channel(
    database: Any,
    domain: Any,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``STUB_EMISSION_SITES[0]`` — отказ команды ``telegram.send``.

    Канал обстановки — WhatsApp: у него причина ВРОЖДЁННАЯ (входящие Cloud API
    требуют публичного вебхука), то есть заглушка не снимается ни включением, ни
    настройкой, и обстановка не синтетическая — это состояние продукта.
    """
    from corecrm.app.bus import CommandBus, CommandRejected
    from corecrm.app.commands import telegram_send

    recorder = processes.Recorder()
    monkeypatch.setattr(telegram_send, "log", recorder)

    client_id = command_polygon.seed_client(owner, domain)
    interaction_id = command_polygon._session(
        owner, domain.tenant_id, client_id, channel="whatsapp"
    )
    actor = command_polygon.human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, command_polygon.MESSENGER_SEND
    )

    with pytest.raises(CommandRejected, match=re.escape(telegram_send.CHANNEL_IS_STUBBED)):
        await CommandBus(database).execute(
            command_polygon._reply(client_id, interaction_id),
            actor,
            idempotency_key=f"stub-{uuid.uuid4()}",
        )

    lines = recorder.of(STUB_EVENT)
    assert lines, f"точка 0 замолчала: {recorder.lines}"
    assert lines[0]["channel"] == "whatsapp"
    assert lines[0]["reasons"], (
        "строка есть, а причин в ней нет — лог неполон там, где полнота вся его работа"
    )


@pytest.mark.slow
async def test_the_ingest_site_writes_the_line_when_the_cycle_meets_a_stubbed_channel(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    channel: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``STUB_EMISSION_SITES[1]`` — цикл приёма встретил заглушённый канал.

    Обстановка: запрет по праву (41-ФЗ адресует класс организаций, и это конфиг
    ТЕНАНТА). Дверь конфига возвращает ``forbidden_by_law`` ЗНАЧЕНИЕМ, а не
    фильтрует строку, — ровно затем, чтобы этот путь существовал.
    """
    owner.execute(
        "update app.messenger_channel set forbidden_by_law = true where tenant_id = %s",
        (channel.tenant_id,),
    )
    recorder = processes.Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    platform = processes.FakePlatform([])

    rows = [row for row in await cli._tg_channels(database) if row.tenant_id == channel.tenant_id]
    await cli._tgingest_pass(
        database,
        rows=rows,
        state=cli._TgIngestState(),
        stop=processes.threading.Event(),
        transport=platform.transport,
    )

    lines = recorder.of(STUB_EVENT)
    assert lines, f"точка 1 замолчала: {recorder.lines}"
    assert lines[0]["channel"] == "telegram"
    assert "forbidden_by_law" in lines[0]["reasons"]  # type: ignore[operator]


@pytest.mark.slow
async def test_the_sender_site_writes_the_line_when_a_claimed_row_meets_a_stubbed_channel(
    database: Any,
    owner: psycopg.Connection[TupleRow],
    door: Any,
    channel: Any,
    session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``STUB_EMISSION_SITES[2]`` — строка забрана, а канал заглушён.

    Обстановка достижима без запрета по праву: секрет канала пуст. Это состояние
    свежего контура — обёртка создаёт файл секрета заготовкой, потому что токен
    выдаёт платформа, а не придумывает продукт.
    """
    channel.token_file.write_text("", encoding="utf-8")
    recorder = processes.Recorder()
    monkeypatch.setattr(cli, "log", recorder)
    platform = processes.FakePlatform([])
    processes._enqueue(owner, session, "Уйти не сможет")

    await cli._tgsend_pass(
        database,
        door,
        channels={},
        state=cli._TgSendState(),
        transport=platform.transport,
    )

    lines = recorder.of(STUB_EVENT)
    assert lines, f"точка 2 замолчала: {recorder.lines}"
    assert lines[0]["reason"] == "not_configured", lines
    assert platform.sent == [], "заглушённый канал всё-таки получил сообщение"


# ---------------------------------------------------------------------------
# Вторая половина: писатель ОДИН, и зовут его все три точки
# ---------------------------------------------------------------------------


def test_each_named_site_calls_the_single_writer_and_none_writes_the_line_itself() -> None:
    """Каждая точка зовёт писателя, и ни одна не пишет строку сама.

    Второй писатель означал бы, что поля разойдутся при первой же новой причине:
    один напишет ``reasons``, другой забудет — и лог станет неполным ровно там,
    где полнота есть вся его работа.
    """
    assert len(stub.STUB_EMISSION_SITES) == 3, stub.STUB_EMISSION_SITES

    for site in stub.STUB_EMISSION_SITES:
        path, entry = _site_address(site)
        assert path.exists(), f"точка эмиссии называет несуществующий файл: {site}"
        source = path.read_text("utf-8")

        callers = _functions_calling(source, WRITER)
        assert callers, f"в {path.name} нет ни одного вызова {WRITER} — точка «{site}» мертва"
        if entry is not None:
            related = {name for name in callers if name.lstrip("_").startswith(entry)}
            assert related, (
                f"вызов {WRITER} есть, но не в процессе «{entry}»: {sorted(callers)}. "
                f"Точка объявлена константой, а стоит в другом месте"
            )
        assert not _writes_the_line_itself(source), (
            f"{path.name} пишет строку {STUB_EVENT} мимо писателя — второй писатель "
            "разойдётся полями с первым при первой же новой причине"
        )


def test_the_writer_detector_catches_a_second_writer_and_lets_the_writer_through() -> None:
    """Канарейка ОБЕИХ половин прибора: односторонняя проба слепа (урок ``06-16``)."""
    assert _writes_the_line_itself('log.warning("channel.stub", channel="telegram")\n')
    assert not _writes_the_line_itself("emit_channel_stub(known, reasons, log=log)\n")
    assert not _writes_the_line_itself('"""Пишет строку channel.stub."""\n')
    assert _functions_calling("def go():\n    emit_channel_stub(a, b, log=c)\n", WRITER) == {"go"}
    assert _functions_calling("def go():\n    pass\n", WRITER) == set()


def test_this_gate_proves_the_product_where_the_module_gate_proves_the_module() -> None:
    """Граница доказательства стоит ПОД УЗЛОМ, а не остаётся прозой.

    Проза выпадает молча вместе с первым рефакторингом докстроки; узел — нет
    (урок ``07-03``, повторённый здесь дословно, и в этот раз с ДРУГОЙ стороны
    границы: там объявляли, чего гейт не доказывает, здесь — что доказывает
    именно он).
    """
    doc = " ".join((__doc__ or "").split())

    assert "ПРОДУКТОВЫЙ" in doc
    assert "test_channel_stub_homes" in doc, "гейт не называет того, кого дополняет"
    assert "ПЕРЕХВАТОМ ПИСАТЕЛЯ, а не чтением исходников" in doc
    assert "Эндпоинты состояния точкой эмиссии НЕ являются" in doc
    module_gate = SRC_ROOT.parent / "tests" / "boundary" / "test_channel_stub_homes.py"
    assert module_gate.exists(), "модульный гейт, который этот дополняет, пропал"
    assert "tests/integration/test_channel_stub.py" in module_gate.read_text("utf-8"), (
        "модульный гейт больше не адресует продуктовый — связь между ними стала преданием"
    )
