"""AUDIT-11: дайджест за период — почтой, из цикла процесса агента, ОДИН раз.

Три утверждения, и ни одно не выводится из другого.

**Дайджест — КОМАНДА, а не рассылка сбоку.** Значит он проходит шину: получает
строку в бессрочном журнале, ключ идемпотентности, класс обратимости и право.
Рассылка мимо шины была бы вторым путём записи — тем самым, которого в продукте
нет по построению, — и «агент отправил письмо» не нашлось бы ни в одном журнале.

**Субъект — ПОЛЬЗОВАТЕЛЬ, а не клиент.** ``email.send`` требует ``client_id``, и
подставить туда произвольного клиента значило бы соврать в журнале и в ленте
этого клиента. Вид субъекта ``user`` механика отката знает (``revert_conflict.
_TARGET_SQL``), строки ленты у него не бывает — и это правильно: дайджест не
событие клиента.

**Содержимое собирается под видимостью ПОЛУЧАТЕЛЯ.** Дайджест по построению
пересекает границы карточек: он про весь контур сразу. Единственное, что
удерживает его в периметре видимости адресата, — то, ПОД КЕМ он собран, и это
проверяется пробой срывом (T-06-14-01).
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm import cli as cli_module
from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.digest_send import (
    DIGEST_CAPABILITY,
    RECIPIENT_UNKNOWN,
    SendDigest,
    digest_key,
    digest_window,
    render_digest,
)
from corecrm.app.defaults import capabilities_of
from corecrm.app.queries.agent_metrics import (
    DIGEST_COMMAND,
    DIGEST_PERIOD_DAYS,
    digest_recipient,
)
from corecrm.app.tool_registry import model_facing_commands
from corecrm.cli import collect_digest, send_the_digest
from corecrm.domain.access import HUMAN_ROLES, Role
from tests.integration import test_agent_metrics, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
agent_actor_with_caps = test_agent_shadow.agent_actor_with_caps

writer = test_agent_metrics.writer
an_action = test_agent_metrics.an_action
a_client_of = test_agent_metrics.a_client_of
a_turn = test_agent_metrics.a_turn
sql_literals = test_agent_metrics.sql_literals

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Сколько имён видит модель в tool-блоке. ``digest.send`` в него не попадает:
#: команда объявлена только на поверхности ``api``. Число записано, потому что
#: рост блока — перестройка стабильного префикса, оплачиваемая холодным
#: prefill'ом каждого холодного хода (``CLAUDE.md`` § 1).
#: **ДВЕНАДЦАТОЕ имя приехало планом `08-08` (`document.set_field`).** Рост блока
#: — решение, а не следствие: он оплачивается ТОКЕНАМИ стабильного префикса, и
#: цена измерена планом `06-21` (+476 токенов дали −0.2 с, что неотличимо от
#: разброса между соседними прогонами; запас `n_ctx` — около 26 команд при 159
#: токенах на команду). Число правится РУКАМИ ровно затем, чтобы решение было
#: видно в диффе.
#: **ТРИНАДЦАТОЕ имя приехало планом `10-10` (`deal.move_stage`, DEAL-05).** Та
#: же цена и тот же довод: блок планируется ПО ТОКЕНАМ (запас ~26 команд), и
#: имя встаёт ВНУТРЬ блока — между `client.update_fields` и
#: `document.set_field`, сдвигая всё, что после. Правка руками, решение в диффе.
#: **ЧЕТЫРНАДЦАТОЕ имя приехало планом `12.2-07` — блок вырос на `task.move_stage`**
#: (критерий 4 § Phase 12.2). Та же цена и тот же довод: блок планируется ПО ТОКЕНАМ
#: (запас ~26 команд), и имя встаёт ВНУТРЬ блока — между `task.create` и
#: `triage.attach`, сдвигая четыре `triage.*`. Предел слоя заказчика 13 → 12
#: (`layer.LAYER_TOOL_LIMIT`, узел `test_layer_tool_budget.py`). Правка руками,
#: решение в диффе.
TOOL_BLOCK_NAMES = 14


class RecordingMail:
    """Двойник порта почты: не отправляет, а ЗАПОМИНАЕТ, о чём просили.

    Форма и довод — ``test_email_draft.RecordingMail`` дословно: предмет узлов —
    содержимое и число писем, а не транспорт. Настоящих писем наружу эта полоса
    не шлёт ни одного.

    ``append_sent`` роняет узел намеренно: дайджест НЕ зеркалится в «Отправленные»
    (он не переписка с клиентом), и вызов зеркала здесь означал бы, что цепочка
    CHAN-01 подцепила отчёт к истории какого-то клиента.
    """

    def __init__(self) -> None:
        self.letters: list[Any] = []

    async def submit(self, message: Any, *, host: str, port: int) -> None:
        self.letters.append(message)

    async def append_sent(self, raw: bytes, **_: Any) -> None:  # pragma: no cover
        raise AssertionError("дайджест попытался зеркалиться в Sent — он не переписка")


@pytest.fixture
def mail() -> RecordingMail:
    """Порт почты полосы. Один на узел: письма считаются, а не угадываются."""
    return RecordingMail()


def a_mailbox(conn: psycopg.Connection[TupleRow], contour: Contour) -> None:
    """Подключённый ящик тенанта. Координаты заведомо нерабочие — НАМЕРЕННО.

    Единственный, кто их видит, — двойник порта; узел, который мог бы случайно
    уйти в сеть, проверял бы не то.
    """
    conn.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
        " smtp_host, smtp_port, address, username, password_file, folders, enabled)"
        " values (%s, %s, %s, %s, 'unencrypted', %s, %s, %s, %s, %s, %s, true)",
        (
            uuid.uuid4(),
            contour.tenant_id,
            "imap.invalid",
            143,
            "smtp.invalid",
            25,
            "crm@example.test",
            "crm",
            "/nonexistent/mailbox-password",
            ["INBOX", "Sent"],
        ),
    )


def an_old_action(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    when: datetime,
    *,
    command: str = "client.add_note",
) -> int:
    """Действие агента, случившееся В НАЗВАННЫЙ момент, — вставкой ВЛАДЕЛЬЦЕМ.

    **Через ``app.begin_action`` его не завести, и это не лень узла.** Функция
    ставит ``started_at = now()``, а поправить метку потом нельзя:
    append-only-триггер ревизии ``0004`` разрешает менять ровно три колонки, и
    ``started_at`` среди них нет — отказ приходит даже владельцу. Дайджест же
    отчитывается о ЗАКРЫТОЙ прошлой неделе, поэтому «сегодняшнее» действие в
    него не попадает по построению, и обстановка обязана лечь в прошлое.

    Форма строки скопирована из ``INSERT``'а самой ``app.begin_action``
    (ревизия ``0016``): те же колонки в том же смысле. Обстановка — не путь
    продукта, и здесь это сказано вслух.
    """
    row = conn.execute(
        "insert into app.action_log (tenant_id, actor_kind, actor_id, command, params,"
        " subject_kind, subject_id, reversibility, outcome, started_at, finished_at)"
        " values (%s, 'agent', %s, %s, '{}'::jsonb, 'client', %s, 'reversible', 'ok', %s, %s)"
        " returning id",
        (contour.tenant_id, actor_id, command, client_id, when, when),
    ).fetchone()
    assert row is not None
    return int(row[0])


def a_week_ago(days: int = 3) -> datetime:
    """Момент внутри ПРОШЛОЙ недели тенанта, посчитанный часами узла.

    Прошлая неделя начинается не раньше 13 дней назад и кончается не позже
    сегодняшнего понедельника, поэтому «понедельник минус N дней» лежит внутри
    неё при любом дне недели, если N от 1 до 6.
    """
    now = datetime.now(UTC)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    return monday - timedelta(days=days)


def agent_of(domain: Contour, agent_user: uuid.UUID) -> Any:
    """Актор ПРОЦЕССА агента — с продуктовым набором прав, а не с дописанным.

    Права берутся из ``DEFAULT_ROLES``: ровно так их строит ``cli.py`` в
    поставке. Узел с дописанным набором зеленел бы и без первой половины права.
    """
    return agent_actor_with_caps(
        agent_user, domain.tenant_id, *(str(item) for item in capabilities_of(Role.AGENT))
    )


def digest_actions(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[Any]:
    """Строки журнала о дайджесте — ДОМЕННЫЙ след, а не исход вызова."""
    return list(
        conn.execute(
            "select id, outcome, subject_kind, subject_id, idempotency_key"
            "  from app.action_log where tenant_id = %s and command = %s order by id",
            (tenant_id, DIGEST_COMMAND),
        )
    )


@pytest.fixture
def bus(database: Database, mail: RecordingMail) -> Iterator[CommandBus]:
    """Шина С ПОРТОМ почты — та же сборка, что у процесса агента (``06-07``)."""
    yield CommandBus(database, mail=mail)


# ---------------------------------------------------------------------------
# Декларация: субъект-пользователь, компенсируемая БЕЗ компенсации, право
# ---------------------------------------------------------------------------


def test_the_declaration_of_the_digest_names_a_user_subject() -> None:
    """Шесть утверждений декларации, и каждое куплено отдельно.

    ``surfaces = {"api"}`` — команда не показывается модели: дайджест не то, что
    агент ВЫБИРАЕТ сделать по письму клиента. Побочный, но несущий эффект: к
    ней не применяются ни shadow, ни политика тенанта, потому что оба предиката
    требуют поверхности ``agent`` (``bus._agent_domain_action``). Отсюда и
    «пауза дайджест не останавливает» — по построению, а не по исключению.

    ``Subject("user", "recipient_user_id")`` — дайджест адресован ЧЕЛОВЕКУ.
    Строки ленты у такого субъекта не бывает (шина пишет её только клиенту), и
    это правильно: дайджест не событие клиента.

    ``COMPENSATABLE`` без компенсации — письмо ушло, обратным диффом его не
    вернуть.
    """
    meta = SendDigest.Meta
    assert meta.name == DIGEST_COMMAND
    assert meta.surfaces == frozenset({"api"})
    assert meta.capability == DIGEST_CAPABILITY
    assert meta.authorize is None
    assert meta.reversibility is Reversibility.COMPENSATABLE
    assert (meta.subject.kind, meta.subject.field) == ("user", "recipient_user_id")
    assert meta.idempotency == "required"


def test_the_tool_block_did_not_grow_for_the_digest() -> None:
    """Цена в стабильном префиксе — НОЛЬ, и это проверяется числом."""
    names = [name for name, _ in model_facing_commands()]
    assert len(names) == TOOL_BLOCK_NAMES, f"состав tool-блока: {names}"
    assert DIGEST_COMMAND not in names, "дайджест показан модели как инструмент"


def test_the_digest_declares_no_compensation_and_the_registry_agrees() -> None:
    """Граница обратимости ИЗМЕРЯЕТСЯ, а не подразумевается докстрокой.

    ``COMPENSATABLE`` означает «нужна компенсация»; её нет, и потому действие
    фактически необратимо. Утверждение живёт в РЕЕСТРЕ компенсаций, а не в
    прозе: докстрока не краснеет никогда, а этот узел краснеет в тот день, когда
    кто-нибудь объявит ``@compensates`` — то есть когда «письмо не вернуть»
    перестанет быть правдой.

    **Проба срывом:** зарегистрировать компенсацию ``digest.send`` → узел
    краснеет; снять → зеленеет.
    """
    assert SendDigest.Meta.reversibility is Reversibility.COMPENSATABLE
    assert DIGEST_COMMAND not in compensations(), (
        "у дайджеста появилась компенсация: письма-отзыва не существует, и объявить "
        "его обратимым значит пообещать человеку то, чего продукт не умеет"
    )


# ---------------------------------------------------------------------------
# Право ОБЕИМИ половинами
# ---------------------------------------------------------------------------


def test_the_agent_carries_the_digest_right_in_the_code() -> None:
    """Половина ПЕРВАЯ: ``DEFAULT_ROLES`` — источник прав нового тенанта.

    Отсюда права берут онбординг, сид и актор ПРОЦЕССА агента, который строит
    набор В КОДЕ и в базу за ним не ходит (``cli.py``). Без этой половины
    дайджест на свежем контуре отвечает ``Forbidden`` ИЗ ЦИКЛА ПРОЦЕССА — то
    есть молча: цикл не роняет, а интеграционные узлы зелены, потому что строят
    актора руками (Pitfall 8).
    """
    assert DIGEST_CAPABILITY in capabilities_of(Role.AGENT), (
        "процесс агента не умеет отправлять дайджест: право снято из DEFAULT_ROLES"
    )


def test_no_human_role_carries_the_digest_right() -> None:
    """Дайджест отправляет ПРОЦЕСС, а не человек кнопкой.

    Право у роли людей было бы декоративным: экрана «разослать дайджест» нет и
    не планируется (расписание — конфиг, а не пульт, правило A-09). Декоративное
    право выглядит рубежом, ничего не ограничивая.
    """
    for role in sorted(HUMAN_ROLES):
        assert DIGEST_CAPABILITY not in capabilities_of(role), (
            f"роль {role.value} получила право рассылать дайджест"
        )


def test_a_fresh_contour_carries_the_digest_right_in_the_database(
    contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Половина ПЕРВАЯ, доехавшая до БАЗЫ: свежий контур несёт право В СТРОКАХ.

    Узел читает ``app.role_capability``, а не ``DEFAULT_ROLES``, и это условие
    его существования: проба «только код без миграции» на узле, который читает
    объявление, зелена по построению (четвёртый случай каталога холостых проб,
    план ``06-06``).

    Свежий контур миграцией НЕ покрыт и покрыт быть не может: ревизия ``0025``
    отрабатывает ДО того, как контур появится. Значит красным этот узел делает
    снятие правки ``defaults.py``; вторую половину красит ``test_migrations.py``.
    """
    for code, expected in (("agent", True), ("manager", False), ("head", False), ("admin", False)):
        rows = {
            str(row[0])
            for row in owner.execute(
                "select rc.capability from app.role_capability as rc"
                "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
                " where rc.tenant_id = %s and r.code = %s",
                (contour.tenant_id, code),
            )
        }
        assert (DIGEST_CAPABILITY in rows) is expected, (
            f"в свежем контуре у роли {code} право {DIGEST_CAPABILITY} "
            f"{'отсутствует' if expected else 'появилось'}"
        )


