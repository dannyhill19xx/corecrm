"""Реализация ``identity.canonicalize`` слоя — в СВЕЖЕМ процессе приёма каналов (план ``12-13``).

Блокер 3 ревизии 1 плана: загрузчик слоя ленив — шина грузит его только в
``handler_for``, а ``corecrm ingest`` и прочие потребители каналов шину не трогают.
Узлы ``test_identity_canonicalize.py`` наполняют реестр слоя СНИМКОМ в процессе
pytest, где ``load_all()`` уже звали, — и потому не доказывают, что реализация,
поставленная слоем заказчика, доезжает до процесса, устроенного как боевой
потребитель канала. Здесь — доказывают.

**Прибор.** Образец (``tests/fixtures/sample_layer``) кладётся во временный каталог
как настоящий дистрибутив ``sample-layer 0.1`` с ``.dist-info`` (прибор ``12-11``);
ребёнок — интерпретатор проекта с ``PYTHONPATH=<каталог>``, без ``VIRTUAL_ENV``,
чужого ``PYTHONPATH`` и всех ``CORECRM_*``, кроме DSN ПРИКЛАДНОЙ роли
testcontainers; ``PYTHONIOENCODING`` присваивается (``D-12-01``). Сценарий ребёнка —
строка этого модуля: он открывает транзакцию тем же путём, что процесс приёма
(``cli._ingest_uow``: системный актор тенанта, видимость — весь тенант), но не
импортирует ``corecrm.cli`` — тот тянет шину. До первого поиска ребёнок не
импортирует ``corecrm.app.bus`` и не зовёт ``load_all()`` — оба факта он печатает
сам, и узел их утверждает.

**Поиски — продуктовыми функциями каналов**, теми, что зовут процессы приёма:
``record_call_event`` (``corecrm ari``) с «+7 (999) 123-45-67», ``record_message``
(``corecrm tgingest``) с ключом «@Ivan_Petrov» — вид ``account``, и ``process_one``
(``corecrm ingest``) с письмом от «Ivan@Example.test». Каждый — своей транзакцией,
как у процесса.

**Ключи родитель пишет ЯВНО**, функцией образца: сырой ``insert`` без ключа получил
бы ``match_key = value`` от триггера ``0046``, и узел проверял бы не то.

* PR1 — образец установлен: три канала узнают одного клиента, код 0.
* PR2 — в потоке ошибок ребёнка нет строки ``identity.canonicalizer_missing``.
* PR3 (контроль) — тот же ребёнок без образца: номер и ключ мессенджера не узнаны,
  строка ``identity.canonicalizer_missing`` есть (по одной на поиск). Почта узнана и
  здесь: разбор приводит адрес к нижнему регистру, а записанное значение уже в нём —
  точное сравнение совпадает и без реализации.

**Только testcontainers** (``TEST_DATABASE_URL`` не задан): ребёнок пишет строки
каналов, уборка — ``wipe_domain`` контура.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from tests.integration import test_auth, test_bus
from tests.unit.test_consumer_layer_start import clean_env, run_clean
from tests.unit.test_layer_loader import Layer, install, sample_files

Contour = test_auth.Contour
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.slow, pytest.mark.db]

BACKEND_ROOT: Final = Path(__file__).resolve().parents[2]

#: Имя реализации образца и модуль, которым родитель считает ключи.
SAMPLE: Final = "sample.phone_ru"
SAMPLE_MODULE: Final = "tests.fixtures.sample_layer.canonicalize"

#: Записано у лица — «как записали».
RECORDED: Final[dict[str, str]] = {
    "phone": "8 999 123 45 67",
    "account": "ivan_petrov",
    "email": "ivan@example.test",
}

#: Ключи образца для записанного — литералами: узел сверяет их с функцией образца.
CANONICAL: Final[dict[str, str]] = {
    "phone": "79991234567",
    "account": "ivan_petrov",
    "email": "ivan@example.test",
}

#: Пришло по каналам — другое написание того же.
INCOMING: Final[dict[str, str]] = {
    "call": "+7 (999) 123-45-67",
    "messenger": "@Ivan_Petrov",
    "mail": "Ivan@Example.test",
}

#: Событие начала звонка с диска — номер второй стороны подменяет родитель.
ARI_START: Final = BACKEND_ROOT / "tests" / "fixtures" / "ari_events" / "stasis_start_leg_a.json"

MISSING_EVENT: Final = "identity.canonicalizer_missing"

#: Сценарий ребёнка — процесс приёма каналов без шины. Входы — окружением.
CHILD: Final = r"""
import asyncio
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime

import corecrm.app.commands as commands

state = {"outer": 0, "depth": 0}
real_load_all = commands.load_all


def counted_load_all():
    if state["depth"] == 0:
        state["outer"] += 1
    state["depth"] += 1
    try:
        return real_load_all()
    finally:
        state["depth"] -= 1


commands.load_all = counted_load_all

