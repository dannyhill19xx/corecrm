"""CHAN-06, критерий 1 фазы: лимит платформы держит ОЧЕРЕДЬ ТЕНАНТА, а не цикл отправки.

Предмет этой полосы — ВЫЗЫВАЮЩИЙ двери забора
(:mod:`corecrm.app.messenger.outbound`), а не сама дверь: тело правила написано
ревизией ``0027`` целиком (план ``07-06``) и здесь не правится. Форму двери и её
поведение поштучно доказывает ``test_telegram_send.py``; здесь доказывается то,
чего оттуда не видно, — что ДВА ОДНОВРЕМЕННЫХ отправителя лимит не удваивают.

**Соблюдение лимита утверждается ЗАПРОСОМ, а не таймингом в Python.** Тайминг на
занятой машине даёт ложные красные и ложные зелёные одновременно: замер
``time.monotonic()`` вокруг ``await`` меряет планировщик, а не отправку. Запрос
(«покажи пары соседних ``sent`` одного чата с интервалом меньше окна») меряет
ровно то, за что отвечает продукт, и читается человеком при разборе инцидента
той же строкой.

**Обе половины рубежа несущие, и обе опровержимы разными срывами:**

* *незаконная* — «быстрее секунды нельзя»: срыв подменяет МЕХАНИЗМ (предикат
  сериализации в двери → ``asyncio.sleep`` в цикле каждого отправителя). Узел
  обязан покраснеть на двух отправителях и остаться зелёным на одном: это и есть
  доказательство, что лимит держит очередь, а не цикл;
* *законная* — «разные чаты идут параллельно»: срыв снимает из предиката двери
  сравнение ``chat_key`` (то есть сериализует всё подряд). Узел параллельности
  краснеет, интервальный остаётся зелёным. Правило, запретившее параллельность,
  превратило бы контур с сотней переписок в ленту на сто секунд — и было бы
  зелёным по всем остальным узлам этой полосы.

Обстановки строятся ВЛАДЕЛЬЦЕМ, а отправители ходят ролью приложения без
tenant-GUC — ровно так, как будет ходить процесс ``tgsend`` (план ``07-11``):
видимость кросс-тенантного отправителя есть SECURITY DEFINER-двери, и только
они.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import pathlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.messenger import outbound
from tests.integration import test_auth, test_telegram_send

pytestmark = [pytest.mark.db]

# Фикстуры и форма строки очереди заимствуются, а не переписываются: второй дом
# формы разошёлся бы с первым молча — ровно тот класс дефекта, что нашёл `D9`
# (два списка одного факта без прибора между ними).
app_role_url = test_auth.app_role_url
owner = test_telegram_send.owner
two_tenants = test_telegram_send.two_tenants
_queue_row = test_telegram_send._queue

#: Таблица очереди. Имя берётся из полосы двери по той же причине.
QUEUE_TABLE = test_telegram_send.QUEUE_TABLE

#: Корень исходников — предмет узла «число объявлено ровно один раз».
SRC_ROOT = pathlib.Path(outbound.__file__).resolve().parents[3]

#: Цитата первоисточника: ``core.telegram.org/bots/faq``, прочитано 2026-09-08.
#: Секунда — не наш выбор и не наш вкус, а цифра платформы.
PLATFORM_QUOTE = "In a single chat, avoid sending more than one message per second"


# ---------------------------------------------------------------------------
# Приборы разбора: признак ищется в РАЗОБРАННОМ коде, а не в тексте файла
# ---------------------------------------------------------------------------


def _called_names(source: str) -> set[str]:
    """Имена всего, что в этом коде ВЫЗЫВАЕТСЯ, — по AST, а не по подстроке.

    Гейт, красный на собственном объяснении, живёт недолго: его сужают, потом
    выключают (правило фазы 6, случай был дважды). Модуль обязан объяснять,
    почему он не спит, — значит слово ``sleep`` в его докстроке законно, а
    вызов ``asyncio.sleep`` — нет. Различить одно от другого умеет только
    разбор.
    """
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        target = node.func
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, ast.Attribute):
            names.add(target.attr)
    return names


def _assigned_once(name: str) -> list[pathlib.Path]:
    """Файлы исходников, где имя ПРИСВАИВАЕТСЯ на уровне модуля.

    Присваивание, а не упоминание: импорт константы в вызывающем — это её
    употребление, а второе присваивание — второй дом.
    """
    homes: list[pathlib.Path] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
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
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                homes.append(path)
    return homes


# ---------------------------------------------------------------------------
# Обстановка
# ---------------------------------------------------------------------------


async def _open_senders(dsn: str, count: int) -> list[psycopg.AsyncConnection[TupleRow]]:
    """``count`` независимых соединений роли приложения, каждое в autocommit.

    Autocommit намеренно: у каждой двери своя транзакция, как у релея. Общая
    транзакция на двух отправителей сделала бы их одним — и проба
    конкурентности мерила бы порядок исполнения, а не рубеж (случай №1
    каталога).
    """
    return [await psycopg.AsyncConnection.connect(dsn, autocommit=True) for _ in range(count)]


async def _close(connections: list[psycopg.AsyncConnection[TupleRow]]) -> None:
    """Закрыть все соединения БЕЗУСЛОВНО.

    Урок ``07-01``, проба 2: уборка, стоящая после чего-либо, что может не
    случиться, оставляет блокировку — и следующий узел ждёт её десять минут
    вместо восьми секунд.
    """
    for conn in connections:
        await conn.close()


def _violating_pairs(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, window: timedelta
) -> int:
    """Сколько ПАР соседних отправок одного чата легли ближе окна друг к другу.

    Это и есть проверка лимита запросом. Ноль означает «ни одна пара не
    нарушила»; человек, разбирающий инцидент, задаёт базе ровно этот вопрос и
    получает ровно эти строки.
    """
    row = conn.execute(
        "select count(*) from ("
        "  select sent_at,"
        "         lag(sent_at) over ("
        "           partition by tenant_id, channel, chat_key order by sent_at) as previous"
        f"    from {QUEUE_TABLE}"
        "   where tenant_id = %s and state = 'sent') as adjacent"
        " where previous is not null and sent_at - previous < %s",
        (tenant_id, window),
    ).fetchone()
    assert row is not None
    return int(row[0])


async def _drain(
    conn: psycopg.AsyncConnection[TupleRow],
    *,
    done: list[int],
    total: int,
    deadline: float,
    attempt_of: Callable[[outbound.OutboundRow], outbound.Attempt] | None = None,
) -> int:
    """Цикл одного отправителя: ``claim → эффект → mark``, без единого ``sleep`` ради лимита.

    Пауза между пустыми заборами — это ПОЛЛИНГ (у релея ``DEFAULT_POLL_SECONDS``
    ровно затем же), а не лимитер: она не зависит ни от чата, ни от того, когда
    ушло прошлое сообщение, и удвоение числа отправителей её не обходит. Форма
    цикла — ``relay_pass`` дословно, и это третий довод модуля: приём уже стоит
    в дереве и работает.
    """
    handled = 0
    loop = asyncio.get_running_loop()
    while len(done) < total and loop.time() < deadline:
        claimed = await outbound.claim(conn, limit=1)
        if not claimed:
            await asyncio.sleep(0.02)
            continue
        row = claimed[0]
        attempt = outbound.SENT if attempt_of is None else attempt_of(row)
        await outbound.mark(conn, row.id, attempt)
        if attempt.state == outbound.STATE_SENT:
            done.append(row.id)
        handled += 1
    return handled


# ---------------------------------------------------------------------------
# Правило лимита: один дом, число платформы, параметр в дверь
# ---------------------------------------------------------------------------


def test_the_interval_is_the_platform_number_and_lives_in_exactly_one_home() -> None:
    """Секунда объявлена РОВНО ОДИН раз, с цитатой первоисточника.

    Число, у которого два дома, меняют в одном — и лимит начинает соблюдаться
    наполовину, причём тише всего: обе половины выглядят верными по отдельности.
    Цитата стоит рядом с числом не для красоты: она отвечает следующему
    читателю на вопрос «можно ли поднять до полутора», и ответ — «только вслед
    за платформой».

    Литерала длительности в модуле нет: окно уезжает в дверь параметром, а
    ``timedelta`` строится из этой же константы (узел
    :func:`test_changing_the_constant_changes_the_claim_interval_without_a_migration`
    доказывает, что уезжает именно она).
    """
    assert outbound.MIN_INTERVAL_PER_CHAT_SECONDS == 1.0, (
        f"окно лимита {outbound.MIN_INTERVAL_PER_CHAT_SECONDS} не равно секунде платформы"
    )
    homes = _assigned_once("MIN_INTERVAL_PER_CHAT_SECONDS")
    assert len(homes) == 1, f"у окна лимита {len(homes)} домов: {[str(p) for p in homes]}"
    assert homes[0].name == "outbound.py", f"окно лимита объявлено не в очереди: {homes[0]}"

    source = pathlib.Path(outbound.__file__).read_text("utf-8")
    assert PLATFORM_QUOTE in source, (
        "рядом с числом нет цитаты первоисточника — следующий читатель сочтёт секунду "
        "нашим вкусом и поднимет её"
    )
    assert "interval '" not in source, (
        "в модуле стоит литерал длительности SQL: окно обязано уезжать в дверь параметром, "
        "иначе у числа снова два дома — код и применённая ревизия"
    )


def test_the_retry_ceiling_is_declared_with_the_queue_and_the_ladder_matches_it() -> None:
    """Предел попыток объявлен ВМЕСТЕ с очередью, и лестница ровно под него.

    Довод — не «на всякий случай», а замер: ``digest.send`` против недоступного
    SMTP повторялся без предела и написал 21 строку журнала (D30 фазы 6).
    Отправка в мессенджер — тот же класс, и предел, отложенный «на потом»,
    приезжает после первого же инцидента, а не до него.

    Ступеней в лестнице ровно на одну меньше, чем попыток: между первой попыткой
    и терминальной их столько же, сколько пауз. Лишняя ступень не используется
    никогда, недостающая молча повторила бы последнюю — и оба расхождения
    невидимы без этого равенства.
    """
    assert outbound.MAX_SEND_ATTEMPTS == 5, (
        f"предел попыток {outbound.MAX_SEND_ATTEMPTS} разошёлся с объявленным"
    )
    assert len(outbound.RETRY_BACKOFF_SECONDS) == outbound.MAX_SEND_ATTEMPTS - 1, (
        f"ступеней {len(outbound.RETRY_BACKOFF_SECONDS)} при пределе "
        f"{outbound.MAX_SEND_ATTEMPTS} попыток — лестница и предел разошлись"
    )
    ladder = list(outbound.RETRY_BACKOFF_SECONDS)
    assert ladder == sorted(ladder) and len(set(ladder)) == len(ladder), (
        f"лестница отступа не растёт: {ladder}. Постоянная пауза — это цикл с той же "
        f"частотой, только вежливый"
    )
    source = pathlib.Path(outbound.__file__).read_text("utf-8")
    assert "D30" in source and "21" in source, (
        "у предела попыток не назван измеренный довод (D30, 21 строка журнала) — "
        "число без довода снимают первым"
    )


def test_the_module_says_why_the_queue_holds_the_limit_and_not_a_sleep() -> None:
    """Три довода записаны, и каждый проверяемый; вызова ``sleep`` в модуле нет.

    Объявление, оставшееся прозой, выпадает молча вместе с первым рефакторингом
    докстроки (правило ``07-03``). Поэтому оно стоит ПОД УЗЛОМ: вычеркнули довод
    — покраснело здесь, а не через три плана в чужом месте.

    Групповой лимит и broadcast названы ИЗВЕСТНЫМИ и НЕ реализованными: без
    этого следующий читатель сочтёт их забытыми и добавит правило, которого
    продукту не нужно.
    """
    doc = inspect.getdoc(outbound) or ""
    for claim_text in ("второй экземпляр", "запросом", "app.outbox_claim"):
        assert claim_text in doc, (
            f"довод «почему очередь, а не sleep» неполон: не назван {claim_text!r}"
        )
    for known in ("20", "30", "broadcast"):
        assert known in doc.lower(), (
            f"неисполненный лимит платформы не назван известным: {known!r}. Забытым его "
            f"сочтут через один план"
        )
    assert "at-least-once" in doc, (
        "гарантия отправки не названа: повтор после краха между send и mark — ограничение "
        "продукта, которое объявляют, а не обнаруживают"
    )

    called = _called_names(pathlib.Path(outbound.__file__).read_text("utf-8"))
    assert "sleep" not in called, (
        "в модуле очереди есть вызов sleep: лимит, размазанный по вызывающим, нарушается "
        "первым же вторым вызывающим"
    )


def test_the_sleep_detector_reads_the_code_and_not_the_prose() -> None:
    """Канарейка прибора: обе половины, а не только запрещённая.

    Прибор, ищущий подстроку в тексте файла, покраснел бы на докстроке, которая
    ОБЪЯСНЯЕТ запрет, — и его бы сузили, а потом выключили. Прибор, не видящий
    вызова, молчал бы ровно о том, ради чего заведён.
    """
    planted = "import asyncio\n\nasync def go():\n    await asyncio.sleep(1)\n"
    assert "sleep" in _called_names(planted), "прибор не увидел настоящий вызов sleep"
    excused = '"""Клиент не спит: sleep держал бы вызывающего."""\n# sleep(1)\nX = 1\n'
    assert "sleep" not in _called_names(excused), "прибор покраснел на объяснении запрета"


def test_the_retry_plan_is_finite_and_the_platform_pause_beats_our_ladder() -> None:
    """Решение об одной попытке — чистая функция, и все её ветки названы.

    Платформа знает лучше: приехавший в 429 ``retry_after`` уважается как есть, а
    лестница — это то, что делают, когда платформа НИЧЕГО не сказала. Обратный
    порядок (наша лестница поверх платформенной паузы) есть способ получить
    троттлинг, честно предупредив о котором нас попросили подождать.
    """
    for attempts in range(1, outbound.MAX_SEND_ATTEMPTS):
        plan = outbound.after_failure(attempts=attempts, platform_answered=False)
        assert plan.state == outbound.STATE_QUEUED, (
            f"попытка {attempts} из {outbound.MAX_SEND_ATTEMPTS} признана терминальной"
        )
        assert plan.retry_after == timedelta(seconds=outbound.RETRY_BACKOFF_SECONDS[attempts - 1])
        assert plan.failure is None, "возврат в очередь назван провалом — человек увидит отказ"

    exhausted = outbound.after_failure(attempts=outbound.MAX_SEND_ATTEMPTS, platform_answered=False)
    assert exhausted.state == outbound.STATE_FAILED, (
        f"после {outbound.MAX_SEND_ATTEMPTS} попыток строка снова в очереди — это и есть "
        f"цикл без предела, замеренный D30"
    )
    assert exhausted.failure == outbound.FAILURE_CHANNEL_UNREACHABLE
    assert exhausted.retry_after is None, "терминальный отказ отложен на потом — потома не будет"

    rejected = outbound.after_failure(attempts=outbound.MAX_SEND_ATTEMPTS, platform_answered=True)
    assert rejected.failure == outbound.FAILURE_PLATFORM_REJECTED, (
        "отказ платформы и недостижимость канала слились в один ключ — человек в очереди "
        "не отличит «не приняли» от «не дошли»"
    )

    told = outbound.after_failure(attempts=1, platform_answered=True, retry_after=47)
    assert told.retry_after == timedelta(seconds=47), (
        f"платформа попросила 47 с, очередь взяла {told.retry_after} — наша лестница поверх "
        f"её паузы есть способ получить троттлинг"
    )


def test_the_failure_dictionary_is_closed_and_matches_the_schema(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Два ключа провала, и словарь тот же, что в CHECK'е ревизии.

    Ключ, живущий только в коде, доезжает до экрана и падает на вставке; ключ,
    живущий только в схеме, не выдаётся никем. Оба состояния тихие, и различить
    их можно только сверкой множеств.
    """
    assert outbound.FAILURES == frozenset(
        {outbound.FAILURE_PLATFORM_REJECTED, outbound.FAILURE_CHANNEL_UNREACHABLE}
    )
    assert outbound.failure_key(platform_answered=True) == outbound.FAILURE_PLATFORM_REJECTED
    assert outbound.failure_key(platform_answered=False) == outbound.FAILURE_CHANNEL_UNREACHABLE

    checks = " ".join(
        str(row[0])
        for row in owner.execute(
            "select pg_get_constraintdef(con.oid) from pg_constraint as con"
            " where con.conrelid = %s::regclass and con.contype = 'c'",
            (QUEUE_TABLE,),
        )
    )
    for key in sorted(outbound.FAILURES):
        assert f"'{key}'" in checks, f"ключ провала {key!r} не назван схемой очереди"