# ---------------------------------------------------------------------------
# Период и ключ: от их формы зависит, что считается «тем же периодом»
# ---------------------------------------------------------------------------


async def test_the_period_is_the_previous_whole_week_of_the_tenant(
    database: Database, domain: Contour, agent_user: uuid.UUID
) -> None:
    """Период дайджеста — ЗАКРЫТАЯ прошлая неделя, в поясе ТЕНАНТА.

    Закрытая, потому что отчёт о периоде, который ещё идёт, меняется под
    читателем: те же «12 %» в понедельник и в среду означали бы разное, а
    сравнить два письма было бы нечем.

    Пояс тенанта — тот же, которым считаются полосы «Просрочено» и напоминания
    (``queries/tasks``, ``cli._OVERDUE_SQL``): «неделя» на экране и «неделя» в
    письме обязаны быть одной неделей.
    """
    actor = agent_of(domain, agent_user)
    async with CommandBus(database).unit_of_work_for(actor) as uow:
        window = await digest_window(uow)
        cursor = await uow.execute("select timezone from app.tenant")
        row = await cursor.fetchone()
    assert row is not None

    assert window.since < window.until
    assert (window.until - window.since).days == DIGEST_PERIOD_DAYS, (
        f"период дайджеста {(window.until - window.since).days} дней при расписании "
        f"{DIGEST_PERIOD_DAYS}"
    )

    # Понедельник проверяется В ПОЯСЕ ТЕНАНТА, а не в UTC, и это не педантизм:
    # у контура по умолчанию Europe/Moscow, и полночь его понедельника — это
    # 21:00 воскресенья UTC. Узел, спросивший `weekday()` у UTC-метки, мерил бы
    # чужой пояс и краснел бы на верной границе.
    local = window.until.astimezone(ZoneInfo(str(row[0])))
    assert (local.weekday(), local.hour) == (0, 0), (
        f"период кончается {local:%A %H:%M} по часам тенанта: граница недели обязана "
        f"быть полуночью понедельника — «дайджест уходит по понедельникам»"
    )


