"""``POST /api/ask``: поток, объявленная недоступность и отмена, доходящая до модели.

Три группы узлов, и они требуют РАЗНОГО контура — поэтому разделены явно:

1. **Без воркера и без модели.** Объявленная недоступность (``D-55``), пустая
   история (``D-48``), гигиена тела ошибки (``T-02-15-06``), единственность места
   ``httpx``. Это самая несущая группа: она про то, что CRM работает БЕЗ модели,
   и поднимать модель ради неё было бы противоречием.
2. **С поднятым воркером и моделью.** Настоящий поток: стадии, источники,
   ``done``; TTFT на ходах 1–5 (``D-46``); отмена, освобождающая слот
   (``D-49``).
3. **Ни то, ни другое** — узел про место ``httpx`` читает дерево.

Пропуск честный и с причиной: ``worker_url``/``llm_url`` из
``tests/integration/conftest.py`` печатают, чего не хватает и как это поднять.
Молчаливый skip запрещён каноном («тихих заглушек нет»), и узел, пропущенный
молча, в отчёте неотличим от пройденного.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import httpx
import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from psycopg.rows import TupleRow

from corecrm.adapters.worker_client import WorkerUnavailable, worker_stream
from corecrm.api import ask as ask_api
from corecrm.api.app import create_app
from corecrm.api.ask import ASK_QUESTION_MAX_LENGTH
from corecrm.api.auth import reset_login_throttle
from corecrm.app.ask import store
from corecrm.app.ask.events import ASK_ERROR_TEXT
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.settings import get_settings
from tests.conftest import APP_ROLE, set_role_password
from tests.integration import test_auth, test_bus, test_contour_journal

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Корень пакета продукта — по нему идёт проверка единственности ``httpx``.
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "corecrm"

#: Версия нарезки, которой АКТИВНОЙ не бывает.
#:
#: Выводится ИЗ активной, а не пишется литералом: литерал «seed-1» однажды
#: совпал бы с активной строкой, и узел «записи есть, спанов активной версии
#: нет» стал бы узлом «записи есть, спаны есть» — то есть зелёным на дефекте.
#: Неравенство утверждается тут же, рядом с объявлением.
STALE_CHUNKER_VERSION: Final = f"before-{ACTIVE_CHUNKER_VERSION}"
assert STALE_CHUNKER_VERSION != ACTIVE_CHUNKER_VERSION


@pytest.fixture(scope="session")
def app_role_url(migrated_db: str) -> str:
    """DSN прикладной роли с ЗАДАННЫМ снаружи паролем, если он задан.

    **Это не копия фикстуры ``test_auth``, а починка известного ограничения
    харнесса.** Оригинал ставит роли ``corecrm_app`` СЛУЧАЙНЫЙ пароль на каждую
    сессию — и это правильно, пока к кластеру ходит только сам сьют. Но узлы
    ниже требуют ПОДНЯТОГО воркера, а он отдельный процесс в контейнере с
    фиксированным DSN: случайный пароль отрезает его от базы посреди прогона, и
    ручки начинают отвечать 500. Ограничение записано трижды — в
    ``02-RESEARCH.md § Runtime State Inventory`` и в SUMMARY планов 02-12,
    02-13, 02-14, — и каждый раз стоило разбора «дефект ручки или дефект
    харнесса».

    Здесь оно закрыто на своём месте: пароль берётся из ``CORECRM_APP_PASSWORD``
    (та же переменная, что в ``.env.example`` и в ``deploy/entrypoint.sh``), и
    поднявший контур задаёт его обеим сторонам. Не задан — поведение прежнее,
    случайное: узлы контура всё равно пропускаются без ``CORECRM_WORKER_URL``.
    """
    password = os.environ.get("CORECRM_APP_PASSWORD", "").strip() or f"ask{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    return test_auth.with_credentials(migrated_db, APP_ROLE, password)


@dataclass(frozen=True, slots=True)
class Card:
    """Карточка с одним письмом и одним фрагментом активной версии."""

    client_id: uuid.UUID
    span_id: uuid.UUID
    quote: str


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _card(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    responsible: Person,
    mark: str,
    *,
    chunker_version: str = ACTIVE_CHUNKER_VERSION,
) -> Card:
    """Карточка с корпусом АКТИВНОЙ версии нарезки.

    Версия важна: индексатор читает ``content_span`` строго
    ``where chunker_version = :active`` (план ``02-13``), и спан версии сида в
    store не попал бы вовсе — узел был бы зелёным на пустом корпусе.

    ``chunker_version`` параметризован ровно затем, чтобы воспроизвести
    состояние ``D-05``: после бампа активной версии новые спаны кладутся РЯДОМ
    со старыми, то есть до прогона писателя у клиента есть записи ленты и нет
    ни одного спана активной версии. Отдельной фикстуры-двойника для этого не
    заводится: разошедшись с ``_card`` в чём-нибудь ещё, она проверяла бы уже
    другую карточку.
    """
    client_id = uuid.uuid4()
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, f"ООО «{mark}»", mark, responsible.user_id),
    )

    source_id = uuid.uuid4()
    occurred_at = datetime.now(UTC) - timedelta(days=30)
    body = f"Приёмку по договору {mark} закрываем до тридцатого апреля."
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (source_id, contour.tenant_id, client_id, occurred_at, f"Сроки {mark}", body),
    )
    conn.execute(
        "insert into public.history_event"
        " (id, tenant_id, client_id, occurred_at, source_kind, source_id, actor_kind,"
        "  record_class, title, body)"
        " values (%s, %s, %s, %s, 'interaction', %s, 'system', 'observed', %s, %s)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            client_id,
            occurred_at,
            source_id,
            f"Сроки {mark}",
            body,
        ),
    )

    span_id = uuid.uuid4()
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, char_from, char_to, quote, text)"
        " values (%s, %s, 'email', %s, 0, %s, %s, 'observed', 0, %s, %s, %s)",
        (
            span_id,
            contour.tenant_id,
            source_id,
            chunker_version,
            client_id,
            len(body),
            body,
            body,
        ),
    )
    return Card(client_id=client_id, span_id=span_id, quote=body)


@pytest.fixture
def mine(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка менеджера — та, о которой он спрашивает."""
    return _card(owner, domain, domain.manager, "Своя")


@pytest.fixture
def empty(owner: psycopg.Connection[TupleRow], domain: Contour) -> uuid.UUID:
    """Карточка менеджера БЕЗ единой записи и БЕЗ фрагментов (``D-48``)."""
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, domain.tenant_id, "ООО «Пустая»", "Пустая", domain.manager.user_id),
    )
    return client_id


@pytest.fixture
def unindexed(owner: psycopg.Connection[TupleRow], domain: Contour) -> Card:
    """Карточка С записями ленты и БЕЗ спанов активной версии (``WR-04``).

    Достижимое состояние, а не выдуманное: ``D-05`` кладёт спаны новой версии
    РЯДОМ со старыми, поэтому после бампа ``ACTIVE_CHUNKER_VERSION`` и до
    прогона писателя так выглядит КАЖДЫЙ клиент контура. Тем же состоянием
    оборачиваются письмо, чьё чистое тело пусто, и корпус до первой сборки.
    """
    return _card(
        owner, domain, domain.manager, "Ненарезанная", chunker_version=STALE_CHUNKER_VERSION
    )


async def _events(response: httpx.Response) -> list[dict[str, object]]:
    """Разобрать рамки SSE в объекты событий.

    Читается поле ``data``, потому что тип события лежит ВНУТРИ него: рамка SSE
    его не дублирует намеренно (у типа один источник — дискриминатор
    ``AskEvent``).
    """
    parsed: list[dict[str, object]] = []
    for line in response.text.splitlines():
        if line.startswith("data:"):
            payload = line[len("data:") :].strip()
            if payload:
                parsed.append(json.loads(payload))
    return parsed


# ---------------------------------------------------------------------------
# Группа 1: контур БЕЗ воркера — CRM работает, ASK объявлен недоступным
# ---------------------------------------------------------------------------