def test_the_claim_lock_key_is_not_the_one_the_migrations_take() -> None:
    """Два дома одного пространства имён, и прибор между ними.

    Advisory-локи живут в ОДНОМ пространстве на кластер: совпадение ключей
    отправителя и ``alembic upgrade`` поставило бы их в очередь друг за другом, и
    симптом («канал молчит, пока идёт развёртывание») не указывал бы на причину.
    Обе константы «произвольны, но зафиксированы» — то есть разойтись они не
    могут, а СОЙТИСЬ могут, и молча (``D9``: факт живёт в двух домах, прибора
    между ними нет).

    Ключ миграций читается разбором ``migrations/env.py``, а не импортом: импорт
    поднял бы alembic-контекст ради одного числа.
    """
    env = SRC_ROOT.parents[0] / "migrations" / "env.py"
    assert env.exists(), f"файла миграций нет по ожидаемому пути: {env}"
    keys = [
        node.value.value
        for node in ast.parse(env.read_text("utf-8")).body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "ADVISORY_LOCK_KEY" for t in node.targets)
        and isinstance(node.value, ast.Constant)
    ]
    assert len(keys) == 1, f"ключ лока миграций объявлен {len(keys)} раз"
    assert outbound.CLAIM_LOCK_KEY != keys[0], (
        f"забор и миграции берут ОДИН advisory-лок ({keys[0]}): отправитель встанет на "
        f"время развёртывания, и причина не будет видна ниоткуда"
    )