async def test_the_key_of_the_period_names_the_tenant_and_the_start(
    database: Database, domain: Contour, agent_user: uuid.UUID
) -> None:
    """Ключ идемпотентности — «тенант + начало периода», и форма записана.

    От формы ключа зависит, ЧТО считается тем же периодом: ключ с меткой времени
    вместо даты сделал бы каждый проход цикла новым периодом, и дайджест уходил
    бы каждые несколько секунд.
    """
    actor = agent_of(domain, agent_user)
    async with CommandBus(database).unit_of_work_for(actor) as uow:
        window = await digest_window(uow)

    key = digest_key(domain.tenant_id, window)
    assert key == f"{domain.tenant_id}:{window.since.date()}", key
    assert digest_key(domain.tenant_id, window) == key, "ключ не воспроизводится"


# ---------------------------------------------------------------------------
# Отправка: одно письмо, те же числа, никакой ленты
# ---------------------------------------------------------------------------


async def test_the_digest_leaves_by_mail_with_the_numbers_of_the_query(
    database: Database,
    bus: CommandBus,
    mail: RecordingMail,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """Дайджест уходит ОДНИМ письмом администратору и несёт те же числа.

    «Те же» проверяется дословно: письмо обязано назвать и числитель, и
    знаменатель каждой доли — доля без знаменателя на маленьком контуре шум
    (P6-19), и в письме это ровно так же верно, как на экране.

    **Обстановка кладётся В ПРОШЛУЮ НЕДЕЛЮ**, и это свойство отчёта, а не
    удобство узла: дайджест отчитывается о ЗАКРЫТОМ периоде, поэтому
    сегодняшнее действие в него не попадает по построению. Узел, поставивший
    обстановку «сейчас», получил бы письмо из одних нулей и зеленел бы, ничего
    не проверив.
    """
    a_mailbox(owner, domain)
    client_id = seed_client(owner, domain)
    when = a_week_ago()
    an_old_action(owner, domain, agent_user, client_id, when)
    an_old_action(owner, domain, agent_user, client_id, when)
    a_turn(owner, domain, client_id, agent_user, outcome="escalated", started_at=when)
    a_turn(owner, domain, client_id, agent_user, outcome="proposed", started_at=when)

    sent = await send_the_digest(database, bus, agent_of(domain, agent_user))

    assert sent is True, "дайджест не ушёл на контуре, где есть и ящик, и получатель"
    assert len(mail.letters) == 1, f"писем ушло {len(mail.letters)}"
    letter = mail.letters[0]
    assert str(letter["To"]) == domain.admin.email
    body = letter.get_content()
    assert "0 из 2 действий" in body, f"в письме нет пары чисел откатов:\n{body}"
    assert "1 из 2 ходов" in body, f"в письме нет пары чисел эскалаций:\n{body}"

    rows = digest_actions(owner, domain.tenant_id)
    assert len(rows) == 1, f"строк журнала о дайджесте: {rows}"
    assert rows[0][1] == "ok"
    assert rows[0][2] == "user", "субъект дайджеста не пользователь"
    assert rows[0][3] == domain.admin.user_id


async def test_a_second_pass_over_the_same_period_does_not_send_it_twice(
    database: Database,
    bus: CommandBus,
    mail: RecordingMail,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Перезапуск процесса не рассылает дайджест повторно.

    Второй проход — это и есть перезапуск: цикл начинается заново и видит тот же
    период. Повтор гасит ключ идемпотентности В БАЗЕ (уникальный индекс
    ``action_log_idempotency_uq``), а не проверка в питоне: последняя оставила бы
    окно ровно между своими двумя половинами и не пережила бы гонку двух
    процессов.
    """
    a_mailbox(owner, domain)
    actor = agent_of(domain, agent_user)

    first = await send_the_digest(database, bus, actor)
    second = await send_the_digest(database, bus, actor)

    assert (first, second) == (True, False), f"проходы дали {first} и {second}"
    assert len(mail.letters) == 1, (
        f"перезапуск удвоил дайджест: писем {len(mail.letters)}. Ключ «тенант + период» не держит"
    )
    assert len(digest_actions(owner, domain.tenant_id)) == 1, "второе действие в журнале"


async def test_the_digest_leaves_no_row_in_the_feed_of_a_client(
    database: Database,
    bus: CommandBus,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Строки ленты клиента дайджест не оставляет, и это утверждается ЧИСЛОМ.

    Он не событие клиента: адресат — человек, предмет — весь контур. Строка в
    ленте какой-то карточки была бы утверждением о ней, которого никто не делал.
    """
    a_mailbox(owner, domain)
    client_id = seed_client(owner, domain)
    before = owner.execute(
        "select count(*) from public.history_event where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert before is not None

    await send_the_digest(database, bus, agent_of(domain, agent_user))

    after = owner.execute(
        "select count(*) from public.history_event where tenant_id = %s", (domain.tenant_id,)
    ).fetchone()
    assert after is not None
    assert after[0] == before[0], (
        f"лента выросла на {after[0] - before[0]} строк: дайджест записался событием "
        f"клиента {client_id}"
    )


async def test_a_contour_without_a_recipient_does_not_send_and_does_not_fall(
    database: Database,
    bus: CommandBus,
    mail: RecordingMail,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Некому — не уходит, и цикл процесса от этого не падает.

    Контур без администратора с адресом существует (свежий тенант до
    онбординга). Исключение здесь уронило бы ВЕСЬ проход сверки, вместе со
    сверкой зависших ходов и напоминаниями, — то есть одна ненастроенная деталь
    выключила бы три работы.
    """
    a_mailbox(owner, domain)
    # Убирается РОЛЬ, а не адрес: ``app.app_user.email`` объявлен ``not null``
    # ревизией ``0001``, и «контур без администратора» выражается тем, что роль
    # ``admin`` не носит никто. Замерено: попытка обнулить адрес отвечает
    # ``NotNullViolation``, то есть обстановка «человек без почты» в этой схеме
    # непредставима вовсе.
    owner.execute(
        "update app.app_user set role_id ="
        " (select id from app.role where tenant_id = %s and code = 'manager')"
        " where tenant_id = %s",
        (domain.tenant_id, domain.tenant_id),
    )

    sent = await send_the_digest(database, bus, agent_of(domain, agent_user))

    assert sent is False
    assert mail.letters == [], "письмо ушло без получателя"


async def test_a_paused_agent_still_sends_the_digest(
    database: Database,
    bus: CommandBus,
    mail: RecordingMail,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Пауза — про право ЗАПИСИ агента; дайджест — ОТЧЁТ человеку (A7).

    Связать их «для единообразия» значило бы выключить отчётность ровно в тот
    день, когда администратор нажал паузу из-за одного неудачного хода, — то
    есть лишить его прибора именно тогда, когда прибор нужен.

    Держится это НЕ исключением в предикате, а поверхностями команды: политика и
    shadow применяются только к командам поверхности ``agent``
    (``bus._agent_domain_action``), а дайджест объявлен только на ``api``.

    **Проба срывом прогнана, и она поправила формулировку.** Добавление
    ``"agent"`` в ``surfaces`` красит этот узел — но отказом ``ShadowRejected``,
    а не ``PolicyDenied``: предикатов доверия ДВА, они композированы логическим
    И, и первым срабатывает контурный рубильник. Различие существенно для
    читателя: поверхность команды снимает НЕ ОДИН рубеж, а оба сразу, и дайджест
    выключился бы и паузой, и shadow-режимом — то есть отчёт пропадал бы ровно
    тогда, когда агенту перестали доверять.
    """
    a_mailbox(owner, domain)
    owner.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, true, '{}'::jsonb, 'deny'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), domain.tenant_id, domain.tenant_id),
    )

    sent = await send_the_digest(database, bus, agent_of(domain, agent_user))

    assert sent is True, "пауза агента выключила отчёт, адресованный человеку"
    assert len(mail.letters) == 1


# ---------------------------------------------------------------------------
# Скоуп: содержимое собрано под видимостью ПОЛУЧАТЕЛЯ
# ---------------------------------------------------------------------------


async def test_the_digest_is_assembled_under_the_visibility_of_the_recipient(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    writer: psycopg.Connection[TupleRow],
) -> None:
    """T-06-14-01: дайджест не выносит невидимого получателю.

    Узел центральный. Дайджест по построению пересекает границы карточек — он
    про весь контур сразу, — и единственное, что удерживает его в периметре
    видимости адресата, это ТО, ПОД КЕМ он собран. Служебный актор процесса
    видит ВЕСЬ тенант (D-19); собери содержимое под ним — и письмо расскажет
    менеджеру про карточки, которых он не видит, не показав ни одной из них.

    Получателем взят МЕНЕДЖЕР, а не администратор, и это условие узла:
    администратор — корень дерева подчинения, его видимость совпадает с
    тенантной, и на нём проба была бы бессильна (третий случай каталога холостых
    проб).

    **Проба срывом:** собрать под актором процесса вместо получателя — узел
    краснеет числом действий.
    """
    theirs = seed_client(owner, domain)
    mine = a_client_of(owner, domain, domain.manager.user_id, short_name="Ветропарк")
    an_action(writer, domain, agent_user, theirs)
    an_action(writer, domain, agent_user, theirs)
    an_action(writer, domain, agent_user, mine)

    actor = agent_of(domain, agent_user)
    async with CommandBus(database).unit_of_work_for(actor) as uow:
        window = await digest_window(uow)
        recipient = await digest_recipient(uow)
    assert recipient is not None

    # Получателя подменяем НА МЕНЕДЖЕРА: продуктовый резолвер выбирает
    # администратора, а предмет узла — граница видимости, и у корня дерева её
    # нет. Форма получателя при этом продуктовая, из того же запроса.
    hand = recipient.model_copy(update={"user_id": domain.manager.user_id})

    from datetime import UTC, datetime, timedelta

    from corecrm.app.queries.agent_metrics import MetricsWindow

    now = datetime.now(UTC)
    wide = MetricsWindow(since=now - timedelta(days=1), until=now + timedelta(days=1))
    assert window.since < wide.until  # окно продукта и окно узла говорят об одном

    numbers = await collect_digest(database, domain.tenant_id, hand, wide)

    assert numbers.reverted.among == 1, (
        f"в дайджесте менеджера {numbers.reverted.among} действий из трёх: содержимое "
        f"собрано под служебным актором, и письмо выносит невидимое (T-06-14-01)"
    )


def test_the_body_of_the_letter_names_both_halves_of_every_share(
    domain: Contour,
) -> None:
    """Письмо называет ОБА числа каждой доли — как и экран.

    Дайджест — тот же прибор, что секция «Как справляется», только доставленный
    почтой. Доля без знаменателя в письме такой же шум, как на экране, и
    проверяется это без базы: сборка текста — чистая функция.
    """
    from datetime import UTC, datetime

    from corecrm.app.queries.agent_metrics import (
        AgentMetric,
        AgentMetrics,
        Denominator,
        DigestRecipient,
    )

    moment = datetime(2026, 9, 1, tzinfo=UTC)
    numbers = AgentMetrics(
        since=moment,
        until=moment,
        reverted=AgentMetric(happened=3, among=17, denominator=Denominator.ACTIONS),
        edited=AgentMetric(happened=2, among=17, denominator=Denominator.ACTIONS),
        overridden=AgentMetric(happened=1, among=17, denominator=Denominator.ACTIONS),
        escalated=AgentMetric(happened=4, among=9, denominator=Denominator.RUNS),
        declined=AgentMetric(happened=5, among=6, denominator=Denominator.PROPOSALS),
    )
    text = render_digest(
        numbers,
        DigestRecipient(
            user_id=domain.admin.user_id, email=domain.admin.email, display_name="Пётр"
        ),
    )

    for happened, among in ((3, 17), (2, 17), (1, 17), (4, 9), (5, 6)):
        assert f"{happened} из {among}" in text, (
            f"в письме нет пары «{happened} из {among}»:\n{text}"
        )
    assert "Пётр" in text, "письмо не обращается к получателю по имени"


# ---------------------------------------------------------------------------
# Место в цикле и отсутствие второго дома
# ---------------------------------------------------------------------------


def test_the_digest_lives_in_the_same_loop_as_the_watchdog() -> None:
    """Второго планировщика фаза НЕ заводит — проверяется РАЗБОРОМ исходника.

    Предмет — не строка в тексте (докстрока, объясняющая правило, сделала бы
    гейт зелёным на объяснении: этот класс отказа фаза ловила дважды), а вызов
    внутри ТОЙ ЖЕ функции ``reconcile``, которая зовёт сверку зависших ходов и
    напоминания. Отдельный сервис под одно письмо в неделю пришлось бы отдельно
    поставлять, отдельно объяснять и отдельно чинить.
    """
    tree = ast.parse(Path(str(cli_module.__file__)).read_text("utf-8"))
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "reconcile":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name):
                    called.add(inner.func.id)

    assert "reconcile_stale_runs" in called, "функции reconcile больше нет — узел смотрит не туда"
    assert "send_the_digest" in called, (
        "дайджест не зовётся из цикла процесса агента: либо его нет, либо под него завели "
        "второй планировщик"
    )


