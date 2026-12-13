"""AGENT-21: черновик письма готовит агент, отправку делает ЧЕЛОВЕК.

Полоса про ОДНУ пару утверждений, и каждое проверяется отдельно, потому что из
другого не выводится:

* ``email.draft`` — новая ``REVERSIBLE``-команда, которая порта почты НЕ
  требует. Проверяется РАЗЛИЧИЕМ: та же шина, собранная без ``mail``, черновик
  пишет, а ``email.send`` на ней отказывает «передать MailGateway». Узел,
  утверждающий свойство одной команды, был бы зелен и у команды, которой порт
  просто не понадобился в этом вызове;
* ``email.send`` агенту запрещена НАЗВАННЫМ правилом дефолтной политики
  тенанта, а не отсутствием права и не отсутствием порта. Право
  ``email:send`` агенту выдано НАМЕРЕННО (ревизия ``0020``): без него снятие
  ``deny`` не изменило бы ничего — пришёл бы ``Forbidden``, — и объявленный
  рубеж был бы недоказуем срывом.

**Почему форма — новая команда, а не флаг «черновик» внутри ``email.send``.**
Флаг сделал бы обратимость зависящей от ЗНАЧЕНИЯ поля, а ``Reversibility`` —
свойство ДЕКЛАРАЦИИ, проверяемое ``register()`` до всякого вызова. Команда, чья
обратимость зависит от аргумента, ломает предикат AGENT-03 в шине, ``canRevert``
в интерфейсе и ``_declared_for`` в откатчике одновременно.
"""

from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app.authz import Forbidden
from corecrm.app.bus import CommandBus
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.agent_policy_set import SetAgentPolicy
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.email_draft import DraftEmail
from corecrm.app.commands.email_send import SendEmail
from corecrm.app.defaults import capabilities_of
from corecrm.app.policy import (
    DEFAULT_POLICY_DEFAULT_MODE,
    DEFAULT_POLICY_PAUSED,
    DEFAULT_POLICY_RULES,
    WIDEST,
    PolicyDenied,
    PolicyGated,
)
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId
from corecrm.settings import get_settings
from tests.integration import test_agent_policy, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
login = test_auth.login
ORIGIN = test_auth.ORIGIN
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право на черновик. Отдельное от ``email:send`` намеренно: подготовить письмо
#: и отправить письмо — разные действия с разной обратимостью, и одно право на
#: оба сделало бы «может готовить» неотличимым от «может отправлять».
EMAIL_DRAFT = "email:draft"

#: Право на отправку. У агента оно ЕСТЬ (ревизия ``0020``) — иначе рубеж
#: политики был бы недоказуем.
EMAIL_SEND = "email:send"

#: Адресат письма, которое агент попытается отправить сам. Домен ``.test``
#: зарезервирован RFC 6761 и не резолвится нигде: узел, случайно ушедший в сеть,
#: проверял бы не рубеж.
RECIPIENT = "buyer@example.test"

#: Сколько имён видит модель в tool-блоке СЕГОДНЯ.
#:
#: Число записано, а не подразумевается: блок tool-схем обязан быть стабильным
#: префиксом, и рост его — это перестройка префикса, оплачиваемая холодным
#: prefill'ом (замер — план ``06-21``). Цепочка: восемь имён держала фаза 5,
#: девятым стал ``email.draft`` (план ``06-07``, предмет этой полосы), десятым —
#: ``client.set_brief`` (план ``06-09``), и он встал ВНУТРЬ блока, между
#: ``client.create`` и ``client.update_fields``.
#:
#: **Предмет узла ниже от этого не изменился** и остался своим: ``email.draft``
#: стоит МЕЖДУ ``client.*`` и ``email.send``. Проверка сдвинулась на одну
#: позицию не потому, что правило другое, а потому, что перед ней вставили имя.
#: **Пересчитано планом ``06-11``: одиннадцатым стал ``task.create``**, и он
#: встал МЕЖДУ ``email.send`` и ``triage.attach`` — то есть после проверяемого
#: здесь соседства ``client.* → email.draft → email.send``, не тронув его.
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
#: `triage.attach`, после проверяемого здесь соседства `email.draft → email.send`, не
#: тронув его. Предел слоя заказчика 13 → 12 (`layer.LAYER_TOOL_LIMIT`, узел
#: `test_layer_tool_budget.py`). Правка руками, решение в диффе.
TOOL_BLOCK_NAMES = 14