@pytest.mark.slow
async def test_the_claim_waits_for_the_lock_and_goes_through_once_it_is_free(
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
) -> None:
    """Забор ДЕЙСТВИТЕЛЬНО берёт лок — доказано механизмом, а не чтением кода.

    Замер этого плана нашёл, почему лок нужен: предикат сериализации в двери
    читает свой снимок, и незафиксированный ``sending`` соседа в него не входит.
    Узел, проверяющий наличие строки ``pg_advisory_xact_lock`` в исходнике,
    зеленел бы и на закомментированной — поэтому лок держится ЧУЖИМ соединением,
    а забор обязан на нём встать.

    Обе половины: под чужим локом забор ждёт, после снятия — проходит. Без
    второй половины узел был бы зелен и у забора, который просто сломан.
    """
    mine, _ = two_tenants
    _queue_row(owner, mine, chat_key="-1800")

    blocker, sender_conn = await _open_senders(app_role_url, 2)
    try:
        await blocker.execute("select pg_advisory_lock(%s)", (outbound.CLAIM_LOCK_KEY,))
        pending = asyncio.ensure_future(outbound.claim(sender_conn, limit=10))
        finished, _unfinished = await asyncio.wait({pending}, timeout=1.5)
        assert not finished, (
            "забор прошёл, пока чужое соединение держит его лок: заборы не взаимно "
            "исключены, и два отправителя снова возьмут две строки одного чата"
        )
        await blocker.execute("select pg_advisory_unlock(%s)", (outbound.CLAIM_LOCK_KEY,))
        claimed = await asyncio.wait_for(pending, timeout=15.0)
        assert [row.chat_key for row in claimed if row.tenant_id == mine] == ["-1800"], (
            f"после снятия лока забор так и не выдал строку: {claimed}"
        )
    finally:
        await _close([blocker, sender_conn])