from corecrm.adapters.db.uow import Database
from corecrm.app.commands.base import COMMAND_REGISTRY
from corecrm.app.mail.ingest import process_one
from corecrm.app.messenger.ingest import record_message
from corecrm.app.messenger.parse import ParsedMessage
from corecrm.app.telephony.ingest import record_call_event
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId

TENANT = uuid.UUID(os.environ["PR_TENANT"])
MAILBOX = uuid.UUID(os.environ["PR_MAILBOX"])
INCOMING = json.loads(os.environ["PR_INCOMING"])
EVENT = json.loads(os.environ["PR_EVENT"])

# Системный актор приёма — та же форма, что cli._ingest_actor.
ACTOR = Actor(
    kind="system",
    id=UserId(uuid.uuid5(uuid.NAMESPACE_URL, "corecrm://ingest/system-actor")),
    tenant=TenantId(TENANT),
    capabilities=frozenset(),
)

CLIENT_OF_SQL = "select client_id from public.interaction where id = %s"


async def client_of(uow, interaction_id):
    if interaction_id is None:
        return None
    cursor = await uow.execute(CLIENT_OF_SQL, (str(interaction_id),))
    row = await cursor.fetchone()
    return None if row is None or row[0] is None else str(row[0])


def letter():
    message = EmailMessage()
    message["Message-ID"] = "<pr-" + uuid.uuid4().hex[:12] + "@example.test>"
    message["From"] = INCOMING["mail"]
    message["To"] = "sales@corecrm.test"
    message["Subject"] = "Сроки поставки"
    message["Date"] = format_datetime(datetime.now(UTC) - timedelta(minutes=5))
    message.set_content("Подтверждаем сроки поставки.")
    return bytes(message)


async def main():
    before = {
        "bus_imported": "corecrm.app.bus" in sys.modules,
        "load_all_calls": state["outer"],
        "commands_registered": len(COMMAND_REGISTRY),
    }
    db = Database()
    await db.open()
    found = {}
    try:
        async with db.unit_of_work(ACTOR, visibility_scope="tenant") as uow:
            recorded = await record_call_event(uow, tenant_id=TENANT, event=EVENT)
            found["call"] = None if recorded.client_id is None else str(recorded.client_id)
        async with db.unit_of_work(ACTOR, visibility_scope="tenant") as uow:
            replied = await record_message(
                uow,
                tenant_id=TENANT,
                channel="telegram",
                parsed=ParsedMessage(
                    external_key="-100400:1",
                    chat_key="-100400",
                    sender_key=INCOMING["messenger"],
                    sender_display="Иван Петров",
                    text="Добрый день! Подтверждаем сроки поставки.",
                    occurred_at=datetime.now(UTC) - timedelta(minutes=5),
                    direction="in",
                    truncated=False,
                ),
                raw={"update_id": 1, "message": {"message_id": 1, "chat": {"id": -100400}}},
            )
            found["messenger"] = await client_of(uow, replied.interaction_id)
        async with db.unit_of_work(ACTOR, visibility_scope="tenant") as uow:
            mailed = await process_one(
                uow,
                tenant_id=TENANT,
                mailbox_id=MAILBOX,
                folder="INBOX",
                uid=1213,
                raw=letter(),
                internal_date=datetime.now(UTC) - timedelta(minutes=4),
                direction="in",
                rules=[],
                new_group_id=uuid.uuid4(),
            )
            found["mail"] = await client_of(uow, mailed.interaction_id)
    finally:
        await db.close()
    print(json.dumps({"before": before, "after_load_all_calls": state["outer"], "found": found}))


if sys.platform == "win32":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
else:
    asyncio.run(main())
