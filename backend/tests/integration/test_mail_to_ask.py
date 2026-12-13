"""Сквозной узел фазы 3: письмо в ящике → ASK со ссылкой на фрагмент (план 03-14).

Каждый пролёт цепочки доказан по отдельности прежними планами: ingest (03-06),
консюмер воркера (03-08), релей (03-11). Этот файл доказывает, что ШВЫ между
ними не текут — маршрут диаграммы 03-RESEARCH § Architecture Patterns проходится
целиком, продуктовыми поверхностями, без ручных вставок между пролётами:

    APPEND в Dovecot → ``corecrm ingest --once`` → interaction + спаны индекса
    → app.outbox → ``relay_pass`` → JetStream → ``consume_events`` воркера →
    пересборка (tenant, client) → корпус store несёт фрагмент письма → ASK
    отвечает по письму со ссылкой на этот фрагмент.

**Двухрежимность честная — той же дисциплиной, что ASK-тесты фазы 2.** Узлы 1,
3, 4 не требуют модели и зелены против testcontainers (Dovecot + NATS +
Postgres). Узел 2 требует поднятых воркера и ``llama-server`` — фикстуры
``worker_url``/``llm_url`` пропускают его с причиной, называющей и сервис, и
переменную, и способ починки (канон «тихих заглушек нет»).

**Consume-функция воркера — настоящая, по пути файла.** ``corecrm_worker`` не
ставится в backend-venv (D-16: колесо движка пиннит fastapi/httpx против версий
бэкенда), а узел обязан гнать ПРОДУКТОВЫЙ цикл консюмера, не пересказ. Модуль
``worker/src/corecrm_worker/events.py`` намеренно зависит только от stdlib и
nats-py (который в backend-venv с 03-05), поэтому он загружается по пути —
тот же кросс-деревный доступ, которым узел паритета 03-11
(``test_stream_config_parity_with_worker``) читает его исходник.

Проба «фрагмент письма попал в корпус store» — та же, какой фаза 2 проверяла
состав корпуса (``test_index_corpus``): корпусом store является ровно выборка
``corpus_for`` воркера — ``content_span`` активной версии, класса observed, по
``subject_id`` клиента. Узел 2 закрывает вторую половину той же пробы живым
store: маркер источника из потока ASK резолвится в фрагмент этого письма.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg.rows import TupleRow

ingest = pytest.importorskip(
    "corecrm.app.mail.ingest",
    reason="активируется планом 03-06: модуля corecrm.app.mail.ingest ещё нет",
)

import nats  # noqa: E402

from corecrm.adapters import nats_relay  # noqa: E402
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION  # noqa: E402
from corecrm.app.mail.noise import DEFAULT_NOISE_RULES  # noqa: E402
from corecrm.settings import get_settings  # noqa: E402
from tests.integration import test_ask_stream, test_auth, test_bus, test_mail_ingest  # noqa: E402
from tests.integration.conftest import DovecotImap  # noqa: E402

Contour = test_auth.Contour

#: DSN роли приложения — редакция test_ask_stream, а не test_auth: она уважает
#: ``CORECRM_APP_PASSWORD``, без которого узел 2 в режиме «контур поднят»
#: отрезал бы поднятый рядом воркер от базы случайным паролем (ограничение
#: харнесса, записанное трижды — см. докстроку той фикстуры).
app_role_url = test_ask_stream.app_role_url
contour = test_auth.contour
client = test_auth.client
login = test_auth.login
domain = test_bus.domain
mailbox_user = test_mail_ingest.mailbox_user

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Уникальная фактура письма: по ней задаётся вопрос ASK, ею же ловится шум.
#: «77-К» не встречается ни в сиде, ни в соседних узлах — лексическое совпадение
#: retrieval обязано указывать ровно на это письмо.
FACT_SUBJECT = "Поставка №77-К"
FACT_MARKER = "77-К"
FACT_BODY = (
    "Добрый день! Поставка №77-К переносится на 12 октября, "
    "просим подтвердить готовность склада к приёмке."
)
ASK_QUESTION = "Что с поставкой 77-К?"

FACT_LETTER = test_mail_ingest._letter(
    msgid="<supply-77k@example.test>",
    subject=FACT_SUBJECT,
    body=FACT_BODY,
    sent_at=test_mail_ingest.BASE_DT,
)

#: Шторм ресинка: три письма одной цепочки одного клиента — «полный ресинк»
#: обязан не удвоить ни одно и не породить повторной лавины событий.
STORM_CORPUS: tuple[bytes, ...] = (
    FACT_LETTER,
    test_mail_ingest._letter(
        msgid="<supply-77k-reply@example.test>",
        subject=f"Re: {FACT_SUBJECT}",
        body="Склад готов, ждём машину двенадцатого октября к девяти утра.",
        sent_at=test_mail_ingest.BASE_DT + timedelta(minutes=9),
    ),
    test_mail_ingest._letter(
        msgid="<supply-77k-docs@example.test>",
        subject=f"Re: {FACT_SUBJECT}",
        body="Высылаем пропуска на водителей и схему проезда к рампе.",
        sent_at=test_mail_ingest.BASE_DT + timedelta(minutes=21),
    ),
)


def _noise_letter() -> bytes:
    """Автоответчик ТОЙ ЖЕ фактуры от ИЗВЕСТНОГО адреса.

    Обе детали несущие: одинаковая фактура делает «шума нет в корпусе»
    проверяемым лексическим маркером, а известный отправитель доказывает
    сквозным путём, что шум решается ДО identity («автоответчик известного
    клиента — всё ещё автоответчик», CHAN-05).
    """
    msg = EmailMessage()
    msg["Message-ID"] = "<supply-77k-autoreply@example.test>"
    msg["From"] = test_mail_ingest.KNOWN_ADDR
    msg["To"] = test_mail_ingest.CRM_ADDR
    msg["Subject"] = f"Автоответ: {FACT_SUBJECT}"
    msg["Date"] = format_datetime(test_mail_ingest.BASE_DT + timedelta(minutes=3))
    msg["Auto-Submitted"] = "auto-replied"
    msg.set_content(FACT_BODY)
    return bytes(msg)


#: Файл настоящего консюмера воркера. Путь, а не импорт, — довод в докстроке
#: модуля; тот же корень, что у узла паритета 03-11.
_WORKER_EVENTS_PATH = (
    Path(__file__).resolve().parents[3] / "worker" / "src" / "corecrm_worker" / "events.py"
)

#: Сколько ждать пересборки/расчёта консюмера, секунды (форма worker/tests).
SCENARIO_TIMEOUT = 30.0


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def clean_outbox(owner: psycopg.Connection[TupleRow]) -> None:
    """Сценарий начинает с пустой очереди: накопленное соседями — published.

    Та же тестовая уборка, что в ``test_outbox_relay`` (и с той же оговоркой):
    релей claim'ит ВСЁ незапомеченное кросс-тенантно, и без пометки счётчики
    публикаций и вызовы пересборки считали бы события соседних узлов сессии.
    Продуктовый Pitfall 10 не ревизуется — релей ничего задним числом не метит.
    """
    owner.execute("update app.outbox set published_at = now() where published_at is null")


def _load_worker_events() -> ModuleType:
    """Загрузить ``worker/events.py`` по пути — настоящую consume-функцию."""
    spec = importlib.util.spec_from_file_location(
        "corecrm_worker_events_mail_gate", _WORKER_EVENTS_PATH
    )
    assert spec is not None and spec.loader is not None, _WORKER_EVENTS_PATH
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(coro: Any) -> Any:
    """asyncio.run с Selector-циклом на Windows — асинхронный psycopg иначе
    отказывается подключаться (та же оговорка, что у ``corecrm ingest``)."""
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coro)


async def _consumer_settled(js: Any, durable: str) -> None:
    """Дождаться расчёта durable-консюмера: ни pending, ни ack pending.

    ``num_ack_pending == 0`` — falsifiable-половина (форма worker/tests):
    доставленное-но-неподтверждённое повторный fetch не отдал бы до ack_wait,
    то есть «пересборка вызвана» без этой сверки зеленела бы и на потерянном ack.
    """
    deadline = time.monotonic() + SCENARIO_TIMEOUT
    info = await js.consumer_info(nats_relay.STREAM_NAME, durable)
    while time.monotonic() < deadline:
        info = await js.consumer_info(nats_relay.STREAM_NAME, durable)
        if not info.num_ack_pending and not info.num_pending:
            return
        await asyncio.sleep(0.2)
    pytest.fail(
        f"консюмер {durable} не рассчитался за {SCENARIO_TIMEOUT} с: "
        f"num_pending={info.num_pending}, num_ack_pending={info.num_ack_pending}"
    )


def _corpus_rows(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Состав корпуса store — ТОЙ ЖЕ выборкой, что ``corpus_for`` воркера.

    Активная версия нарезки, класс observed, subject — клиент: ровно предикат
    ``_SPANS`` из ``worker/src/corecrm_worker/corpus.py``, и ровно та проба, по
    которой фаза 2 сверяла ``chunk_count`` сборки с числом строк
    (``test_index_corpus::test_the_corpus_is_interactions_and_notes_of_the_active_version``).
    """
    return conn.execute(
        "select id, source_id, subject_id, quote from public.content_span"
        " where tenant_id = %s and chunker_version = %s and record_class = 'observed'"
        "   and subject_id is not null"
        " order by source_id, ord",
        (tenant_id, ACTIVE_CHUNKER_VERSION),
    ).fetchall()