# ---------------------------------------------------------------------------
# Интервал уезжает в дверь ПАРАМЕТРОМ
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_changing_the_constant_changes_the_claim_interval_without_a_migration(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Изменил константу — поведение забора изменилось НЕМЕДЛЕННО, без миграции.

    Это собственная проба плана, сделанная постоянным узлом. Она была бы
    неспособна покраснеть, если бы окно генерировалось в SQL: применённая
    ревизия несёт замороженную копию числа и константы не читает (случай №3
    каталога, распознанный ревизией ``0027`` до постановки).

    Обе половины: широкое окно чат ДЕРЖИТ, нулевое — ОТПУСКАЕТ. Без второй
    половины узел был бы зелен и у забора, который не выдаёт ничего никогда.
    """
    mine, _ = two_tenants
    _queue_row(
        owner,
        mine,
        chat_key="-1101",
        state="sent",
        sent_at=datetime.now(UTC) - timedelta(seconds=2),
    )
    _queue_row(owner, mine, chat_key="-1101")

    connections = await _open_senders(app_role_url, 1)
    try:
        monkeypatch.setattr(outbound, "MIN_INTERVAL_PER_CHAT_SECONDS", 3600.0)
        held = await outbound.claim(connections[0], limit=10)
        assert [row.chat_key for row in held if row.tenant_id == mine] == [], (
            "константа поднята до часа, а забор всё равно выдал чат, в который сообщение "
            "ушло две секунды назад: окно приезжает в дверь НЕ из неё"
        )

        monkeypatch.setattr(outbound, "MIN_INTERVAL_PER_CHAT_SECONDS", 0.0)
        passed = await outbound.claim(connections[0], limit=10)
        assert [row.chat_key for row in passed if row.tenant_id == mine] == ["-1101"], (
            f"при нулевом окне забор всё равно ничего не выдал: {passed}. Дверь, не "
            f"выдающая ничего никогда, прошла бы первую половину этого узла"
        )
    finally:
        await _close(connections)


# ---------------------------------------------------------------------------
# Марочный узел: ДВА отправителя одновременно
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_two_concurrent_senders_do_not_double_the_platform_limit(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
) -> None:
    """Один чат, четыре сообщения, ДВА отправителя — и ни одной пары ближе секунды.

    Отправители независимы по-настоящему: два соединения, две задачи на одном
    цикле, стартующие вместе. Прогон строго по очереди удержал бы лимит сам
    порядком исполнения, и узел был бы зелен при ЛЮБОЙ реализации (случай №1
    каталога).

    Утверждение — запросом к очереди, а не таймингом: ``lag(sent_at)`` по чату
    даёт ровно те пары, которые нарушили бы условия платформы, и ноль строк есть
    ответ на вопрос человека, а не на вопрос профилировщика.

    Второе утверждение того же узла: одна строка не берётся дважды. Без него
    «ноль нарушивших пар» было бы достижимо отправкой одной строки четыре раза
    подряд с интервалом — то есть четырьмя копиями одного сообщения клиенту.
    """
    mine, _ = two_tenants
    total = 4
    ids = [_queue_row(owner, mine, chat_key="-1200", body=f"Реплика {n}") for n in range(total)]

    connections = await _open_senders(app_role_url, 2)
    delivered: list[int] = []
    try:
        deadline = asyncio.get_running_loop().time() + 60.0
        handled = await asyncio.gather(
            *(_drain(conn, done=delivered, total=total, deadline=deadline) for conn in connections)
        )
    finally:
        await _close(connections)

    assert sorted(delivered) == sorted(ids), (
        f"ушло {len(delivered)} строк из {total}: {delivered}. Узел, в котором очередь "
        f"не разобрана, доказал бы лимит молчанием"
    )
    assert all(count > 0 for count in handled), (
        f"работал только один отправитель ({handled}) — конкурентности не было, и рубеж "
        f"держал порядок исполнения, а не очередь"
    )

    rows = {
        int(row[0]): (str(row[1]), int(row[2]))
        for row in owner.execute(
            f"select id, state, attempts from {QUEUE_TABLE} where tenant_id = %s", (mine,)
        )
    }
    assert {state for state, _ in rows.values()} == {"sent"}, f"не все строки ушли: {rows}"
    doubled = {row_id: attempts for row_id, (_, attempts) in rows.items() if attempts != 1}
    assert not doubled, (
        f"строку забрали больше одного раза: {doubled}. `for update skip locked` не держит, "
        f"и второй отправитель отправил то же самое"
    )

    window = timedelta(seconds=outbound.MIN_INTERVAL_PER_CHAT_SECONDS)
    violated = _violating_pairs(owner, mine, window)
    assert violated == 0, (
        f"{violated} пар соседних отправок одного чата легли ближе {window}: два отправителя "
        f"удвоили частоту, то есть лимит держал цикл, а не очередь"
    )


@pytest.mark.slow
async def test_concurrent_claims_put_at_least_two_different_chats_in_flight(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
) -> None:
    """ЗАКОННАЯ половина рубежа: разные чаты идут параллельно, и это опровержимо.

    Без неё реализация, сериализующая вообще всё подряд, была бы зелёной по всем
    остальным узлам полосы и выглядела бы правильной — а контур с сотней
    переписок превратился бы в ленту на сто секунд.

    Форма — ЗАПРОСОМ, потому что тайминг эта полоса себе запретила: после
    нескольких одновременных заборов в состоянии ``sending`` обязаны находиться
    строки не менее чем ДВУХ различных чатов.

    Тот же узел несёт и незаконную половину рядом: чат, у которого попытка уже в
    полёте, не выдаётся никому. Обе половины на одной обстановке — потому что
    правило одно, и разводить его по двум узлам значило бы разрешить им
    разойтись.
    """
    mine, _ = two_tenants
    parallel = ("-1301", "-1302", "-1303", "-1304")
    _queue_row(owner, mine, chat_key="-1300", state="sending")
    held_back = _queue_row(owner, mine, chat_key="-1300")
    for chat in parallel:
        _queue_row(owner, mine, chat_key=chat)

    connections = await _open_senders(app_role_url, len(parallel))
    try:
        claimed = await asyncio.gather(*(outbound.claim(conn, limit=1) for conn in connections))
    finally:
        await _close(connections)

    taken = [row for batch in claimed for row in batch if row.tenant_id == mine]
    chats = {row.chat_key for row in taken}
    assert len(chats) >= 2, (
        f"{len(connections)} одновременных заборов оставили в полёте строки {len(chats)} "
        f"различных чатов ({sorted(chats)}): забор сериализовал ВСЁ, а не чат"
    )
    assert held_back not in {row.id for row in taken}, (
        "выдана строка чата, в котором попытка уже в полёте: перезапуск отправителя "
        "положил бы вторую реплику поверх первой"
    )

    flight = {
        str(row[0])
        for row in owner.execute(
            f"select distinct chat_key from {QUEUE_TABLE}"
            " where tenant_id = %s and state = 'sending'",
            (mine,),
        )
    }
    assert len(flight) >= 2, (
        f"в состоянии sending одновременно только чаты {sorted(flight)}: очередь тенанта "
        f"выродилась в один поток"
    )


# ---------------------------------------------------------------------------
# Ретрай конечен
# ---------------------------------------------------------------------------


@pytest.mark.slow
async def test_the_retry_is_finite_and_the_journal_does_not_grow(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
) -> None:
    """Канал не отвечает ВСЕГДА: попыток ровно предел, потом строка встаёт ``failed``.

    Замер D30 фазы 6 нашёл 21 строку журнала у ``digest.send`` против
    недоступного SMTP: знаменатель метрик агента загрязняется именно так, и это
    уже наблюдалось живьём. Здесь утверждается верхняя граница — и она проверена
    не «примерно», а числом попыток в самой строке.

    Отсчёт времени лестницы отматывается ВЛАДЕЛЬЦЕМ между попытками, и это
    названо вслух: узел проверяет КОНЕЧНОСТЬ ретрая и величину пауз, а не
    умение ждать двенадцать минут. Пауза утверждается своим сравнением до
    отмотки.

    Строка не исчезает: человек обязан увидеть, что сообщение не ушло (P7-11), и
    вернуть текст в поле (P7-12).
    """
    mine, _ = two_tenants
    row_id = _queue_row(owner, mine, chat_key="-1400")
    journal_before = owner.execute("select count(*) from app.action_log").fetchone()
    assert journal_before is not None

    connections = await _open_senders(app_role_url, 1)
    attempts_made = 0
    pauses: list[float] = []
    try:
        for _ in range(outbound.MAX_SEND_ATTEMPTS * 3):
            claimed = await outbound.claim(connections[0], limit=10)
            mine_rows = [row for row in claimed if row.tenant_id == mine]
            if not mine_rows:
                break
            row = mine_rows[0]
            attempts_made += 1
            plan = outbound.after_failure(attempts=row.attempts, platform_answered=False)
            await outbound.mark(connections[0], row.id, plan)
            state = owner.execute(
                f"select state, attempts, failure, not_before from {QUEUE_TABLE} where id = %s",
                (row_id,),
            ).fetchone()
            assert state is not None
            if plan.state == outbound.STATE_QUEUED:
                pauses.append((state[3] - datetime.now(UTC)).total_seconds())
                owner.execute(
                    f"update {QUEUE_TABLE} set not_before = now() where id = %s", (row_id,)
                )
    finally:
        await _close(connections)

    final = owner.execute(
        f"select state, attempts, failure from {QUEUE_TABLE} where id = %s", (row_id,)
    ).fetchone()
    assert final is not None
    assert attempts_made == outbound.MAX_SEND_ATTEMPTS, (
        f"попыток сделано {attempts_made} при пределе {outbound.MAX_SEND_ATTEMPTS}: "
        f"ретрай без предела — это DoS на собственный журнал, а не настойчивость"
    )
    assert int(final[1]) == outbound.MAX_SEND_ATTEMPTS, f"счётчик попыток разошёлся: {final}"
    assert str(final[0]) == "failed", f"недоступный канал не признан недоступным: {final}"
    assert str(final[2]) == outbound.FAILURE_CHANNEL_UNREACHABLE, (
        f"провал назван ключом {final[2]!r}: человек в очереди не отличит «не дошли» от "
        f"«не приняли»"
    )
    assert pauses == sorted(pauses) and len(pauses) == outbound.MAX_SEND_ATTEMPTS - 1, (
        f"паузы между попытками не выросли по лестнице: {pauses}"
    )

    journal_after = owner.execute("select count(*) from app.action_log").fetchone()
    assert journal_after is not None
    written = int(journal_after[0]) - int(journal_before[0])
    assert written == 0, (
        f"отправитель написал {written} строк журнала за {attempts_made} попыток. У D30 их "
        f"был 21 на одной недоступной службе — попытка отправки не есть действие человека"
    )


@pytest.mark.slow
async def test_a_reachable_channel_sends_on_the_first_attempt_without_retry(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
) -> None:
    """Вторая половина предела: на штатном пути он не превращается в задержку.

    Проба, доказавшая только «лишнего не случается», зелена и у очереди, которая
    не отправляет НИЧЕГО. Поэтому рядом стоит утверждение о законном исходе:
    доступный канал уносит сообщение с ПЕРВОЙ попытки и не ждёт ни одной паузы.
    """
    mine, _ = two_tenants
    row_id = _queue_row(owner, mine, chat_key="-1500")

    connections = await _open_senders(app_role_url, 1)
    try:
        claimed = [
            row for row in await outbound.claim(connections[0], limit=10) if row.tenant_id == mine
        ]
        assert len(claimed) == 1, f"забор не выдал единственную строку: {claimed}"
        await outbound.mark(connections[0], claimed[0].id, outbound.SENT)
    finally:
        await _close(connections)

    final = owner.execute(
        f"select state, attempts, sent_at, failure from {QUEUE_TABLE} where id = %s", (row_id,)
    ).fetchone()
    assert final is not None
    assert str(final[0]) == "sent" and int(final[1]) == 1, (
        f"штатная отправка стоила больше одной попытки: {final}"
    )
    assert final[2] is not None and final[3] is None, f"успех датирован как провал: {final}"


@pytest.mark.slow
async def test_a_429_moves_not_before_by_the_platform_pause_and_not_our_retry_ladder(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
) -> None:
    """Платформа назвала паузу — уважается ОНА, а не наша лестница.

    ``retry_after`` приезжает полем исключения клиента (``07-02``: клиент не спит
    никогда) и уходит в дверь параметром — по тому же доводу, что и окно забора.
    Число выбрано непохожим ни на одну ступень лестницы: совпадение сделало бы
    узел зелёным при обоих поведениях.
    """
    mine, _ = two_tenants
    pause = 47
    assert float(pause) not in set(outbound.RETRY_BACKOFF_SECONDS), (
        "пауза пробы совпала со ступенью лестницы — узел был бы зелен при обоих поведениях"
    )
    row_id = _queue_row(owner, mine, chat_key="-1600")

    connections = await _open_senders(app_role_url, 1)
    try:
        claimed = [
            row for row in await outbound.claim(connections[0], limit=10) if row.tenant_id == mine
        ]
        assert len(claimed) == 1
        plan = outbound.after_failure(
            attempts=claimed[0].attempts, platform_answered=True, retry_after=pause
        )
        await outbound.mark(connections[0], claimed[0].id, plan)
    finally:
        await _close(connections)

    final = owner.execute(
        f"select state, not_before from {QUEUE_TABLE} where id = %s", (row_id,)
    ).fetchone()
    assert final is not None
    assert str(final[0]) == "queued", f"429 признан терминальным отказом: {final}"
    waited = (final[1] - datetime.now(UTC)).total_seconds()
    assert pause - 5 <= waited <= pause, (
        f"платформа попросила {pause} с, очередь ждёт {waited:.1f} с — взята наша лестница "
        f"{outbound.RETRY_BACKOFF_SECONDS}"
    )


@pytest.mark.slow
async def test_marking_the_same_row_twice_does_not_rewrite_the_send(
    owner: psycopg.Connection[TupleRow],
    two_tenants: tuple[uuid.UUID, uuid.UUID],
    app_role_url: str,
) -> None:
    """Пометка идемпотентна, и гарантия названа честно: at-least-once.

    Краш между отправкой и пометкой не превращается в отмену состоявшегося
    факта: вторая пометка адресует строку в состоянии ``sending`` и не находит
    её. Повтор ОТПРАВКИ при этом возможен, и это не выбирается — эффект и
    чекпойнт лежат в разных транзакциях (замер S8 фазы 6, план ``05-16``).
    Идемпотентность на ВХОДЕ держит ключ команды; на выходе повтор есть
    ограничение продукта, которое объявляют, а не обнаруживают.
    """
    mine, _ = two_tenants
    row_id = _queue_row(owner, mine, chat_key="-1700")

    connections = await _open_senders(app_role_url, 1)
    try:
        claimed = [
            row for row in await outbound.claim(connections[0], limit=10) if row.tenant_id == mine
        ]
        assert len(claimed) == 1
        await outbound.mark(connections[0], claimed[0].id, outbound.SENT)
        first = owner.execute(
            f"select sent_at from {QUEUE_TABLE} where id = %s", (row_id,)
        ).fetchone()
        await outbound.mark(connections[0], claimed[0].id, outbound.SENT)
    finally:
        await _close(connections)

    assert first is not None
    again = owner.execute(
        f"select state, sent_at, attempts from {QUEUE_TABLE} where id = %s", (row_id,)
    ).fetchone()
    assert again is not None
    assert str(again[0]) == "sent" and again[1] == first[0], (
        f"повторная пометка переписала состоявшуюся отправку: {again} против {first}"
    )
    assert int(again[2]) == 1, "повторная пометка посчитала лишнюю попытку"