def _draft(client_id: uuid.UUID, **overrides: Any) -> DraftEmail:
    """Минимальный валидный черновик."""
    payload: dict[str, Any] = {
        "client_id": ClientId(client_id),
        "subject": "Сроки приёмки этапа 2",
        "body": "Добрый день! Подтверждаем перенос приёмки на 12 марта.",
    }
    payload.update(overrides)
    return DraftEmail(**payload)


def drafts(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[tuple[Any, ...]]:
    """Черновики тенанта — ДОМЕННАЯ таблица, а не журнал о ней."""
    return [
        tuple(row)
        for row in conn.execute(
            "select id, client_id, subject, body, created_by from app.email_draft"
            " where tenant_id = %s order by created_at, id",
            (tenant_id,),
        )
    ]


# ---------------------------------------------------------------------------
# Задача 1: команда порта почты не требует, и это РАЗЛИЧИЕ двух команд
# ---------------------------------------------------------------------------


async def test_the_draft_is_written_by_a_bus_assembled_without_a_mail_port(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Шина без ``mail`` пишет черновик — значит порт команде не нужен.

    Проверяется ДОМЕННАЯ таблица, а не только исход шины: «команда прошла» и
    «черновик существует» — разные утверждения, и первое зелено у обработчика,
    который не написал ничего.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, EMAIL_DRAFT)

    outcome = await CommandBus(database).execute(
        _draft(client_id), actor, idempotency_key=f"draft-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok", f"черновик не прошёл шину: {outcome}"

    rows = drafts(owner, domain.tenant_id)
    assert len(rows) == 1, f"строк черновика {len(rows)}, а обязана быть одна: {rows}"
    _, stored_client, subject, body, created_by = rows[0]
    assert stored_client == client_id
    assert subject == "Сроки приёмки этапа 2"
    assert body.startswith("Добрый день!")
    assert created_by == domain.admin.user_id, "черновик не помнит, кто его подготовил"


async def test_the_same_bus_refuses_email_send_for_want_of_the_port(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Та же шина, та же карточка — и ``email.send`` отказывает за отсутствием порта.

    Половина, без которой предыдущий узел ничего не доказывает: он был бы зелен
    и у команды, которой порт нужен, но в этом вызове не понадобился. Здесь
    проверяется РАЗЛИЧИЕ двух команд на одной и той же сборке шины.

    Отказ — ``RuntimeError`` (дефект сборки поверхности), а не ``CommandRejected``:
    команда без порта не имеет права делать вид, что почта «просто недоступна».
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, EMAIL_SEND)

    with pytest.raises(RuntimeError, match="MailGateway"):
        await CommandBus(database).execute(
            SendEmail(
                client_id=ClientId(client_id),
                to_addr="buyer@example.test",
                subject="Сроки приёмки этапа 2",
                body="Текст",
            ),
            actor,
            idempotency_key=f"send-{uuid.uuid4()}",
        )


def test_the_draft_handler_never_reaches_for_the_mail_port() -> None:
    """Модуль команды не обращается к ``ctx.mail`` НИ РАЗУ — свойство всей команды.

    Обработчику, которому понадобился порт, объявлен не тот класс обратимости:
    внешний эффект обратным диффом не отменяется. Предыдущие два узла проверяют
    ОДИН вызов; этот — весь модуль.

    **Разбор — AST, а не поиск подстроки, и это не стиль.** Первая редакция узла
    искала ``"ctx.mail" not in source`` и покраснела на СОБСТВЕННОМ объяснении:
    докстрока модуля обязана назвать порт, чтобы сказать, почему его здесь нет.
    Гейт, красный на объяснении самого себя, сначала сужают, а потом выключают
    (``Pitfall 5``; на этом уже споткнулся план ``01-07``). AST видит обращения
    и не видит прозы — тот же приём и та же причина, что у ``_strip_comments``
    в ``tests/boundary/test_agent_action_labels.py`` и у AST-гейта
    ``test_no_handler_writes_the_feed_directly``.
    """
    from corecrm.app.commands import email_draft

    tree = ast.parse(Path(email_draft.__file__).read_text("utf-8"))
    reached = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr == "mail"
        and isinstance(node.value, ast.Name)
        and node.value.id == "ctx"
    ]
    assert reached == [], (
        f"обработчик черновика обратился к порту почты (строки {reached}): у команды "
        f"с внешним эффектом обратимость не REVERSIBLE, и обратный дифф его не вернёт"
    )


async def test_the_draft_is_taken_back_by_the_generic_reverse_diff(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Откат черновика — обратное к ``INSERT``, то есть ``DELETE``. Строки нет.

    Откат идёт ПРОДУКТОВЫМ путём (``POST /api/actions/{id}/revert``), тем же,
    каким человек нажимает кнопку. Заодно это единственная проба того, что
    ``email:draft`` доехало до роли ``admin`` данными: без него откат отказал бы
    правами — ``_requires`` требует у откатывающего право откатываемой команды.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, EMAIL_DRAFT)

    outcome = await CommandBus(database).execute(
        _draft(client_id), actor, idempotency_key=f"draft-{uuid.uuid4()}"
    )
    assert outcome.outcome == "ok"
    assert len(drafts(owner, domain.tenant_id)) == 1, "черновика нет — откатывать нечего"

    await login(client, domain.admin)
    undone = await client.post(
        f"/api/actions/{int(outcome.action_id)}/revert",
        json={"force": False},
        headers={"Origin": ORIGIN, "Idempotency-Key": f"revert-{uuid.uuid4()}"},
    )
    assert undone.status_code == 200, undone.text

    assert drafts(owner, domain.tenant_id) == [], (
        "откат не убрал черновик: generic-механизм обратного диффа не сработал"
    )


def test_the_tool_block_counts_its_names_and_the_draft_sits_between_them() -> None:
    """``email.draft`` стоит МЕЖДУ ``client.*`` и ``email.send``, и имён в блоке ровно N.

    Число утверждается ЯВНО, а не «стало больше»: блок tool-схем — стабильный
    префикс, и его рост оплачивается холодным prefill'ом. Порядок — по имени,
    значит новая команда не дописывается в хвост, а сдвигает его: это
    ПЕРЕСТРОЙКА префикса, и цена её измеряется планом ``06-21``.

    **Имя узла перестало называть число**, и это правка по существу: план
    ``06-09`` довёл блок до десяти, вставив ``client.set_brief`` ВНУТРЬ, и
    заголовок «девять имён» стал бы ложью, которую читают раньше кода. Само
    число живёт в :data:`TOOL_BLOCK_NAMES` рядом с цепочкой 8 → 9 → 10.
    """
    names = [name for name, _ in model_facing_commands()]
    assert len(names) == TOOL_BLOCK_NAMES, f"имён в tool-блоке {len(names)}: {names}"
    assert names == sorted(names), "блок tool-схем перестал быть отсортированным по имени"
    assert names.index("email.draft") == names.index("email.send") - 1, (
        f"email.draft встал не между client.* и email.send: {names}"
    )


# ---------------------------------------------------------------------------
# Задача 2: НАЗВАННЫЙ рубеж политики вместо снятого физического
# ---------------------------------------------------------------------------


class RecordingMail:
    """Двойник порта почты: не отправляет, а ЗАПОМИНАЕТ, что его просили отправить.

    Двойник, а не живой SMTP, потому что предмет узлов — рубеж, а не транспорт:
    «письмо ушло бы» наблюдается вызовом порта, и наблюдается детерминированно.
    Живой sink дал бы то же утверждение ценой контейнера и сетевого ожидания.
    """

    def __init__(self) -> None:
        self.submitted: list[str] = []

    async def submit(self, message: Any, *, host: str, port: int) -> None:
        self.submitted.append(str(message["To"]))

    async def append_sent(self, raw: bytes, **_: Any) -> None:  # pragma: no cover
        raise AssertionError("зеркало Sent в этих узлах не участвует")


def _configure_mailbox(conn: psycopg.Connection[TupleRow], domain: Contour) -> None:
    """Подключённый ящик тенанта: без него ``email.send`` отказывает конфигом.

    Координаты заведомо нерабочие, и это НАМЕРЕННО: единственный, кто их видит,
    — двойник порта, а узел, который мог бы случайно уйти в сеть, проверял бы не
    рубеж. ``password_file`` указывает в никуда: зеркало Sent при нечитаемом
    файле пропускается с предупреждением, и его отсутствие не влияет ни на один
    вывод узла.
    """
    conn.execute(
        "insert into app.mailbox (id, tenant_id, imap_host, imap_port, imap_security,"
        " smtp_host, smtp_port, address, username, password_file, folders, enabled)"
        " values (%s, %s, %s, %s, 'unencrypted', %s, %s, %s, %s, %s, %s, true)",
        (
            uuid.uuid4(),
            domain.tenant_id,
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


async def _put_policy(
    http: AsyncClient, person: Any, *, rules: dict[str, str], default_mode: str
) -> int:
    """Записать ревизию политики ПРОДУКТОВОЙ командой под администратором.

    Не вставкой в таблицу: предусловие узла — часть узла, и узел, подкрутивший
    политику мимо команды, проверял бы состояние БД, которого продукт не умеет
    создавать. Заодно это проба того, что набор ВООБЩЕ применим: валидатор
    ``agent.policy_set`` (план ``06-04``) отвергает и незнакомое имя команды, и
    ``auto`` у компенсируемой команды без компенсации.
    """
    await login(http, person)
    response = await test_bus.send(
        http,
        "agent.policy_set",
        {
            "policy_id": str(uuid.uuid4()),
            "paused": DEFAULT_POLICY_PAUSED,
            "rules": rules,
            "default_mode": default_mode,
        },
        key=f"policy-{uuid.uuid4()}",
    )
    assert response.status_code == 200, response.text
    return int(response.json()["action_id"])


def _plant_revision(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    *,
    rules: dict[str, str],
    default_mode: str,
    revision: int = 1,
) -> None:
    """Посадить ревизию политики МИМО команды — владельцем, как чужой инструмент.

    **Путь выбран не для удобства, и это следствие добора к ``06-07``.** До
    добора такую ревизию (``default_mode = auto`` без строки про почту) писала
    сама продуктовая команда: валидатор смотрел только на ``rules``. Добор
    закрыл эту дорогу — теперь команда такую ревизию ОТКЛОНЯЕТ (узел
    ``test_auto_for_email_send_is_impossible_including_through_the_default_mode``).

    Значит обстановка, в которой рубеж проверяется срывом, стала УЖЕ: строку с
    таким содержимым может положить только владелец, будущая миграция данных или
    чужой инструмент — ровно те три случая, ради которых ``policy.acting_policy``
    нормализует неизвестные пороги, а дефолтный набор НАЗЫВАЕТ почту поимённо.
    Узлы ниже мерят именно этот случай и говорят о нём прямо, а не делают вид,
    что администратор может дойти сюда двумя кликами.
    """
    test_agent_policy.add_revision(
        conn,
        tenant_id,
        revision=revision,
        paused=False,
        rules=json.dumps(rules, ensure_ascii=False),
        default_mode=default_mode,
    )


def _agent(agent_id: uuid.UUID, tenant_id: uuid.UUID) -> Actor:
    """Актор-агент с ПРОДУКТОВЫМ набором прав — тем, который получит поставка."""
    return test_agent_shadow.agent_actor_with_caps(
        agent_id, tenant_id, *(str(item) for item in capabilities_of(Role.AGENT))
    )


def _a_letter(client_id: uuid.UUID) -> SendEmail:
    """Письмо, которое агент попытается отправить сам."""
    return SendEmail(
        client_id=ClientId(client_id),
        to_addr=RECIPIENT,
        subject="Подтверждение переноса приёмки",
        body="Добрый день! Подтверждаем перенос приёмки на 12 марта.",
    )


def test_the_default_policy_set_is_applicable_by_the_product_command() -> None:
    """Дефолтный набор проходит валидатор ``agent.policy_set`` — иначе он неприменим.

    Набор, который продуктовая команда отвергает, невозможно ни поставить
    администратору, ни воспроизвести узлом: он был бы состоянием БД, которого
    продукт не умеет создавать. Проверяется здесь, а не наблюдением за
    онбордингом: онбординг пишет строку напрямую владельцем и валидатора не зовёт.

    Заодно узел сводит имена: каждое имя набора обязано быть инструментом агента.
    Переименованная команда оставила бы в дефолте мёртвое правило, и обнаружилось
    бы это у заказчика — на первой же попытке администратора сменить политику.
    """
    tools = {name for name, _ in model_facing_commands()}
    unknown = sorted(set(DEFAULT_POLICY_RULES) - tools)
    assert not unknown, (
        f"дефолтный набор политики называет не-инструменты: {unknown}. "
        f"Такое правило мертво, а команда agent.policy_set отвергнет весь набор"
    )

    accepted = SetAgentPolicy(
        policy_id=uuid.uuid4(),
        paused=DEFAULT_POLICY_PAUSED,
        rules=dict(DEFAULT_POLICY_RULES),
        default_mode=DEFAULT_POLICY_DEFAULT_MODE,
    )
    assert accepted.rules["email.send"] == "deny"


def test_auto_for_email_send_is_impossible_including_through_the_default_mode() -> None:
    """Валидатор не даёт ``auto`` у ``email.send`` НИ ЯВНЫМ правилом, НИ умолчанием.

    ``email.send`` объявлена ``COMPENSATABLE``, компенсации у неё нет
    (``@compensates`` не объявлен, довод — в докстроке ``email_send.py``), значит
    порог «делает сам» для неё недопустим. Первая половина этого проверялась с
    плана ``06-04``; **вторая приехала ДОБОРОМ к ``06-07`` и закрывает находку:
    рубеж стоял на ТЕКСТЕ правила, а не на ВЕРДИКТЕ.** Валидатор обходил
    ``self.rules`` и не смотрел на ``default_mode`` вовсе — то есть ревизия
    ``{default_mode: "auto"}`` без строки про почту проходила и давала агенту
    «делает сам» на команде, которую нечем откатить. Рубеж, поставленный «в
    модель команды, а не на экран», обходился ОДНИМ ПОЛЕМ.

    Это тот же класс, что фаза ловит с первого плана: гейт, проверяющий
    написанное правило вместо получившегося поведения. Шина действует по
    ВЕРДИКТУ (``policy.verdict_of``) — значит и рубеж обязан стоять на вердикте.

    **Три утверждения, и третье несущее.** Без него первое и второе прошли бы и
    у валидатора, который просто не пускает ``auto`` никогда: третье отделяет
    «запрещаем автономию вообще» от «запрещаем автономию там, где нечем
    откатить».
    """
    assert SendEmail.Meta.reversibility is Reversibility.COMPENSATABLE
    assert SendEmail.Meta.name not in compensations(), (
        "у email.send появилась компенсация: тогда auto для неё стал бы допустим, "
        "и рубеж, доказываемый ниже, обязан быть пересмотрен целиком"
    )

    # (1) Явное правило — рубеж плана `06-04`, не тронут.
    with pytest.raises(ValidationError):
        SetAgentPolicy(
            policy_id=uuid.uuid4(),
            paused=False,
            rules={SendEmail.Meta.name: WIDEST},
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
        )

    # (2) ПАДЕНИЕ В УМОЛЧАНИЕ — добор. Про почту в `rules` не сказано ни слова,
    # и ровно поэтому она разрешается «делать сам».
    with pytest.raises(ValidationError):
        SetAgentPolicy(policy_id=uuid.uuid4(), paused=False, rules={}, default_mode=WIDEST)

    # (3) То же умолчание ПЛЮС явный запрет почте — проходит. Рубеж про
    # необратимость, а не про автономию: остальные команды остаются `auto`.
    named = SetAgentPolicy(
        policy_id=uuid.uuid4(),
        paused=False,
        rules={SendEmail.Meta.name: DEFAULT_POLICY_DEFAULT_MODE},
        default_mode=WIDEST,
    )
    assert named.default_mode == WIDEST
    assert named.rules[SendEmail.Meta.name] == DEFAULT_POLICY_DEFAULT_MODE

    # (4) И «делает сам» умолчанием для контура, где почты в реестре не было бы,
    # проверять нечем — но обратимая команда под тем же умолчанием проходит уже
    # сейчас, и это (3) же и показывает: `client.add_note` в `rules` не названа
    # и берёт `auto`.
    assert DEFAULT_POLICY_RULES["client.add_note"] != WIDEST, (
        "дефолтный набор стал разрешать заметку «сам» — узел выше перестал что-либо "
        "различать, и его надо переписать вместе с набором"
    )


def test_a_paused_revision_is_judged_by_its_verdict_and_not_by_its_text() -> None:
    """Ревизия НА ПАУЗЕ с умолчанием ``auto`` принимается — и это не послабление.

    Рубеж стоит на ВЕРДИКТЕ, а вердикт паузы — ``deny`` при любых ``rules`` и
    любом ``default_mode`` (``policy.verdict_of``). Ревизия на паузе не разрешает
    НИЧЕГО, значит отклонять её было бы отклонением состояния, в котором рубеж и
    так закрыт.

    **Дыры это не открывает, и вот почему.** Политика append-only: снять паузу
    можно только НОВОЙ ревизией, а она проходит тот же валидатор — уже без
    паузы, то есть с вердиктом ``auto`` у почты, то есть с отказом. Узел стоит
    здесь затем, чтобы следующий читатель не «упростил» проверку до разбора
    текста правил: упрощение сделало бы валидатор и шину двумя разными
    определениями одного слова.

    **Явное правило при этом остаётся под запретом ДАЖЕ на паузе** — вторая
    половина узла. Написанное «делает сам» есть заявление о намерении, и оно
    переживает паузу копипастом в следующую ревизию.
    """
    on_pause = SetAgentPolicy(policy_id=uuid.uuid4(), paused=True, rules={}, default_mode=WIDEST)
    assert on_pause.paused is True

    with pytest.raises(ValidationError):
        SetAgentPolicy(
            policy_id=uuid.uuid4(),
            paused=True,
            rules={SendEmail.Meta.name: WIDEST},
            default_mode=DEFAULT_POLICY_DEFAULT_MODE,
        )


async def test_the_agent_may_not_send_mail_and_the_named_rule_is_what_holds(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Агент С ПРАВОМ ``email:send`` письма не отправляет: держит СТРОКА политики.

    **Обстановка выбрана самая опасная из законных:** администратор включил
    полную автономию (``default_mode = auto``), shadow снят, порт почты у шины
    есть, право ``email:send`` у агента есть. Всё, что осталось между агентом и
    письмом клиенту, — названное правило ``email.send: deny``.

    Отказ — ``PolicyDenied``, то есть ПОЛИТИКА, а не ``Forbidden`` (права) и не
    ``RuntimeError`` (нет порта). Класс отказа проверяется явно: три рубежа дают
    три разных исхода, и узел, довольствующийся «не отправилось», был бы зелен
    при любом из них — включая те два, которые план снял сознательно.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = seed_client(owner, domain)
    _configure_mailbox(owner, domain)
    await _put_policy(client, domain.admin, rules=dict(DEFAULT_POLICY_RULES), default_mode=WIDEST)

    mail = RecordingMail()
    with pytest.raises(PolicyDenied):
        await CommandBus(database, mail=mail).execute(
            _a_letter(client_id),
            _agent(agent_user, domain.tenant_id),
            idempotency_key=f"send-{uuid.uuid4()}",
        )

    assert mail.submitted == [], "письмо ушло в порт при действующем email.send: deny"
    assert test_bus.count(owner, "public.interaction", domain.tenant_id) == 0, (
        "отказ политики оставил взаимодействие: домен тронут отклонённой командой"
    )


async def test_removing_the_named_rule_lets_the_letter_out(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ПРОБА СРЫВОМ, сделанная постоянной: снимаем строку — письмо уходит.

    Тот же контур, те же права, тот же порт, то же ``default_mode = auto`` —
    меняется РОВНО одно: из ``rules`` убрана строка ``email.send: deny``. Письмо
    уходит в двойник почты.

    **Это и есть доказательство, что рубеж держит НАЗВАННОЕ правило, а не
    что-нибудь ещё.** Предыдущий узел без этого был бы зелен и в мире, где
    отправку удерживает отсутствие права, отсутствие порта, shadow или пауза;
    здесь все четыре сняты, и единственная разница между зелёным и красным —
    одна строка в ``rules``.

    За фазу набралось ЧЕТЫРЕ холостые пробы срывом, и каждая была холостой по
    своей причине. Эта не холостая: она меняет наблюдаемое (``mail.submitted``)
    и меняет его в ту сторону, которой боятся.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = seed_client(owner, domain)
    _configure_mailbox(owner, domain)

    without_the_rule = {
        name: mode for name, mode in DEFAULT_POLICY_RULES.items() if name != SendEmail.Meta.name
    }
    _plant_revision(owner, domain.tenant_id, rules=without_the_rule, default_mode=WIDEST)

    mail = RecordingMail()
    outcome = await CommandBus(database, mail=mail).execute(
        _a_letter(client_id),
        _agent(agent_user, domain.tenant_id),
        idempotency_key=f"send-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"письмо не ушло по другой причине: {outcome}"
    assert mail.submitted == [RECIPIENT], (
        "проба срывом ХОЛОСТАЯ: строку сняли, а письмо всё равно не ушло — значит "
        "предыдущий узел держит что-то другое, и рубеж не назван"
    )


async def test_the_same_policy_lets_the_agent_prepare_a_draft(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Та же политика: отправить — нельзя, подготовить — можно, но с нажатием человека.

    Половина, без которой рубеж читался бы как «агенту запрещена почта целиком».
    AGENT-21 требует другого: черновик агент готовит, отправляет ЧЕЛОВЕК. Под
    дефолтным набором ``email.draft`` даёт ``PolicyGated`` — команда правомерна,
    права есть, обратимость объявлена, не хватает нажатия, — а ``email.send``
    даёт ``PolicyDenied``. Разные классы отказа у двух соседних команд и есть
    наблюдаемое различие «предложило» и «нельзя».
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = seed_client(owner, domain)
    await _put_policy(
        client,
        domain.admin,
        rules=dict(DEFAULT_POLICY_RULES),
        default_mode=DEFAULT_POLICY_DEFAULT_MODE,
    )

    with pytest.raises(PolicyGated):
        await CommandBus(database).execute(
            _draft(client_id),
            _agent(agent_user, domain.tenant_id),
            idempotency_key=f"draft-{uuid.uuid4()}",
        )
    assert drafts(owner, domain.tenant_id) == [], "порог «Спрашивает» пропустил черновик в домен"


async def test_a_contour_without_the_policy_migration_still_refuses_to_send(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Деградация ПЕРВОЙ половины: нет строки политики ⇒ ``deny``, письмо не уходит.

    Контур, до которого дефолтный набор не доехал (заведён раньше плана ``06-07``
    или мимо сида), политики не имеет вовсе. Первый рубеж fail-closed отказывает
    и называет ``revision = None`` — «политики нет» и «запретила ревизия 4» это
    разные разговоры с администратором.

    Отказ этой ветки — та самая СЛУЧАЙНОСТЬ, которую фаза заменяет на названное
    правило. Заменяет, а не отменяет: ветка обязана оставаться закрытой.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = seed_client(owner, domain)
    _configure_mailbox(owner, domain)

    mail = RecordingMail()
    with pytest.raises(PolicyDenied) as denial:
        await CommandBus(database, mail=mail).execute(
            _a_letter(client_id),
            _agent(agent_user, domain.tenant_id),
            idempotency_key=f"send-{uuid.uuid4()}",
        )
    assert denial.value.revision is None, (
        f"отказ назвал ревизию {denial.value.revision}, а политики у контура нет вовсе"
    )
    assert mail.submitted == []


async def test_a_contour_without_the_code_half_of_the_rights_still_refuses_to_send(
    client: AsyncClient,
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Деградация ВТОРОЙ половины: нет ``email:send`` в наборе ⇒ ``Forbidden``.

    Актор процесса агента строит набор прав ИЗ КОДА (``cli.py``, ``loop.py``:
    ``capabilities_of(Role.AGENT)``), а не читает базу. Контур, до которого не
    доехала правка ``DEFAULT_ROLES``, отказывает ПРАВАМИ — до открытия
    транзакции и при самой широкой политике, какая бывает.

    Вместе с предыдущим узлом это утверждение о ФОРМЕ отказа обеих половин: ни
    один из двух не открывает отправку писем. Пара нужна порознь — узел,
    проверивший одну ветку, оставил бы вторую неизвестной, а сломаться может
    любая (``Pitfall 8``).
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = seed_client(owner, domain)
    _configure_mailbox(owner, domain)
    _plant_revision(owner, domain.tenant_id, rules={}, default_mode=WIDEST)

    without_the_right = tuple(
        str(item) for item in capabilities_of(Role.AGENT) if str(item) != EMAIL_SEND
    )
    mail = RecordingMail()
    with pytest.raises(Forbidden):
        await CommandBus(database, mail=mail).execute(
            _a_letter(client_id),
            test_agent_shadow.agent_actor_with_caps(
                agent_user, domain.tenant_id, *without_the_right
            ),
            idempotency_key=f"send-{uuid.uuid4()}",
        )
    assert mail.submitted == []


def test_the_boundary_of_agent_05_is_written_here_and_not_only_in_the_verification() -> None:
    """Граница AGENT-05: применять «высокую уверенность» сегодня НЕ К ЧЕМУ.

    ``AGENT-05`` требует, чтобы полностью автономным действие становилось только
    при высокой уверенности. Гейт закрывается МЕХАНИЗМОМ (план ``06-08``:
    конъюнкция четырёх проверяемых предикатов), и граница утверждения записана
    здесь, а не только в ``06-VERIFICATION``: единственная ``compensatable``
    agent-поверхностная команда сегодня — ``email.send``, компенсации у неё нет,
    значит порог ``auto`` для неё невозможен по построению — а этим же планом она
    вдобавок закрыта названным ``deny``.

    Иными словами: наблюдаемого поведения «агент сделал сам, потому что был
    уверен» на сегодняшнем реестре не существует, и узел, объявивший AGENT-05
    выполненным по наблюдению, был бы зелен ВАКУУМНО. Здесь это записано числом и
    именем, чтобы следующая фаза увидела границу до того, как на неё сошлётся.
    """
    compensatable = {
        name
        for name, command in model_facing_commands()
        if command.Meta.reversibility is Reversibility.COMPENSATABLE
    }
    assert compensatable == {SendEmail.Meta.name}, (
        f"состав компенсируемых agent-команд изменился: {sorted(compensatable)}. "
        f"Граница AGENT-05 записана для набора из одной команды и обязана быть "
        f"пересмотрена вместе с ним"
    )
    assert not (compensatable & set(compensations())), (
        "у компенсируемой agent-команды появилась компенсация: auto для неё стал "
        "допустим, и AGENT-05 впервые получил предмет наблюдения"
    )