def _tenant_outbox(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select id, subject, payload->>'interaction_id', payload->>'client_id',"
        "       published_at is not null"
        "  from app.outbox where tenant_id = %s order by id",
        (tenant_id,),
    ).fetchall()


# ---------------------------------------------------------------------------
# Узел 1 (критерий 1 без LLM): письмо доезжает до корпуса store всей цепочкой
# ---------------------------------------------------------------------------


def test_letter_to_index_chain(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
    nats_js: str,
    clean_outbox: None,
) -> None:
    """APPEND → ingest → outbox → релей → JetStream → консюмер → корпус store.

    Ни одной ручной вставки между пролётами: письмо кладётся в настоящий ящик,
    проход идёт продуктовой командой, релей — продуктовой ``relay_pass``,
    событие вычитывает НАСТОЯЩАЯ ``consume_events`` воркера, и корпус в конце
    сверяется выборкой ``corpus_for``. Пересборка здесь — инжектируемый
    callable (шов, которым воркер доказывал 03-08): предмет узла — доезд
    события и состав корпуса, а живой store закрывает узел 2.
    """
    client_id, _ = test_mail_ingest._seed_identity(owner, domain)
    test_mail_ingest._append_all(dovecot_imap, mailbox_user, (FACT_LETTER,))

    test_mail_ingest._ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    # Пролёт ingest → outbox: ровно одно событие, ещё не опубликованное.
    queued = _tenant_outbox(owner, domain.tenant_id)
    assert len(queued) == 1, queued
    _row_id, subject, payload_interaction, payload_client, published = queued[0]
    assert subject == "interaction.created"
    assert payload_client == str(client_id)
    assert not published, "строка опубликована до релея — кто-то публикует мимо процесса"
    interaction_id = UUID(str(payload_interaction))

    # Пролёты релей → JetStream → консюмер: настоящая consume-функция воркера.
    events_module = _load_worker_events()
    durable = f"mailgate-{uuid.uuid4().hex[:8]}"

    async def _scenario() -> list[tuple[str, str]]:
        nc = await nats.connect(nats_js)
        try:
            js = nc.jetstream()
            await nats_relay.ensure_stream(js)
            # Изоляция на session-scope сервере — прецедент worker/tests и
            # test_outbox_relay: свежий durable читает стрим с начала.
            await js.purge_stream(nats_relay.STREAM_NAME)

            conn: AsyncConnection[TupleRow] = await AsyncConnection.connect(
                app_role_url, autocommit=True
            )
            try:
                assert await nats_relay.relay_pass(conn, js, batch=10) == 1
            finally:
                await conn.close()

            calls: list[tuple[str, str]] = []
            done = asyncio.Event()

            async def _rebuild(tenant: str, rebuilt_client: str) -> None:
                calls.append((tenant, rebuilt_client))
                done.set()

            task: asyncio.Task[None] = asyncio.create_task(
                events_module.consume_events(nats_js, durable=durable, rebuild=_rebuild)
            )
            try:
                await asyncio.wait_for(done.wait(), timeout=SCENARIO_TIMEOUT)
                await _consumer_settled(js, durable)
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            return calls
        finally:
            await nc.close()

    calls = _run(_scenario())
    assert calls == [(str(domain.tenant_id), str(client_id))], (
        f"пересборка вызвана не для (tenant, client) письма: {calls}"
    )

    # Строка outbox помечена published — релей довёл цикл claim→publish→mark.
    assert all(published for *_, published in _tenant_outbox(owner, domain.tenant_id))

    # Пролёт «вход индекса»: фрагмент письма в корпусе store (проба фазы 2).
    corpus = _corpus_rows(owner, domain.tenant_id)
    letter_spans = [row for row in corpus if row[1] == interaction_id]
    assert letter_spans, (
        f"корпус store не несёт ни одного фрагмента письма: {corpus!r} — "
        "пересборка собрала бы индекс БЕЗ письма, и ASK не смог бы его цитировать"
    )
    assert all(row[2] == client_id for row in letter_spans)
    assert any(FACT_MARKER in str(row[3]) for row in letter_spans), letter_spans