async def test_without_a_worker_the_answer_is_a_declared_state_and_not_a_five_hundred(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-55``. Модели нет ⇒ поток с объявленным состоянием, а не пятисотка.

    Фаза 1 работала без модели; потерять её из-за LLM было бы регрессом.
    Проверяется КОД ответа (200 — поток открылся) и СОБЫТИЕ внутри: панель
    обязана показать объявленное состояние, а не «что-то пошло не так».
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", "")
    get_settings.cache_clear()

    await login(client, domain.manager)
    response = await client.post(
        "/api/ask", json={"client_id": str(mine.client_id), "question": "Когда приёмка?"}
    )

    assert response.status_code == 200, response.text
    events = await _events(response)
    assert [event["event"] for event in events] == ["stage", "error"]
    assert events[-1]["reason"] == "model-unavailable"
    assert events[-1]["detail"] == ASK_ERROR_TEXT["model-unavailable"]

    get_settings.cache_clear()


async def test_the_rest_of_the_crm_keeps_working_while_ask_is_unavailable(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-55``, вторая половина: недоступен ASK, а не контур.

    Без неё «объявленная недоступность» была бы выполнена и приложением,
    которое не отвечает вообще ни на что.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", "")
    get_settings.cache_clear()

    await login(client, domain.manager)
    assert (await client.get("/api/clients")).status_code == 200
    assert (await client.get(f"/api/clients/{mine.client_id}")).status_code == 200
    assert (await client.get(f"/api/clients/{mine.client_id}/history")).status_code == 200
    assert (await client.get("/api/search", params={"q": "приёмка"})).status_code == 200

    get_settings.cache_clear()


async def test_a_client_without_history_does_not_reach_the_model_at_all(
    client: AsyncClient, domain: Contour, empty: uuid.UUID
) -> None:
    """``D-48``. Пустой корпус известен ДО вызова — слот не тратится.

    Отдельное состояние, а не отказ: «в архиве ничего нет» и «я искал и не
    нашёл» — разные ответы, и второй ``ASK-05`` считает в метриках, а первый
    считать не должен.
    """
    await login(client, domain.manager)
    response = await client.post(
        "/api/ask", json={"client_id": str(empty), "question": "Когда приёмка?"}
    )

    assert response.status_code == 200, response.text
    events = await _events(response)
    assert [event["event"] for event in events] == ["stage", "error"]
    assert events[-1]["reason"] == "empty-history"


async def test_records_without_active_spans_are_not_an_empty_archive(
    client: AsyncClient, domain: Contour, unindexed: Card
) -> None:
    """``WR-04``. «Архива нет» и «архив не нарезан» — РАЗНЫЕ утверждения.

    Панель судит о корпусе по числу событий ленты
    (``count(*) from public.history_event``), сервер — по наличию спанов
    АКТИВНОЙ версии. Числа разные, и там, где они расходятся, прежний код
    говорил человеку «в архиве нет ни одной записи» — при 1 248 событиях в
    строке охвата на том же экране. Это утверждение ОБ АРХИВЕ, и оно было
    ложным: сервер проверял индекс, а сообщал про архив.

    Утверждается и причина, и текст: причина без своего текста показала бы ту
    же неправду другим кодом.
    """
    await login(client, domain.manager)
    response = await client.post(
        "/api/ask",
        json={"client_id": str(unindexed.client_id), "question": "Когда приёмка?"},
    )

    assert response.status_code == 200, response.text
    events = await _events(response)
    assert [event["event"] for event in events] == ["stage", "error"]
    assert events[-1]["reason"] == "not-indexed", (
        "клиент с записями и без спанов активной версии получил утверждение об "
        f"архиве: {events[-1]}"
    )
    assert events[-1]["detail"] == ASK_ERROR_TEXT["not-indexed"]
    assert events[-1]["detail"] != ASK_ERROR_TEXT["empty-history"]


async def test_neither_refusal_state_spends_the_slot_or_opens_a_dialogue(
    client: AsyncClient,
    domain: Contour,
    empty: uuid.UUID,
    unindexed: Card,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Оба отказных состояния решаются ДО воркера; готовый корпус — нет.

    **Воркер здесь объявлен и заведомо недоступен, и это и есть измерительный
    прибор.** Дойди вопрос до него — приехало бы ``model-unavailable``; значит
    «модель не зовётся» проверяется наблюдением, а не намерением. Третья
    карточка (корпус активной версии) — обратная половина: без неё «не зовётся»
    было бы выполнено и обработчиком, который не зовёт модель никогда.

    Вторая половина каждого случая — ``app.ask_session``: отказ до вызова не
    заводит диалога вовсе, а путь с корпусом заводит. Считает ВЛАДЕЛЕЦ, то есть
    мимо RLS: «ноль строк под ролью приложения» было бы выполнено и политикой,
    которая просто прячет строку от автора.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", "http://worker-does-not-exist.invalid:8090")
    get_settings.cache_clear()

    await login(client, domain.manager)

    async def reason_of(client_id: uuid.UUID) -> str:
        response = await client.post(
            "/api/ask", json={"client_id": str(client_id), "question": "Когда приёмка?"}
        )
        assert response.status_code == 200, response.text
        events = await _events(response)
        return str(events[-1]["reason"])

    def dialogues(client_id: uuid.UUID) -> int:
        row = owner.execute(
            "select count(*) from app.ask_session where client_id = %s", (client_id,)
        ).fetchone()
        assert row is not None
        return int(row[0])

    assert await reason_of(empty) == "empty-history"
    assert await reason_of(unindexed.client_id) == "not-indexed"
    assert await reason_of(mine.client_id) == "model-unavailable"

    assert dialogues(empty) == 0, "пустой корпус завёл диалог: отказ случился после вызова"
    assert dialogues(unindexed.client_id) == 0, (
        "ненарезанный корпус завёл диалог: отказ случился после вызова"
    )
    assert dialogues(mine.client_id) == 1, (
        "корпус активной версии не дошёл до воркера — узел проверял бы отказ, "
        "а не различие состояний"
    )

    get_settings.cache_clear()


async def test_the_error_body_leaks_neither_tables_nor_paths_nor_addresses(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``T-02-15-06``. Тело ошибки — то же правило, что охраняет ответ о версии.

    Адрес воркера здесь заведомо нерабочий: ``httpx`` кладёт его в текст любой
    сетевой ошибки, и если бы наружу уезжал ``str(exception)``, узел бы это
    поймал.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", "http://worker-does-not-exist.invalid:8090")
    get_settings.cache_clear()

    await login(client, domain.manager)
    response = await client.post(
        "/api/ask", json={"client_id": str(mine.client_id), "question": "Когда приёмка?"}
    )
    body = response.text

    for secret in (
        "worker-does-not-exist",
        "8090",
        "postgresql://",
        "psycopg",
        "app.ask_session",
        "public.content_span",
        "corecrm_app",
        "Traceback",
        "/models",
    ):
        assert secret not in body, f"в теле потока нашлось {secret!r}: {body[:400]}"

    events = await _events(response)
    assert events[-1]["event"] == "error"
    assert events[-1]["reason"] == "model-unavailable"

    get_settings.cache_clear()


async def test_asking_requires_the_same_right_as_reading_the_card(
    client: AsyncClient, domain: Contour, mine: Card, owner: psycopg.Connection[TupleRow]
) -> None:
    """Право — то же ``client:read``; отказ отдаёт ``FORBIDDEN_DETAIL``.

    Роль лишается права прямо здесь: отдельной роли «без чтения» в контуре нет,
    а узел, проверяющий отказ на роли, у которой право есть, был бы вакуумным.
    """
    owner.execute(
        "delete from app.role_capability"
        " where tenant_id = %s and capability = 'client:read'"
        "   and role_id = (select role_id from app.app_user where id = %s)",
        (domain.tenant_id, domain.manager.user_id),
    )

    await login(client, domain.manager)
    response = await client.post(
        "/api/ask", json={"client_id": str(mine.client_id), "question": "Когда приёмка?"}
    )

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "Недостаточно прав"


def test_httpx_lives_in_exactly_the_six_declared_clients() -> None:
    """Контракт 2 ``import-linter`` плюс grep: ``httpx`` легален в ШЕСТИ местах.

    Контракт запрещает драйвер слоям ``app`` и ``domain``, но ничего не говорит
    про то, чтобы клиент воркера не расползся по ``api`` и ``adapters``.
    Расползётся он естественно — «тут же просто один запрос», — и вместе с ним
    расползётся право уйти в сеть из процесса, который держит переписку.

    **Второе имя приехало планом 05-13 и имеет свою причину**, а не «тоже надо
    в сеть»: у канала агента другой таймаут (600 с против 300 у вопроса
    человека), другой класс отказа и другой потребитель. Слить их в один клиент
    значило бы дать вопросу человека таймаут хода агента.

    **Третье имя приехало планом 07-02, и оно приехало КРАСНЫМ УЗЛОМ.** Именно
    так закрытый список и обязан расти: не молча, а падением, которое кто-то
    пришёл и осознанно поправил, назвав причину. Причина здесь третья по счёту
    и своя: у канала мессенджера чужая платформа на другом конце, свой контракт
    ответа (``{"ok": …}``) и свой словарь отказов (``platform_rejected`` против
    ``channel_unreachable``). Слить его с каналом к воркеру значило бы дать
    вопросу человека разбор чужого протокола.

    **Четвёртое имя приехало планом 08-04, и тоже КРАСНЫМ УЗЛОМ** — вторым по
    счёту, потому что тот же список утверждает и узел полосы агента. Причина
    арифметическая: разбор документа стоит в очереди к модели НИЖЕ и вопроса
    человека, и хода агента, поэтому его клиент ждёт 660 с против 600 у хода и
    300 у ASK. Слить его с каналом агента значило бы оборвать первый же
    документ, вставший за живым ходом, — по причине, не имеющей к нему
    отношения.

    **Пятое имя приехало планом 09-09, и приехало КРАСНЫМ ОДНОВРЕМЕННО В ОБОИХ
    СПИСКАХ** — правка первого второго не задевает, поэтому обе сделаны ОДНИМ
    коммитом. Причина пятая по счёту и снова своя: канал расшифровки звонка
    ждёт 2320 с против 660 у разбора, потому что его класс очереди ``stt``
    стоит ПОСЛЕДНИМ по рангу и ждёт чужую работу целиком, а собственная его
    работа меряется минутами (103.9 с слота на эталонный звонок, замер 09-03),
    а не десятками секунд. Слить его с разбором значило бы оборвать первый же
    длинный звонок по чужому потолку.

    **Шестое имя приехало планом 12.1-14, и тоже КРАСНЫМ В ОБОИХ СПИСКАХ ОДНИМ
    КОММИТОМ.** Причина шестая и снова своя — протокольная, а не арифметическая:
    команды АТС продукт шлёт кадром ``RESTRequest`` того же сокета событий, а
    двоичное тело так не отдаётся — настоящий Asterisk 22.9.0 ответил на
    ``GET recordings/stored/{name}/file`` сокетом ``406 Not Acceptable. Use HTTP
    GET`` (спайк ``12.1-11``). Байты записи разговора едут HTTP-адаптером
    ``adapters/ari_http.py`` на тех же адресе и учётке. Слить его с каналами к
    воркеру значило бы дать байтам чужой АТС клиента, у которого другой адрес,
    другая учётка и другой словарь отказов (404 — «ещё не перенесена», а не отказ).

    Список от этого не перестал быть закрытым: СЕДЬМОЕ вхождение обязано краснеть.
    """
    importing = sorted(
        str(path.relative_to(SOURCE_ROOT)).replace("\\", "/")
        for path in SOURCE_ROOT.rglob("*.py")
        if re.search(r"^\s*(import|from)\s+httpx\b", path.read_text("utf-8"), re.MULTILINE)
    )
    assert importing == [
        "adapters/agent_worker.py",
        "adapters/ari_http.py",
        "adapters/document_worker.py",
        "adapters/stt_worker.py",
        "adapters/telegram_client.py",
        "adapters/worker_client.py",
    ], f"httpx импортируется не только шестью объявленными клиентами: {importing}"


def test_the_dialogue_never_reaches_the_shared_feed(
    owner: psycopg.Connection[TupleRow], domain: Contour
) -> None:
    """``D-45``. Вопрос и ответ в ``history_event`` не попадают.

    Утверждение о КОДЕ, а не о прогоне: узел, проверяющий «после вопроса в ленте
    не прибавилось», зелен и тогда, когда вопрос вообще не дошёл. Здесь
    проверяется, что писателя нет — ни один модуль диалога не пишет в ленту.
    """
    for name in ("api/ask.py", "app/ask/store.py", "app/ask/session.py"):
        source = (SOURCE_ROOT / name).read_text("utf-8")
        assert "insert into public.history_event" not in source, (
            f"{name} пишет в сквозную ленту клиента: диалог перестал быть личным "
            "черновиком (D-45 согласован с D-44)"
        )


# ---------------------------------------------------------------------------
# Группа 1б: двойник воркера на НАСТОЯЩЕМ сокете — обрыв против отсутствия
# ---------------------------------------------------------------------------
#
# **Почему двойник настоящий, а не мок.** Узлы ниже утверждают разницу между
# двумя отказами, которая существует только на уровне транспорта: «соединение не
# состоялось» против «соединение оборвалось ПОСЛЕ первого байта тела». Объект-
# заглушка воспроизвести второе не может — он не владеет сокетом.
#
# Урок оплачен фазой дважды и записан обоими планами: `httpx.ASGITransport`
# (план 02-15) не отдаёт тело до завершения ответа, поэтому «оборвать поток
# посреди генерации» через него физически невозможно; `route.fulfill` браузерного
# мока (план 02-16) закрывает ответ сразу, поэтому «поток без терминатора» через
# него неотличим от законченного. Оба узла проверяли не то, что обещали.
#
# Здесь двойник — `asyncio.start_server`: он отвечает валидными заголовками,
# отдаёт кадры NDJSON и рвёт тело на середине, то есть порождает ровно
# `RemoteProtocolError` после первого байта. Второй сценарий (порт закрыт)
# получается тем же способом, но без сервера.
#
# **Тело ответа при этом по-прежнему буферизуется `ASGITransport`'ом**, и это
# здесь не мешает: предмет узлов — СОСТАВ событий потока, а не время их прихода.
# Замеры времени и отмены живут в группе 2, где ходят настоящим сокетом.

#: Что двойник отвечает клиенту. Пишет в сокет сам — см. врезку выше.
Reply = Callable[[asyncio.StreamWriter], Awaitable[None]]

#: Два кадра, которые двойник успевает отдать до обрыва. Строки те же, что шлёт
#: настоящий воркер: разбирает их продуктовый `corecrm.api.ask._decode`, второго
#: разборщика в узле нет.
_FRAMES: Final = (
    '{"event":"stage","stage":"generation"}',
    '{"event":"token","text":"Приёмку закрываем до тридцатого"}',
)

#: Кусок ответа, который обязан остаться на экране после обрыва (`D-50`).
_PARTIAL_ANSWER: Final = "Приёмку закрываем до тридцатого"


class FakeWorker:
    """Воркер-двойник на настоящем TCP-сокете.

    ``live`` — сколько соединений к нему открыто ПРЯМО СЕЙЧАС, и считает их сам
    сервер. Проверять «поток закрыт» по внутренностям ``httpx`` значило бы
    проверять реализацию вместо свойства: незакрытое соединение к воркеру
    держит единственный слот модели (``D-49``), и знает об этом тот конец
    провода, а не наш.
    """

    __slots__ = ("live", "url")

    def __init__(self) -> None:
        self.url = ""
        self.live = 0


async def _read_request(reader: asyncio.StreamReader) -> None:
    """Дочитать запрос целиком: заголовки и тело по ``Content-Length``.

    Без этого двойник отвечал бы, не забрав тело, и клиент получил бы отказ
    записи вместо ответа — то есть узел мерил бы поломку двойника.
    """
    head = await reader.readuntil(b"\r\n\r\n")
    length = 0
    for line in head.decode("latin-1").split("\r\n"):
        name, _, value = line.partition(":")
        if name.strip().lower() == "content-length":
            length = int(value.strip())
    if length:
        await reader.readexactly(length)


@asynccontextmanager
async def _fake_worker(reply: Reply) -> AsyncIterator[FakeWorker]:
    """Поднять двойника на свободном порту и погасить его на выходе."""
    worker = FakeWorker()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        worker.live += 1
        try:
            await _read_request(reader)
            await reply(writer)
            # Дочитать до EOF: пока клиент держит соединение, обработчик жив, и
            # `live` остаётся ненулевым. Это и есть наблюдение «соединение не
            # закрыто» — со стороны того, кто про это знает.
            await reader.read()
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            worker.live -= 1
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    worker.url = f"http://127.0.0.1:{int(server.sockets[0].getsockname()[1])}"
    try:
        yield worker
    finally:
        server.close()
        # Ждём, но недолго: `wait_closed` с 3.12 ждёт и живых обработчиков, и
        # зависший двойник превратил бы падение узла в зависший прогон.
        with suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), 5.0)


async def _two_frames_then_a_broken_wire(writer: asyncio.StreamWriter) -> None:
    """Валидные заголовки, два кадра — и обрыв на середине тела.

    Тело объявлено ``chunked``, а завершающий нулевой кусок НЕ дописывается:
    именно так ``httpx`` получает ``RemoteProtocolError`` ПОСЛЕ первого байта, а
    не «сервер не поднялся». ``write_eof`` вместо ``close``: половинное закрытие
    оставляет двойнику право дочитать, то есть увидеть, ушёл ли клиент.
    """
    writer.write(
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/x-ndjson\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"\r\n"
    )
    for frame in _FRAMES:
        chunk = (frame + "\n").encode("utf-8")
        writer.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
    await writer.drain()
    writer.write_eof()


async def _a_refusal_with_a_machine_name(writer: asyncio.StreamWriter) -> None:
    """Отказ кодом ≥ 400 с машинным именем состояния и чужим текстом рядом.

    ``detail`` намеренно называет переменную окружения и путь: узел обязан
    увидеть, что наружу уехало короткое ``status``, а не то, что писал воркер.
    """
    body = json.dumps(
        {"status": "no-model", "detail": "CORECRM_LLM_URL не задан, /models пуст"},
        ensure_ascii=False,
    ).encode("utf-8")
    writer.write(
        b"HTTP/1.1 503 Service Unavailable\r\n"
        b"Content-Type: application/json\r\n"
        b"Content-Length: %d\r\n"
        b"\r\n" % len(body)
    )
    writer.write(body)
    await writer.drain()


def _closed_port() -> int:
    """Порт, на котором заведомо никто не слушает."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def _settled(worker: FakeWorker, *, seconds: float = 5.0) -> int:
    """Сколько соединений к двойнику осталось. Ждём, но недолго."""
    deadline = time.monotonic() + seconds
    while worker.live and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    return worker.live


async def _ask(client: AsyncClient, card: Card) -> httpx.Response:
    """Один вопрос продуктовым путём. Форма одна на все узлы группы."""
    return await client.post(
        "/api/ask",
        json={"client_id": str(card.client_id), "question": "Когда приёмка?"},
        timeout=60.0,
    )


async def test_a_break_after_the_first_frames_is_a_broken_answer_and_not_an_absent_service(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-50``. Обрыв ПОСЛЕ первого байта — это обрыв ОТВЕТА, а не отсутствие сервиса.

    Разница не стилистическая, и она видна человеку. Событие
    ``error{model-unavailable}`` панель разбирает состоянием 10: частичный ответ
    ИСЧЕЗАЕТ с экрана, а человеку сообщается утверждение о сервисе («модель не
    отвечает»), которого никто не проверял, — модель отвечала секунду назад.
    ``D-50`` требует состояния 9: сохранённый кусок и кнопка «Спросить заново».

    Правило исхода живёт в одном месте на обе стороны
    (``corecrm.app.ask.events.read_stream``): ``truncated`` — это конец БЕЗ
    терминатора и БЕЗ объявленной ошибки. Значит утверждать надо ровно это —
    что события ``error`` в потоке НЕТ, а кусок ответа есть.

    Заодно проверяется гигиена тела на этом пути (``T-02-15-06``): адрес
    двойника входит в текст любой сетевой ошибки ``httpx``, и уехать наружу он
    не имеет права ни на одной ветке.
    """
    async with _fake_worker(_two_frames_then_a_broken_wire) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()

        await login(client, domain.manager)
        response = await _ask(client, mine)
        assert response.status_code == 200, response.text
        body = response.text
        events = await _events(response)

    get_settings.cache_clear()

    kinds = [event["event"] for event in events]
    assert "error" not in kinds, (
        f"обрыв ответа приехал объявленным состоянием сервиса: {events}. "
        "Панель покажет состояние 10 («модель не отвечает») и сотрёт уже "
        "набранный кусок — то есть соврёт про сервис, который отвечал секунду назад"
    )
    assert "done" not in kinds, f"поток закончился терминатором, хотя тело оборвано: {kinds}"
    assert kinds == ["stage", "token"], kinds
    assert _PARTIAL_ANSWER in body, "кусок ответа не доехал до браузера — показывать нечего"

    for secret in ("127.0.0.1", "RemoteProtocolError", "Traceback", "httpx"):
        assert secret not in body, f"в теле потока нашлось {secret!r}: {body[:400]}"


async def test_a_worker_that_never_picked_up_is_still_an_absent_service(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-55``. Соединение не состоялось ⇒ ``model-unavailable``, как и было.

    Вторая половина узла выше и условие его непустоты: сузить перехват так, что
    «сервиса нет» перестало бы доезжать объявленным состоянием, значило бы
    починить одно, сломав другое. Два состояния обязаны остаться двумя.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", f"http://127.0.0.1:{_closed_port()}")
    get_settings.cache_clear()

    await login(client, domain.manager)
    response = await _ask(client, mine)

    assert response.status_code == 200, response.text
    events = await _events(response)
    assert [event["event"] for event in events] == ["error"], events
    assert events[-1]["reason"] == "model-unavailable"
    assert events[-1]["detail"] == ASK_ERROR_TEXT["model-unavailable"]

    get_settings.cache_clear()


async def test_a_worker_answering_with_a_status_keeps_the_machine_name_of_the_state(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Код ≥ 400 ⇒ ``model-unavailable``, а причина — машинное имя из тела.

    Утверждаются обе стороны границы: наружу уезжает объявленное состояние из
    закрытого словаря, а внутрь — короткий код ``status`` и НЕ ``detail``, где
    воркер называет переменные окружения и пути.
    """
    async with _fake_worker(_a_refusal_with_a_machine_name) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()

        with pytest.raises(WorkerUnavailable) as refused:
            async with worker_stream({"question": "Когда приёмка?"}):
                raise AssertionError("поток открылся при отказе воркера")

        message = str(refused.value)
        assert "503" in message and "no-model" in message, message
        for secret in ("127.0.0.1", "CORECRM_LLM_URL", "/models"):
            assert secret not in message, f"в причину уехало {secret!r}: {message}"

        await login(client, domain.manager)
        response = await _ask(client, mine)
        assert response.status_code == 200, response.text
        events = await _events(response)

    get_settings.cache_clear()

    assert [event["event"] for event in events] == ["error"], events
    assert events[-1]["reason"] == "model-unavailable"


async def test_no_connection_to_the_worker_outlives_the_answer(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``D-49``, ``T-02-22-04``. Ни на одной ветке соединение не остаётся брошенным.

    Проверяются обе: обрыв тела и отказ кодом. Считает открытые соединения сам
    двойник — брошенный поток к воркеру держит единственный слот
    ``llama-server -np 1``, и «мы вроде закрыли» тут не свидетельство.
    """
    for reply in (_two_frames_then_a_broken_wire, _a_refusal_with_a_machine_name):
        async with _fake_worker(reply) as worker:
            monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
            get_settings.cache_clear()

            await login(client, domain.manager)
            assert (await _ask(client, mine)).status_code == 200

            assert await _settled(worker) == 0, (
                f"после ответа ({reply.__name__}) к воркеру осталось открытое "
                "соединение: слот модели занят брошенной генерацией"
            )

    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Группа 1в: ввод человека — отказ поверхности, а не пятисотка
# ---------------------------------------------------------------------------
#
# `POST /api/ask` — публичная поверхность за логином, и её контракт объявлен
# OpenAPI. Проект не позволяет себе 500 на пользовательском вводе: 400 и 403 в
# остальных обработчиках выписаны поимённо. Узлы ниже держат эту границу с двух
# сторон — со стороны валидации поверхности и со стороны ограничения таблицы,
# между которыми и помещался разрыв (`WR-05`).


async def _no_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Контур без воркера: узлы группы про ВВОД, а не про модель."""
    monkeypatch.setenv("CORECRM_WORKER_URL", "")
    get_settings.cache_clear()


async def test_a_question_of_nothing_but_spaces_is_a_refusal_of_the_surface(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``WR-05``. Вопрос из одних пробелов — 422, а не 500.

    Между ``min_length=1`` без обрезки и ограничением таблицы
    ``length(btrim(question)) > 0`` помещается ровно ``"   "``: валидация
    поверхности пропускает, ``CheckViolation`` летит из ``store._APPEND``, и
    ловить её некому — ни ``except`` вокруг первой транзакции, ни глобального
    обработчика в ``api/app.py`` не заведено.

    Пятисотка здесь — не «некрасивый код»: это отказ, о причине которого
    поверхность не сказала ничего, при том что причина — во вводе, и человеку
    её сообщить можно.
    """
    await _no_worker(monkeypatch)
    await login(client, domain.manager)

    response = await client.post(
        "/api/ask", json={"client_id": str(mine.client_id), "question": "   "}
    )

    assert response.status_code == 422, (
        f"поверхность ответила {response.status_code} на ввод из пробелов: {response.text[:400]}"
    )

    get_settings.cache_clear()


async def test_a_question_reaches_the_table_already_trimmed(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая половина той же границы: до таблицы вопрос доезжает обрезанным.

    Утверждение о ДАННЫХ, а не о коде отказа: пока обрезки нет, ограничение
    ``btrim`` в таблице стоит как второй, несогласованный источник правды о том,
    что такое «пустой вопрос». Согласованность проверяется тем, что оно физически
    не может сработать.
    """
    await _no_worker(monkeypatch)
    await login(client, domain.manager)

    response = await client.post(
        "/api/ask",
        json={"client_id": str(mine.client_id), "question": "  Когда приёмка?  "},
    )
    assert response.status_code == 200, response.text

    row = owner.execute(
        "select t.question from app.ask_turn t"
        " join app.ask_session s on s.id = t.session_id"
        " where s.client_id = %s order by t.ord desc limit 1",
        (mine.client_id,),
    ).fetchone()
    assert row is not None, "ход диалога не записан — сверять нечего"
    assert row[0] == "Когда приёмка?", (
        f"в таблицу уехало {row[0]!r}: обрезка на поверхности не сделана, и "
        "ограничение length(btrim(question)) > 0 сторожит не то, что приходит"
    )

    get_settings.cache_clear()


async def test_a_question_longer_than_the_declared_ceiling_is_refused_by_the_surface(
    client: AsyncClient, domain: Contour, mine: Card, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Слишком длинный вопрос отвергается тем же кодом, что любой невалидный ввод.

    Потолок берётся ОТТУДА ЖЕ, где объявлен, а не повторяется третьим числом:
    согласие этого объявления с браузерным сверяет
    ``tests/unit/test_ask_question_limit.py``. Ровно на границе вопрос обязан
    проходить — иначе «не больше N» на экране означало бы «меньше N».
    """
    await _no_worker(monkeypatch)
    await login(client, domain.manager)

    at_the_edge = await client.post(
        "/api/ask",
        json={"client_id": str(mine.client_id), "question": "я" * ASK_QUESTION_MAX_LENGTH},
    )
    assert at_the_edge.status_code == 200, at_the_edge.text

    over = await client.post(
        "/api/ask",
        json={"client_id": str(mine.client_id), "question": "я" * (ASK_QUESTION_MAX_LENGTH + 1)},
    )
    assert over.status_code == 422, (
        f"поверхность ответила {over.status_code} на вопрос длиннее потолка "
        f"{ASK_QUESTION_MAX_LENGTH}: {over.text[:400]}"
    )

    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Группа 1г: ответ, дошедший до `done`, записан вне отмены потока (план 11-24, D-11-38)
# ---------------------------------------------------------------------------
#
# Замер `11-15`: из 18 ходов, дошедших до `ready`, ответ сохранён у трёх. После
# `done` браузер закрывает поток, `sse-starlette` отменяет область задач, и
# `await` записи в `finally` получал отмену. Узлы ниже ходят двойником воркера на
# настоящем сокете; модель и воркер не нужны.

#: Вопрос, который задают узлы группы, — тот же, что у `_ask`.
_QUESTION: Final = "Когда приёмка?"

#: Терминатор ответа воркера — строка той же формы, что шлёт настоящий воркер.
_DONE_FRAME: Final = '{"event":"done","refused":false}'

#: Текст ответа: единственный кусок `token` из `_FRAMES`.
_ANSWER: Final = str(json.loads(_FRAMES[1])["text"])


async def _done_then_hold(writer: asyncio.StreamWriter) -> None:
    """Кадры ``stage``, ``token`` и ``done`` — и тело ОСТАЁТСЯ открытым.

    Завершающий нулевой кусок не пишется: генератор ответа после ``done`` ждёт
    следующую строку воркера, и отмена от разрыва приходит ВНУТРЬ генератора
    детерминированно, до записи ответа. Это худший случай гонки, которую ``11-15``
    замерил как 15 из 18.
    """
    writer.write(
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/x-ndjson\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"\r\n"
    )
    for frame in (*_FRAMES, _DONE_FRAME):
        chunk = (frame + "\n").encode("utf-8")
        writer.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
    await writer.drain()


async def _done_then_end(writer: asyncio.StreamWriter) -> None:
    """То же, что :func:`_done_then_hold`, но тело закрыто нулевым куском: обычный конец."""
    await _done_then_hold(writer)
    writer.write(b"0\r\n\r\n")
    await writer.drain()


async def _answer_within(
    owner: psycopg.Connection[TupleRow], turn: uuid.UUID, seconds: float = 5.0
) -> str | None:
    """Ответ хода, как его видит владелец, — опросом до срока. Форма — :func:`_settled`.

    Уступать циклу событий между чтениями обязательно: задача записи живёт в том
    же цикле, и ``time.sleep`` уморил бы её голодом — узлы краснели бы на
    исправном коде, а страж оборванного ответа оставался бы зелёным при любой
    поломке записи.
    """
    deadline = time.monotonic() + seconds
    while True:
        row = owner.execute("select answer from app.ask_turn where id = %s", (turn,)).fetchone()
        answer = None if row is None or row[0] is None else str(row[0])
        if answer is not None or time.monotonic() >= deadline:
            return answer
        await asyncio.sleep(0.05)


def _turn_now(
    owner: psycopg.Connection[TupleRow], card: Card
) -> tuple[uuid.UUID | None, str | None]:
    """``(id, answer)`` хода с вопросом :data:`_QUESTION` по карточке — ОДНО чтение, сейчас."""
    row = owner.execute(
        "select t.id, t.answer from app.ask_turn t"
        " join app.ask_session s on s.id = t.session_id"
        " where s.client_id = %s and t.question = %s",
        (card.client_id, _QUESTION),
    ).fetchone()
    if row is None:
        return None, None
    return row[0], None if row[1] is None else str(row[1])


@asynccontextmanager
async def _application(
    app_role_url: str, monkeypatch: pytest.MonkeyPatch, person: Person
) -> AsyncIterator[tuple[Any, list[tuple[bytes, bytes]]]]:
    """Своё приложение с lifespan — форма фикстуры ``client`` — и заголовки вошедшего.

    Своё, а не фикстура: узлам M4 нужен ВЫХОД из lifespan в момент, который
    выбирают они. После выхода из lifespan здесь нет ни одного ``await``, так что
    вызывающий читает базу сразу за остановкой.
    """
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    reset_login_throttle()
    application = create_app()
    async with application.router.lifespan_context(application):
        async with AsyncClient(
            transport=ASGITransport(app=application), base_url=test_auth.ORIGIN
        ) as http:
            entered = await login(http, person)
            assert entered.status_code < 300, entered.text
            cookie = "; ".join(f"{name}={value}" for name, value in http.cookies.items())
        yield (
            application,
            [
                (b"host", b"testserver"),
                (b"content-type", b"application/json"),
                (b"origin", test_auth.ORIGIN.encode("ascii")),
                (b"cookie", cookie.encode("latin-1")),
            ],
        )


def _question_body(card: Card) -> bytes:
    return json.dumps(
        {"client_id": str(card.client_id), "question": _QUESTION}, ensure_ascii=False
    ).encode("utf-8")


async def _ask_leaving_after_done(
    application: Any, *, headers: list[tuple[bytes, bytes]], body: bytes
) -> list[bytes]:
    """Вопрос ASGI-вызовом, и читатель уходит СРАЗУ после кадра ``done``. Кадры тела.

    Нужен потому, что ``httpx.ASGITransport`` разрыв после ``done`` воспроизвести
    не может: тело он отдаёт ПОСЛЕ завершения ответа, а ``http.disconnect`` его
    ``receive`` отвечает только после конца ответа (замер фазы 2 — врезка группы
    1б и узел отмены слота). Здесь ``receive`` первым вызовом отдаёт тело запроса
    целиком, а вторым ждёт, пока ``send`` увидит кадр с ``"event":"done"``, и
    отвечает ``{"type": "http.disconnect"}``.

    Это то самое сообщение, которое uvicorn 0.52.1 отдаёт приложению, когда
    браузер закрыл сокет: ``uvicorn/protocols/http/httptools_impl.py:574``
    (реализация по умолчанию — ``httptools`` в образе установлен) и
    ``uvicorn/protocols/http/h11_impl.py:541``. Обе ветки — ``receive``, и
    ``disconnected`` взводит ``connection_lost``.
    """
    done_sent = asyncio.Event()
    frames: list[bytes] = []
    body_given = False

    async def receive() -> dict[str, Any]:
        nonlocal body_given
        if not body_given:
            body_given = True
            return {"type": "http.request", "body": body, "more_body": False}
        await done_sent.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] != "http.response.body":
            return
        chunk = bytes(message.get("body", b""))
        frames.append(chunk)
        if b'"event":"done"' in chunk:
            done_sent.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/ask",
        "raw_path": b"/api/ask",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 443),
    }
    await application(scope, receive, send)
    return frames


def _done_in(frames: list[bytes]) -> bool:
    return any(b'"event":"done"' in frame for frame in frames)


async def test_an_answer_that_reached_done_is_kept_when_the_reader_leaves_at_once(
    app_role_url: str,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1 — закрывающий узел ``D-11-38``, форма владельца дословно.

    Поток закрывается клиентом сразу после ``done``, а ответ хода лежит в
    ``app.ask_turn.answer``. lifespan открыт, пока идёт опрос.
    """
    async with _fake_worker(_done_then_hold) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        async with _application(app_role_url, monkeypatch, domain.manager) as (app, headers):
            frames = await _ask_leaving_after_done(app, headers=headers, body=_question_body(mine))
            turn, _ = _turn_now(owner, mine)
            answer = None if turn is None else await _answer_within(owner, turn)
    get_settings.cache_clear()

    outcome = {"done в кадрах": _done_in(frames), "ход по вопросу есть": turn is not None}
    outcome["ответ"] = answer
    assert outcome == {"done в кадрах": True, "ход по вопросу есть": True, "ответ": _ANSWER}, (
        f"исход: {outcome}; кадры: {frames}"
    )


async def test_an_answer_read_to_its_end_is_kept_and_the_instrument_sees_it(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2 — страж и контроль прибора: обычный конец потока, ответ сохранён.

    Без этого зелёного M1 не отличал бы «запись не состоялась» от «прибор не
    видит записей». Чтение «сразу» после ответа здесь было бы гонкой с задачей
    записи, поэтому ответ читает :func:`_answer_within`.
    """
    async with _fake_worker(_done_then_end) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()
        await login(client, domain.manager)
        response = await _ask(client, mine)
        turn, _ = _turn_now(owner, mine)
        answer = None if turn is None else await _answer_within(owner, turn)
    get_settings.cache_clear()

    kinds = [event["event"] for event in await _events(response)]
    outcome = {"статус": response.status_code, "события": kinds, "ответ": answer}
    assert outcome == {
        "статус": 200,
        "события": ["stage", "token", "done"],
        "ответ": _ANSWER,
    }, outcome


async def test_a_broken_answer_without_done_is_still_not_kept(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M3 — страж ``D-50``: оборванный без ``done`` ответ к сроку по-прежнему не сохранён.

    Починка записи не должна начать сохранять оборванные ответы: кусок без
    терминатора в окне следующего вопроса подавался бы модели как состоявшийся ход.
    """
    async with _fake_worker(_two_frames_then_a_broken_wire) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        get_settings.cache_clear()
        await login(client, domain.manager)
        await _ask(client, mine)
        turn, _ = _turn_now(owner, mine)
        answer = None if turn is None else await _answer_within(owner, turn)
    get_settings.cache_clear()

    outcome = {"ход по вопросу есть": turn is not None, "ответ": answer}
    assert outcome == {"ход по вопросу есть": True, "ответ": None}, outcome


async def test_a_stopping_api_waits_for_the_answer_write_before_it_closes_the_pool(
    app_role_url: str,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M4a — остановка дожидается записи ответа ДО закрытия пула.

    Запись медленная: ``store.complete_turn`` ждёт 2 с и зовёт оригинал. Выход из
    lifespan — сразу за драйвером, и владелец читает ответ ОДИН раз, без единого
    ``await`` между выходом и чтением: опрос дал бы осиротевшей записи доделаться
    и сделал бы пробу «ожидание снято из lifespan» холостой.
    """
    original = store.complete_turn

    async def slow_complete(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(2.0)
        return await original(*args, **kwargs)

    monkeypatch.setattr(store, "complete_turn", slow_complete)
    async with _fake_worker(_done_then_hold) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        async with _application(app_role_url, monkeypatch, domain.manager) as (app, headers):
            frames = await _ask_leaving_after_done(app, headers=headers, body=_question_body(mine))
        turn, answer = _turn_now(owner, mine)
    get_settings.cache_clear()

    outcome = {"done в кадрах": _done_in(frames), "ход по вопросу есть": turn is not None}
    outcome["ответ"] = answer
    assert outcome == {"done в кадрах": True, "ход по вопросу есть": True, "ответ": _ANSWER}, (
        f"исход сразу после остановки: {outcome}"
    )


async def test_an_answer_write_that_outlives_the_wait_is_abandoned_with_a_trace(
    app_role_url: str,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M4b — предел ожидания и след брошенной записи.

    Ожидание сжато до 0.2 с, а запись ждёт 2 с: остановка обязана её бросить в
    пределе ``0.2 + ANSWER_WRITE_CANCEL_SECONDS`` (плюс 0.5 с запаса) и оставить
    строку лога с номером хода — потеря видна, а не тиха. Время ожидания мерит
    обёртка над ``drain_answer_writes``; не звано — поле говорит это словами,
    вычитания из ``None`` нет.
    """
    monkeypatch.setattr(ask_api, "ANSWER_WRITE_DRAIN_SECONDS", 0.2)
    spy = test_contour_journal._LogSpy()
    monkeypatch.setattr(ask_api, "log", spy)
    waited: list[float] = []
    original_drain = ask_api.drain_answer_writes

    async def timed_drain() -> None:
        started = time.monotonic()
        try:
            await original_drain()
        finally:
            waited.append(time.monotonic() - started)

    monkeypatch.setattr(ask_api, "drain_answer_writes", timed_drain)
    original = store.complete_turn

    async def slow_complete(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(2.0)
        return await original(*args, **kwargs)

    monkeypatch.setattr(store, "complete_turn", slow_complete)
    async with _fake_worker(_done_then_hold) as worker:
        monkeypatch.setenv("CORECRM_WORKER_URL", worker.url)
        async with _application(app_role_url, monkeypatch, domain.manager) as (app, headers):
            await _ask_leaving_after_done(app, headers=headers, body=_question_body(mine))
        turn, answer = _turn_now(owner, mine)
    get_settings.cache_clear()

    limit = 0.2 + ask_api.ANSWER_WRITE_CANCEL_SECONDS + 0.5
    if not waited:
        wait = "ожидание не звано"
    elif waited[0] <= limit:
        wait = "в пределе"
    else:
        wait = f"{waited[0]:.2f} с при пределе {limit:.2f} с"
    outcome = {
        "ответ": answer,
        "ask.answer.abandoned с этим ходом": any(
            line["event"] == "ask.answer.abandoned" and line.get("turn_id") == str(turn)
            for line in spy.lines
        ),
        "задач записи осталось": len(ask_api._ANSWER_WRITES),
        "ожидание": wait,
    }
    assert outcome == {
        "ответ": None,
        "ask.answer.abandoned с этим ходом": True,
        "задач записи осталось": 0,
        "ожидание": "в пределе",
    }, f"исход: {outcome}; ход {turn}; ожидание, с: {waited}; лог: {spy.lines}"


# ---------------------------------------------------------------------------
# Группа 2: контур С поднятыми воркером и моделью
# ---------------------------------------------------------------------------

#: Признак куска ответа в сырой строке SSE. Пробелы снимаются, потому что
#: сериализатор вправе поставить их после двоеточия, а узел не про формат JSON.
_TOKEN_MARK = '"event":"token"'

#: Почему поток мог кончиться без единого куска. Причина названа, потому что
#: сама по себе она — законное поведение продукта, а не поломка: узел просто
#: измеряет не то, что задумано.
_NO_TOKENS = (
    "поток закончился, не отдав ни одного куска ответа. Самая вероятная причина "
    "— ОТКАЗ: вето по dense-магнитуде (DENSE_ABSTAIN_FLOOR = 0.61, план 02-14) "
    "сработало, модель не звалась, и мерить генерацию не на чем. Вопрос обязан "
    "быть отвечаемым по корпусу этой карточки"
)


async def _stream_timings(
    client: AsyncClient, payload: dict[str, str], *, stop_at_first_token: bool
) -> tuple[float, float]:
    """``(время до первого куска, время до конца чтения)`` в секундах.

    ``stop_at_first_token`` — это и есть отмена: выход из ``async with``
    закрывает соединение, а закрытое соединение и есть то, чем браузер отменяет
    ответ. Оба замера снимаются ОДНОЙ функцией намеренно: полный ход и
    оборванный обязаны отличаться ровно этим флагом, а не двумя разными
    реализациями чтения.
    """
    started = time.monotonic()
    first: float | None = None
    async with client.stream("POST", "/api/ask", json=payload, timeout=600.0) as opened:
        assert opened.status_code == 200, opened.status_code
        async for line in opened.aiter_lines():
            if first is None and _TOKEN_MARK in line.replace(" ", ""):
                first = time.monotonic() - started
                if stop_at_first_token:
                    break
    if first is None:
        raise AssertionError(_NO_TOKENS)
    return first, time.monotonic() - started


async def _first_token_seconds(client: AsyncClient, payload: dict[str, str]) -> float:
    """Сколько ждали ПЕРВОГО куска ответа. Поток обрывается сразу после него.

    Обрыв здесь — не экономия времени, а предмет: именно так отменяет браузер,
    и именно эта цепочка обязана дойти до ``llama-server`` (``D-49``).
    """
    first, _ = await _stream_timings(client, payload, stop_at_first_token=True)
    return first


async def test_a_question_gives_a_stream_that_ends_with_done_and_carries_sources(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    worker_url: str,
    llm_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ASK-01``. Вопрос о клиенте даёт поток со ссылками на источники.

    Главное требование продукта, проверенное целиком: HTTP → право → окно
    диалога → воркер → retrieval → модель → поток обратно. Ни одного мока на
    пути: подделай здесь модель, и узел проверял бы свою подделку.

    Утверждаются три вещи, и каждая закрывает своё решение: терминатор ``done``
    (``D-50`` — без него обрыв неотличим от конца), отдельное событие
    ``sources`` (``D-51`` — источники приходят событием, а не выковыриваются из
    текста регуляркой на клиенте) и то, что ``span_id`` источника ведёт на
    РЕАЛЬНЫЙ фрагмент этого клиента: ссылка, ведущая в никуда, в интерфейсе
    неотличима от рабочей.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", worker_url)
    get_settings.cache_clear()

    await login(client, domain.manager)
    response = await client.post(
        "/api/ask",
        json={"client_id": str(mine.client_id), "question": "Когда закрываем приёмку?"},
        timeout=600.0,
    )
    assert response.status_code == 200, response.text

    events = await _events(response)
    kinds = [event["event"] for event in events]

    assert kinds[-1] == "done", f"поток не закончился терминатором: {kinds}"
    assert kinds.count("done") == 1, f"терминаторов больше одного: {kinds}"
    assert "sources" in kinds, f"события источников нет: {kinds}"
    assert "token" in kinds, f"ни одного куска ответа: {kinds}"

    sources = next(event for event in events if event["event"] == "sources")
    refs = [str(item["span_id"]) for item in sources["sources"]]  # type: ignore[union-attr]
    assert refs, "список источников пуст при непустом корпусе"
    assert str(mine.span_id) in refs, (
        f"источник не ведёт на фрагмент этого клиента: {refs} против {mine.span_id}"
    )

    answer = "".join(str(event["text"]) for event in events if event["event"] == "token")
    assert answer.strip(), "ответ пуст при пришедшем done"
    print(f"\nответ модели: {answer.strip()[:200]}")

    get_settings.cache_clear()


async def test_the_dialogue_is_written_by_the_server_and_stays_out_of_the_shared_feed(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    owner: psycopg.Connection[TupleRow],
    worker_url: str,
    llm_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-39`` и ``D-45``. Ход лежит в БД, и в сквозную ленту он не попал.

    Число строк ленты снимается ДО и ПОСЛЕ: без «до» утверждение «в ленте нет
    вопроса» было бы выполнено и пустой лентой.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", worker_url)
    get_settings.cache_clear()

    before = owner.execute(
        "select count(*) from public.history_event where client_id = %s", (mine.client_id,)
    ).fetchone()

    await login(client, domain.manager)
    response = await client.post(
        "/api/ask",
        json={"client_id": str(mine.client_id), "question": "Когда закрываем приёмку?"},
        timeout=600.0,
    )
    assert response.status_code == 200

    turns = owner.execute(
        "select t.id, t.question from app.ask_turn t"
        " join app.ask_session s on s.id = t.session_id"
        " where s.client_id = %s order by t.ord",
        (mine.client_id,),
    ).fetchall()
    assert turns, "ход диалога не записан — историю следующему вопросу взять неоткуда"
    assert turns[-1][1] == "Когда закрываем приёмку?"
    # С плана 11-24 ответ пишет задача вне отмены потока: чтение «сразу после
    # ответа» стало бы гонкой с ней, поэтому ответ ждёт прибор опроса.
    assert await _answer_within(owner, turns[-1][0]), "ответ не дописан в ход после done"

    after = owner.execute(
        "select count(*) from public.history_event where client_id = %s", (mine.client_id,)
    ).fetchone()
    assert before is not None and after is not None
    assert int(after[0]) == int(before[0]), (
        "вопрос или ответ уехали в сквозную ленту клиента: личный черновик стал общим (D-45)"
    )

    get_settings.cache_clear()


async def test_the_ttft_of_five_turns_is_measured_and_printed(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    worker_url: str,
    llm_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-46``. Цена вытеснения из окна ИЗМЕРЕНА, а не оценена.

    Скользящее окно ломает prefix-KV при вытеснении — это принято, но принятая
    цена без цифры была бы сюрпризом у заказчика. Узел печатает время до первого
    куска на пяти ходах подряд; числа уезжают в SUMMARY.

    **Порогом это НЕ является и не станет.** Секунды сняты с одной машины, а
    ``02-04`` установил, что она идёт на 0.80–0.85× эталона по причинам
    окружения. Гейт стоит в ТОКЕНАХ (``TTFT_PREFILL_TOKEN_BUDGET``, узел
    ``test_ttft_budget.py``) — прямой урок ``01-18``, где порог в секундах
    пересматривался дважды за один день.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", worker_url)
    get_settings.cache_clear()

    await login(client, domain.manager)
    measured = [
        await _first_token_seconds(
            client,
            {
                "client_id": str(mine.client_id),
                # Вопрос ОДИН И ТОТ ЖЕ на всех пяти ходах, и это выбор, а не
                # лень: он заведомо отвечаем по корпусу этой карточки. Пять
                # разных формулировок мерили бы заодно и вето отказа
                # (DENSE_ABSTAIN_FLOOR), то есть разброс достался бы retrieval'у,
                # а не вытеснению из окна, ради которого узел и написан. Окно при
                # этом наполняется точно так же — ходы копятся.
                "question": "Когда закрываем приёмку?",
            },
        )
        for turn in range(5)
    ]

    print("\nTTFT по ходам 1-5, с: " + ", ".join(f"{value:.1f}" for value in measured))
    assert len(measured) == 5
    assert all(value > 0 for value in measured)

    get_settings.cache_clear()


async def _worker_ask_grants(worker_url: str) -> list[dict[str, int]]:
    """Выдачи слота класса ``ask`` из журнала воркера (план 02-14)."""
    async with httpx.AsyncClient(base_url=worker_url, timeout=30.0) as probe:
        ledger = (await probe.get("/internal/admission/ledger")).json()
    return [grant for grant in ledger["grants"] if grant["cls"] == "ask"]


async def _worker_stream_held_ms(
    worker_url: str, body: dict[str, object], *, stop_at_first_token: bool
) -> int:
    """Пройти поток воркера НАСТОЯЩИМ HTTP и вернуть, сколько он держал слот.

    ``stop_at_first_token`` — это и есть отмена: выход из ``async with``
    закрывает TCP-соединение, и дальше цепочка обязана доработать сама.
    """
    async with httpx.AsyncClient(timeout=600.0) as caller:
        async with caller.stream(
            "POST", f"{worker_url.rstrip('/')}/internal/ask/stream", json=body
        ) as opened:
            assert opened.status_code == 200, opened.status_code
            saw_token = False
            async for line in opened.aiter_lines():
                if not line.strip():
                    continue
                if json.loads(line).get("event") == "token":
                    saw_token = True
                    if stop_at_first_token:
                        break
    assert saw_token, _NO_TOKENS
    return (await _worker_ask_grants(worker_url))[-1]["held_ms"]


async def test_cancelling_the_stream_frees_the_model_slot(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    worker_url: str,
    llm_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-49``, ``T-02-15-05``. Отмена доходит до модели: слот ОСВОБОЖДАЕТСЯ.

    **Мерится сам слот, и мерится на границе ВОРКЕРА — настоящим HTTP.** Две
    редакции этого узла до того оказались негодными, и обе по измеренным
    причинам, а не по вкусу:

    1. Сравнение TTFT следующего вопроса с порогом. На этой машине TTFT гуляет
       2.9–17.1 с (замер соседнего узла), то есть порог, отделяющий «слот
       вернулся» от «слот держала брошенная генерация», попал бы внутрь
       собственного разброса. Такой узел зелен по совпадению.
    2. Обрыв через ASGI-клиент сьюта. ``httpx.ASGITransport`` отдаёт тело
       ПОСЛЕ завершения ответа, а не по мере поступления: измеренный «хвост
       после первого куска» выходил ОТРИЦАТЕЛЬНЫМ (−361 мс), то есть слот
       успевал освободиться раньше, чем клиент видел первый кусок. Через такой
       транспорт «оборвать поток посреди генерации» физически невозможно, и
       узел мерил бы не отмену.

    Поэтому решающий замер идёт по той же цепочке, но настоящим сокетом:
    браузерная половина (``EventSourceResponse`` → ``worker_stream``) проверена
    соседними узлами, а здесь проверяется ровно то звено, где ``D-49`` и живёт —
    воркер → ``closeable_stream`` → генератор движка → ``httpx.stream`` →
    ``llama-server``.

    Сравниваются два хода на одном вопросе: доведённый до конца и оборванный на
    первом куске. Отношение машинно-независимо: не дойди отмена, брошенная
    генерация досчитала бы до ``max_tokens``, и оборванный ход держал бы слот НЕ
    МЕНЬШЕ полного.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", worker_url)
    get_settings.cache_clear()

    # **Промпт просит ДЛИННЫЙ ответ, и это условие измеримости, а не каприз.**
    # Слот держится «prefill + генерация», и отмена режет только вторую часть.
    # С продуктовым промптом («отвечай коротко», D-54) на корпусе из одной фразы
    # генерация занимает доли секунды — меньше разброса prefill'а, и замер
    # перестаёт что-либо различать: в одном прогоне так и вышло (полный ход
    # 2666 мс против оборванного 2945 мс, то есть 0.9x). Длинный ответ делает
    # генерацию главным слагаемым, и тогда отношение говорит именно об отмене.
    #
    # Продуктовый промпт при этом НЕ подменяется: узел
    # `test_a_question_gives_a_stream_that_ends_with_done_and_carries_sources`
    # ходит ровно им, через `POST /api/ask`. Здесь предмет — слот.
    body: dict[str, object] = {
        "tenant_id": str(domain.tenant_id),
        "client_id": str(mine.client_id),
        "question": "Когда закрываем приёмку?",
        "system": (
            "Отвечай по приведённым фрагментам ОЧЕНЬ ПОДРОБНО и длинно, "
            "не меньше двухсот слов, разбирая каждую деталь по отдельности."
        ),
        "lead": "ФРАГМЕНТЫ:",
        "history": [],
        "history_lead": "",
        "max_tokens": 300,
    }

    # Прогрев: первый вопрос строит store клиента (27.6–28.0 с на профиле
    # `large`, замер 02-13) и платит за chat-template. Мерить отмену вместе с
    # этим значило бы мерить сборку индекса.
    await _worker_stream_held_ms(worker_url, body, stop_at_first_token=True)

    full_ms = await _worker_stream_held_ms(worker_url, body, stop_at_first_token=False)
    cancelled_ms = await _worker_stream_held_ms(worker_url, body, stop_at_first_token=True)

    print(
        f"\nслот держали: полный ход {full_ms} мс, оборванный {cancelled_ms} мс "
        f"({full_ms / max(cancelled_ms, 1):.1f}x)"
    )

    assert cancelled_ms < full_ms / 2, (
        f"оборванный ход держал слот {cancelled_ms} мс против {full_ms} мс у полного: "
        "генерация продолжалась после ухода читателя, то есть закрытие генератора "
        "до llama-server не дошло (D-49). Слот один и дорогой"
    )

    # И слот действительно СВОБОДЕН, а не занят следующим по инерции.
    async with httpx.AsyncClient(base_url=worker_url, timeout=30.0) as probe:
        busy = (await probe.get("/internal/admission/ledger")).json()["busy_with"]
    assert busy is None, f"после отмены слот занят классом {busy!r}"

    get_settings.cache_clear()


async def test_an_aborted_browser_request_also_shortens_the_hold(
    client: AsyncClient,
    domain: Contour,
    mine: Card,
    worker_url: str,
    llm_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Вторая половина цепочки: обрыв со стороны БРАУЗЕРА тоже отпускает слот.

    Узел выше доказывает звено «воркер → модель» настоящим сокетом; здесь
    проверяется, что обрыв, начавшийся у клиента API, доходит до того же места.
    Точность тут ниже (``httpx.ASGITransport`` буферизует тело), поэтому
    утверждение слабее и честно слабее: оборванный ход держит слот МЕНЬШЕ
    полного. Порога в секундах здесь нет и быть не может.
    """
    monkeypatch.setenv("CORECRM_WORKER_URL", worker_url)
    get_settings.cache_clear()

    await login(client, domain.manager)
    payload = {"client_id": str(mine.client_id), "question": "Когда закрываем приёмку?"}

    await _first_token_seconds(client, payload)  # прогрев store

    whole = await client.post("/api/ask", json=payload, timeout=600.0)
    assert whole.status_code == 200
    full_ms = (await _worker_ask_grants(worker_url))[-1]["held_ms"]

    await _first_token_seconds(client, payload)
    cancelled_ms = (await _worker_ask_grants(worker_url))[-1]["held_ms"]

    print(f"\nчерез API: полный ход {full_ms} мс, оборванный {cancelled_ms} мс")
    assert cancelled_ms < full_ms, (
        f"оборванный через API ход держал слот {cancelled_ms} мс против {full_ms} мс: "
        "разрыв соединения браузером до воркера не дошёл"
    )

    get_settings.cache_clear()