"""


def _sample_key() -> Any:
    """Функция образца — ключи родитель считает ею же, а не литералом."""
    import importlib

    return importlib.import_module(SAMPLE_MODULE).phone_ru


@pytest.fixture
def laid(owner: psycopg.Connection[TupleRow], domain: Contour) -> Iterator[dict[str, str]]:
    """Контур с объявленным образцом, карточкой, лицом, тремя идентичностями и ящиком.

    Всё — владельцем: предмет узла — поиск в ребёнке, а не писатели (их держит
    ``test_identity_canonicalize.py``). Ключи — функцией образца, ЯВНО.
    """
    key = _sample_key()
    assert {kind: key(kind, value) for kind, value in RECORDED.items()} == CANONICAL
    owner.execute(
        "insert into app.tenant_config (tenant_id, identity_canonicalize) values (%s, %s)",
        (domain.tenant_id, SAMPLE),
    )
    client_id = test_bus.seed_client(owner, domain)
    contact_id = uuid.uuid4()
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, domain.tenant_id, client_id, "Иван Петров"),
    )
    for kind, value in RECORDED.items():
        owner.execute(
            "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
            " values (%s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), domain.tenant_id, contact_id, kind, value, CANONICAL[kind]),
        )
    keys = {
        str(row[0]): str(row[1])
        for row in owner.execute(
            "select kind, match_key from public.identity where tenant_id = %s",
            (domain.tenant_id,),
        )
    }
    assert keys == CANONICAL, f"ключи легли не те, что посчитал родитель: {keys}"
    mailbox_id = uuid.uuid4()
    owner.execute(
        "insert into app.mailbox"
        " (id, tenant_id, imap_host, imap_port, imap_security, smtp_host,"
        "  smtp_port, address, username, password_file, folders)"
        " values (%s, %s, 'imap.invalid', 143, 'unencrypted', 'smtp.invalid',"
        "         1025, %s, %s, %s, %s)",
        (
            mailbox_id,
            domain.tenant_id,
            "sales@corecrm.test",
            f"box-{mailbox_id.hex[:8]}",
            "/nonexistent/mailbox-password",
            ["INBOX"],
        ),
    )
    yield {
        "tenant": str(domain.tenant_id),
        "client": str(client_id),
        "mailbox": str(mailbox_id),
    }


def _child(root: Path, laid: dict[str, str], app_role_url: str, *, with_sample: bool) -> Any:
    """Ребёнок-процесс приёма. ``with_sample`` — образец на ``PYTHONPATH`` или нет."""
    if with_sample:
        install(root, Layer(files=sample_files()))
    event = json.loads(ARI_START.read_text("utf-8"))
    event["channel"]["caller"]["number"] = INCOMING["call"]
    env = clean_env(
        str(root) if with_sample else "",
        CORECRM_DATABASE_URL=app_role_url,
        PR_TENANT=laid["tenant"],
        PR_MAILBOX=laid["mailbox"],
        PR_INCOMING=json.dumps(INCOMING),
        PR_EVENT=json.dumps(event),
    )
    return run_clean(root, CHILD, env)


def _report(result: Any) -> dict[str, Any]:
    """Последняя строка stdout ребёнка — его отчёт JSON. Код 0 обязателен.

    Оба потока ребёнка печатаются в перехват узла (``pytest -rP`` их показывает):
    вывод процесса — приложение к отчёту плана, а не только основание вердикта.
    """
    print(f"child returncode: {result.returncode}")
    print("child stdout:", result.stdout, sep="\n")
    print("child stderr:", result.stderr, sep="\n")
    assert result.returncode == 0, (
        f"ребёнок упал: код {result.returncode}\nstderr:\n{result.stderr[-3000:]}"
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("{")]
    assert lines, f"ребёнок не напечатал отчёта:\n{result.stdout[-2000:]}"
    report: dict[str, Any] = json.loads(lines[-1])
    return report


def _missing_lines(stderr: str) -> list[dict[str, Any]]:
    """Строки ``identity.canonicalizer_missing`` в потоке ошибок ребёнка (JSON structlog)."""
    found: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        if MISSING_EVENT not in line:
            continue
        try:
            found.append(json.loads(line))
        except json.JSONDecodeError:
            found.append({"event": MISSING_EVENT, "raw": line})
    return found


def test_pr1_pr2_a_fresh_ingest_process_finds_the_layer_implementation_without_the_bus(
    tmp_path: Path, laid: dict[str, str], app_role_url: str
) -> None:
    """PR1 + PR2. Образец установлен дистрибутивом: три канала узнают клиента, строки «нет» нет.

    До первого поиска ребёнок шины не импортировал и ``load_all()`` не звал; слой
    загрузил первый же поиск — через ``layer_registry()`` внутри ``canonicalizer_for``.
    """
    result = _child(tmp_path, laid, app_role_url, with_sample=True)
    report = _report(result)

    assert report["before"] == {
        "bus_imported": False,
        "load_all_calls": 0,
        "commands_registered": 0,
    }, f"процесс тронул шину или реестр до поиска: {report['before']}"
    assert report["after_load_all_calls"] == 1, report
    assert report["found"] == {
        "call": laid["client"],
        "messenger": laid["client"],
        "mail": laid["client"],
    }, f"реализация слоя не доехала до процесса приёма: {report['found']}"
    assert _missing_lines(result.stderr) == [], result.stderr[-3000:]


def test_pr3_without_the_sample_the_same_process_misses_and_says_so(
    tmp_path: Path, laid: dict[str, str], app_role_url: str
) -> None:
    """PR3 (контроль). Без образца: номер и ключ мессенджера не узнаны, строка «нет» есть.

    Контур по-прежнему называет ``sample.phone_ru``, а установка его не несёт:
    ``canonicalizer_for`` отдаёт ``exact`` и пишет строку на каждый поиск (T-12-12-04).
    Почта узнана и здесь — довод в докстроке модуля.
    """
    result = _child(tmp_path, laid, app_role_url, with_sample=False)
    report = _report(result)

    assert report["found"] == {
        "call": None,
        "messenger": None,
        "mail": laid["client"],
    }, report["found"]
    missing = _missing_lines(result.stderr)
    assert len(missing) == 3, f"строк {MISSING_EVENT}: {len(missing)}\n{result.stderr[-3000:]}"
    assert all(line.get("tenant_id") == laid["tenant"] for line in missing), missing
    assert all(line.get("name") == SAMPLE for line in missing), missing
    assert all(line.get("installed") == [] for line in missing), missing