# ---------------------------------------------------------------------------
# Узел 2 (критерий 1 с LLM): ASK отвечает по письму со ссылкой на его фрагмент
# ---------------------------------------------------------------------------


async def test_ask_cites_the_letter(
    client: Any,
    domain: Contour,
    dovecot_imap: DovecotImap,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
    app_role_url: str,
    worker_url: str,
    llm_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вопрос о фактуре письма — поток с ``done``, источник ведёт на фрагмент.

    Продуктовая поверхность целиком: HTTP → право → воркер → retrieval →
    модель → поток. Скип-дисциплина — ровно та же, что у ASK-узлов фазы 2:
    фикстуры ``worker_url``/``llm_url`` пропускают узел с причиной, если контур
    не поднят. Ingest идёт в отдельном потоке (``corecrm ingest --once``
    запускает собственный event loop, и изнутри асинхронного узла его можно
    звать только так).
    """
    client_id, _ = test_mail_ingest._seed_identity(owner, domain)
    test_mail_ingest._append_all(dovecot_imap, mailbox_user, (FACT_LETTER,))
    try:
        await asyncio.to_thread(
            test_mail_ingest._ingest_pass, app_role_url, domain, dovecot_imap, mailbox_user
        )
    except AssertionError:
        # Режим «контур поднят»: живая база несёт ящик сида с координатами
        # ВНУТРИ compose-сети (dovecot:31143) и секретом из /run/secrets — с
        # хоста они недостижимы, и код возврата прохода честно ненулевой.
        # Предмет узла — ASK по письму, а не код возврата CLI (его держит
        # узел 1 в изолированном режиме); зачёт прохода — по постусловию ниже:
        # письмо фактуры стало провенансом. Не дошло — узел красный всё равно.
        pass

    interaction = owner.execute(
        "select interaction_id from app.mail_message where tenant_id = %s and external_key = %s",
        (domain.tenant_id, "supply-77k@example.test"),
    ).fetchone()
    assert interaction is not None and interaction[0] is not None, (
        "проход ingest не довёл письмо фактуры до провенанса"
    )
    interaction_id = UUID(str(interaction[0]))

    monkeypatch.setenv("CORECRM_WORKER_URL", worker_url)
    get_settings.cache_clear()
    try:
        # Админ, а не менеджер: клиент узла заведён ``test_bus.seed_client`` с
        # ответственным-администратором, а видимость — дерево подчинения
        # (0005): менеджер чужую карточку не видит, и вопрос о ней дал бы
        # объявленный отказ вместо ответа.
        await login(client, domain.admin)
        response = await client.post(
            "/api/ask",
            json={"client_id": str(client_id), "question": ASK_QUESTION},
            timeout=600.0,
        )
        assert response.status_code == 200, response.text

        import json as _json

        events = [
            _json.loads(line[len("data:") :].strip())
            for line in response.text.splitlines()
            if line.startswith("data:") and line[len("data:") :].strip()
        ]
        kinds = [event["event"] for event in events]
        assert kinds[-1] == "done", f"поток не закончился терминатором: {events}"
        assert "token" in kinds, f"ни одного куска ответа: {kinds}"
        assert "sources" in kinds, f"события источников нет: {kinds}"

        sources = next(event for event in events if event["event"] == "sources")
        cited = {str(item["span_id"]) for item in sources["sources"]}
        assert cited, "список источников пуст при непустом корпусе"

        # Резолв маркера: хотя бы один источник — фрагмент ЭТОГО письма, и его
        # цитата несёт фактуру вопроса.
        letter_span_rows = owner.execute(
            "select id, quote from public.content_span"
            " where tenant_id = %s and source_id = %s and chunker_version = %s",
            (domain.tenant_id, interaction_id, ACTIVE_CHUNKER_VERSION),
        ).fetchall()
        letter_spans = {str(row[0]): str(row[1]) for row in letter_span_rows}
        hit = cited & set(letter_spans)
        assert hit, (
            f"источники {cited} не ведут на фрагменты письма {set(letter_spans)}: "
            "ссылка ASK указывает не на это письмо"
        )
        assert any(FACT_MARKER in letter_spans[span] for span in hit), hit
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Узел 3 (критерий 2 сквозным путём): полный ресинк не даёт лавины и дублей
# ---------------------------------------------------------------------------


def test_resync_storm_is_idempotent(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
    nats_js: str,
    clean_outbox: None,
) -> None:
    """Смена UIDVALIDITY → полный повторный ingest: счётчики и корпус прежние.

    Три пролёта одной монетой:

    * шторм трёх событий одного клиента схлопывается в ОДНУ пересборку (дедуп
      пар батча консюмера — T-03-08-02, здесь сквозным путём);
    * повторная публикация тех же строк (имитация краша между publish и mark —
      владелец снимает пометку, полный второй проход) не добавляет сообщений:
      серверный дедуп по ``Nats-Msg-Id`` держит и на сквозном маршруте;
    * ресинк ящика не порождает НИ новых строк БД, НИ новых событий: цепочка
      встаёт на конфликте провенанса до спанов, ленты и outbox — «повторная
      лавина с дублями в индексе» невозможна по построению, и это наблюдаемо.
    """
    client_id, _ = test_mail_ingest._seed_identity(owner, domain)
    test_mail_ingest._append_all(dovecot_imap, mailbox_user, STORM_CORPUS)
    test_mail_ingest._ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    before = test_mail_ingest._counts(owner, domain.tenant_id)
    assert before["app.mail_message"] == len(STORM_CORPUS), before
    corpus_before = _corpus_rows(owner, domain.tenant_id)
    assert corpus_before, "корпус пуст после ingest — узел был бы вакуумным"
    outbox_before = _tenant_outbox(owner, domain.tenant_id)
    assert len(outbox_before) == len(STORM_CORPUS)

    events_module = _load_worker_events()
    durable = f"mailgate-{uuid.uuid4().hex[:8]}"

    async def _scenario() -> list[tuple[str, str]]:
        nc = await nats.connect(nats_js)
        try:
            js = nc.jetstream()
            await nats_relay.ensure_stream(js)
            await js.purge_stream(nats_relay.STREAM_NAME)

            conn: AsyncConnection[TupleRow] = await AsyncConnection.connect(
                app_role_url, autocommit=True
            )
            try:
                assert await nats_relay.relay_pass(conn, js, batch=50) == len(STORM_CORPUS)
                # Краш между publish и mark: владелец возвращает строкам
                # состояние «не отмечено», второй ПОЛНЫЙ проход публикует
                # повторно — сервер обязан погасить каждый дубль.
                owner.execute(
                    "update app.outbox set published_at = null where tenant_id = %s",
                    (domain.tenant_id,),
                )
                assert await nats_relay.relay_pass(conn, js, batch=50) == len(STORM_CORPUS)
            finally:
                await conn.close()

            info = await js.stream_info(nats_relay.STREAM_NAME)
            assert info.state.messages == len(STORM_CORPUS), (
                f"дедуп не сработал: в стриме {info.state.messages} сообщений"
            )

            calls: list[tuple[str, str]] = []
            done = asyncio.Event()

            async def _rebuild(tenant: str, rebuilt_client: str) -> None:
                calls.append((tenant, rebuilt_client))
                done.set()

            task: asyncio.Task[None] = asyncio.create_task(
                events_module.consume_events(nats_js, durable=durable, rebuild=_rebuild)
            )
            try:
                await asyncio.wait_for(done.wait(), timeout=SCENARIO_TIMEOUT)
                await _consumer_settled(js, durable)
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            return calls
        finally:
            await nc.close()

    calls = _run(_scenario())
    assert calls == [(str(domain.tenant_id), str(client_id))], (
        f"шторм трёх событий одного клиента дал не одну пересборку: {calls}"
    )

    # Полный ресинк: курсор сброшен, всё перечитано — и НИЧЕГО не изменилось.
    dovecot_imap.bump_uidvalidity(mailbox_user)
    test_mail_ingest._ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    assert test_mail_ingest._counts(owner, domain.tenant_id) == before, (
        "ресинк изменил счётчики: дубль или потеря"
    )
    assert _corpus_rows(owner, domain.tenant_id) == corpus_before, (
        "ресинк изменил корпус store: дубль в индексе"
    )
    after = _tenant_outbox(owner, domain.tenant_id)
    assert len(after) == len(outbox_before), "ресинк породил повторную лавину событий"
    assert all(published for *_, published in after)


# ---------------------------------------------------------------------------
# Узел 4 (критерий 5 сквозным путём): шум не доезжает ни до ленты, ни до ASK
# ---------------------------------------------------------------------------


def test_noise_never_reaches_ask_corpus(
    dovecot_imap: DovecotImap,
    app_role_url: str,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    mailbox_user: str,
    clean_outbox: None,
) -> None:
    """Автоответчик той же фактуры: провенанс есть, ленты/корпуса/события нет.

    Правило шума кладётся в ``app.noise_rule`` — тем же видом, что дефолтный
    набор тенанта (сид 03-07), но своим id: детерминированный uuid5 дефолта
    един на все тенанты, а первичный ключ таблицы глобален, и в режиме «контур
    поднят» строка сидового тенанта уже занимает его.
    """
    # Identity заводится и здесь: шум обязан победить ДАЖЕ привязываемое письмо.
    test_mail_ingest._seed_identity(owner, domain)

    default = next(rule for rule in DEFAULT_NOISE_RULES if rule.header_name == "auto-submitted")
    owner.execute(
        "insert into app.noise_rule (id, tenant_id, rule_kind, header_name, match_kind, value)"
        " values (%s, %s, %s, %s, %s, %s)",
        (
            uuid.uuid4(),
            domain.tenant_id,
            default.rule_kind,
            default.header_name,
            default.match_kind,
            default.value,
        ),
    )

    test_mail_ingest._append_all(dovecot_imap, mailbox_user, (_noise_letter(),))
    test_mail_ingest._ingest_pass(app_role_url, domain, dovecot_imap, mailbox_user)

    # Провенанс сохранён и классифицирован шумом — переклассификация возможна.
    stored = owner.execute(
        "select classification from app.mail_message where tenant_id = %s",
        (domain.tenant_id,),
    ).fetchall()
    assert stored == [("noise",)], stored

    # В ленте клиента строки НЕТ (критерий 5 буквально).
    assert test_bus.count(owner, "public.interaction", domain.tenant_id) == 0
    assert test_bus.count(owner, "public.history_event", domain.tenant_id) == 0

    # В корпусе store фрагмента НЕТ — ни по предикату корпуса, ни по фактуре.
    assert _corpus_rows(owner, domain.tenant_id) == []
    marker = owner.execute(
        "select count(*) from public.content_span where tenant_id = %s and text like %s",
        (domain.tenant_id, f"%{FACT_MARKER}%"),
    ).fetchone()
    assert marker is not None and int(marker[0]) == 0

    # И события индексации нет: шуму нечего пересобирать.
    assert _tenant_outbox(owner, domain.tenant_id) == []