def test_the_process_does_not_define_a_denominator_a_second_time() -> None:
    """Сборка дайджеста читает ЗАПРОС, а не собирает свой.

    Иначе «12 %» на экране и «12 %» в письме оказались бы про разное и не
    поспорили бы вслух. Читается РАЗОБРАННЫЙ исходник, а не текст файла.
    """
    literals = sql_literals(Path(str(cli_module.__file__)))
    for table in ("audit.change_log",):
        offenders = [text for text in literals if table in text]
        assert offenders == [], f"процесс сам читает {table}: {offenders}"


def test_both_outgoing_commands_pick_the_mailbox_by_the_same_rule() -> None:
    """Ящик выбирается ОДНИМ правилом у письма клиенту и у дайджеста.

    Проекции у запросов разные (дайджест не зеркалится в Sent и IMAP-координат
    не спрашивает), а ПРАВИЛО обязано быть одно: «первый включённый ящик
    тенанта, в порядке создания». Разойдись они — контур с двумя ящиками слал бы
    переписку с одного адреса, а отчёты с другого, и никто бы этого не заметил.

    Узел читает ОБА исходника: два правила выбора расходятся молча, потому что
    оба остаются верным SQL.
    """
    from corecrm.app.commands import digest_send, email_send

    for module in (email_send, digest_send):
        mailbox_sql = [
            text for text in sql_literals(Path(str(module.__file__))) if "app.mailbox" in text
        ]
        assert mailbox_sql, f"{module.__name__} не выбирает ящик вовсе"
        joined = " ".join(mailbox_sql)
        assert "where enabled" in joined, f"{module.__name__} шлёт с выключенного ящика"
        assert "order by created_at, id" in joined, (
            f"{module.__name__} выбирает ящик без порядка: «какой ящик отправляет» стало "
            f"бы зависеть от плана запроса"
        )


async def test_the_digest_refuses_a_recipient_who_is_not_there(
    database: Database,
    bus: CommandBus,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Получателя нет — команда отказывает НАЗВАННЫМ текстом, а не молча.

    Тихий успех здесь означал бы строку «дайджест отправлен» в бессрочном
    журнале при письме, которого не было.
    """
    from corecrm.app.bus import SubjectNotFound
    from corecrm.app.queries.agent_metrics import metrics_window

    a_mailbox(owner, domain)
    actor = agent_of(domain, agent_user)
    async with bus.unit_of_work_for(actor) as uow:
        window = await metrics_window(uow, days=7)
        from corecrm.app.queries.agent_metrics import agent_metrics as measure

        numbers = await measure(uow, window)

    with pytest.raises(SubjectNotFound) as refused:
        await bus.execute(
            SendDigest(recipient_user_id=uuid.uuid4(), metrics=numbers),
            actor,
            idempotency_key=f"digest-{uuid.uuid4()}",
        )
    assert str(refused.value) == RECIPIENT_UNKNOWN


async def test_reverting_a_sent_digest_is_refused_by_one_named_text(
    database: Database,
    bus: CommandBus,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Откат отправленного дайджеста отказывает — и отказывает НАЗВАННЫМ текстом.

    Докстрока «письмо не вернуть» не краснеет никогда, поэтому граница
    измеряется здесь. Прецедент дословный — ``email_send.py`` и его узел в
    ``test_revert.py``.

    **Текст назначен ЗАМЕРОМ, и замер опроверг план.** План ``06-14`` записал:
    «субъект ``user`` известен ``_TARGET_SQL``, значит путь отказа ровно один —
    по классу обратимости». Это неверно. ``revert_action``
    (``app/commands/action_revert.py``) отсеивает субъект по ВИДУ —
    ``target.subject_kind != "client"`` — ДО того, как посмотрит на класс
    обратимости и на реестр компенсаций, и отвечает ``SubjectNotFound``
    («такого действия нет»), а не ``NOT_REVERSIBLE``. ``_TARGET_SQL`` знает вид
    ``user`` ради ДРУГОГО вопроса — «виден ли субъект спрашивающему», — и на
    ветку отказа не влияет.

    Это ровно тот случай каталога холостых проб, который фаза уже разбирала на
    ``agent.policy_set`` (план ``06-04``, случай 2: «отказ приходит раньше и
    другим текстом»), поэтому предписанная планом проба срывом здесь НЕ
    ставится: объявление ``@compensates`` этот узел не покрасит — до реестра
    компенсаций дело не доходит. Класс обратимости мерит СОСЕДНИЙ узел
    (``test_the_digest_declares_no_compensation_and_the_registry_agrees``), и
    вот его та проба красит.

    **Положительный контроль в том же узле обязателен:** «404 на всё» —
    состояние, в котором узел зелен, ничего не проверяя. Поэтому рядом
    откатывается обычная заметка того же контура, и она обязана пройти.
    """
    from corecrm.app.bus import SubjectNotFound
    from corecrm.app.commands.action_revert import SUBJECT_NOT_FOUND as REVERT_NOT_FOUND
    from corecrm.app.commands.action_revert import RevertAction
    from corecrm.app.commands.client_add_note import AddClientNote
    from corecrm.domain.ids import ActionId, ClientId

    a_mailbox(owner, domain)
    actor = agent_of(domain, agent_user)
    await send_the_digest(database, bus, actor)
    rows = digest_actions(owner, domain.tenant_id)
    assert len(rows) == 1, f"дайджест не ушёл — узлу нечего откатывать: {rows}"
    action_id = int(rows[0][0])

    human = test_agent_shadow.human_actor_with_caps(
        domain.admin.user_id, domain.tenant_id, "action:revert", "note:create"
    )
    with pytest.raises(SubjectNotFound) as refused:
        await bus.execute(
            RevertAction(action_id=ActionId(action_id), subject_id=domain.admin.user_id),
            human,
            idempotency_key=f"revert-{uuid.uuid4()}",
        )
    assert str(refused.value) == REVERT_NOT_FOUND, (
        f"откат дайджеста отказал текстом {refused.value!r}. Ожидался тот же, которым "
        f"откат отвечает на несуществующий номер (D-18, правило 4)"
    )

    # Положительный контроль: механизм отката жив, отказ выше — про предмет.
    client_id = seed_client(owner, domain)
    written = await bus.execute(
        AddClientNote(client_id=ClientId(client_id), body="Заметка положительного контроля"),
        human,
        idempotency_key=f"note-{uuid.uuid4()}",
    )
    undone = await bus.execute(
        RevertAction(action_id=ActionId(written.action_id), subject_id=client_id),
        human,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert undone.outcome == "ok", (
        "обычный откат тоже не проходит — узел выше зелен по неверной причине"
    )
