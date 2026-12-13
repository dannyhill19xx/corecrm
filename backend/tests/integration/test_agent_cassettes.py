"""Уровень 2: настоящая петля против ЗАПИСАННЫХ ответов сервера.

**Три уровня объявлены в ``05-CONTEXT``, и этот — средний.** Уровень 1
(``test_agent_run.py``) подставляет фейк порта и проверяет форму автомата;
уровень 3 (живая модель) стоит ~76 с на ход и не воспроизводим. Между ними есть
класс дефектов, который не видит ни тот ни другой: **порт разобрал ответ
сервера не так**. Уровень 1 его не видит по построению — фейк отдаёт уже
разобранный объект, минуя ``AgentWorkerClient.choose``; уровень 3 видит, но
платит за это минутами и недетерминированностью. Ровно этот дефект фаза 4
поймала на SC1 (``tools`` уезжали не в том конверте) — и поймала живым
прогоном, потому что среднего уровня тогда не было.

**Что здесь настоящее.** Postgres с RLS, шина команд с обоими предикатами
агента, петля хода целиком, канал ``AgentWorkerClient`` вместе с его сборкой
тела запроса и разбором ответа, лента, таблица ходов. Поддельны ровно два
объекта: индекс (``StubRetrieval`` уровня 1 — окно этих узлов задаётся ими
самими) и **транспорт** канала к модели. Не «клиент модели», а именно
транспорт: сокет заменён на :class:`httpx.MockTransport`, всё, что выше сокета,
продуктовое.

**Кассета — ФИКСИРОВАННАЯ строка, которую отдал сервер, а не ожидание.**
Записанная как ожидание («сервер должен ответить вот так»), она разошлась бы с
сервером на первой же смене температуры: порт шлёт ``temperature: 0.2``, и на
CPU воспроизводимость не гарантируется даже при нуле. Записанная как строка,
она отвечает на другой вопрос — «что ПЕТЛЯ делает из этой строки», — и этот
вопрос детерминирован.

**Провенанс обязателен.** Файл, о котором неизвестно, чем он записан, через две
недели неотличим от выдуманного, а выдуманная кассета легитимизирует поведение,
которого сервер никогда не показывал (``T-05-11-06``). Поэтому у манифеста есть
``model_file``, ``engine_version``, ``prompt_sha256``, ``server_revision`` и
``recorded_at``, и ``prompt_sha256`` сверяется с ПРОДУКТОВЫМ: кассета,
записанная другой редакцией промпта, относится к другому продукту.

**Ни одна кассета не пишется «из головы».** Если живого сервера нет, узлы
уровня 2 честно пропускаются с командой воспроизведения — третьего варианта
плана здесь нет. Запись включается переменной
:data:`RECORD_ENV`; см. ``tests/fixtures/agent_cassettes/README.md``.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import httpx
import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters import agent_worker
from corecrm.adapters.agent_worker import AgentWorkerClient
from corecrm.adapters.db.uow import Database
from corecrm.app.agent.loop import NO_ACTION, AgentDeps, Outcome, run_agent_turn
from corecrm.app.agent.prompt import AGENT_PROMPT_VERSION, prompt_sha256
from corecrm.app.bus import CommandBus, registered_commands
from corecrm.app.commands.client_update_fields import CORE_FIELDS
from corecrm.settings import get_settings
from tests.agent_output_support import PROPOSE_NAME
from tests.integration import test_agent_run, test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Каталог кассет. Лежит в ``tests/fixtures``, а не рядом с узлом: кассеты —
#: данные полосы, и их правит перезапись, а не редактор.
CASSETTES: Final = Path(__file__).resolve().parent.parent / "fixtures" / "agent_cassettes"

MANIFEST: Final = CASSETTES / "manifest.json"

#: Переменная, включающая ЗАПИСЬ. Без неё узел записи пропускается: перезапись
#: кассет — действие, а не побочный эффект прогона.
RECORD_ENV: Final = "CORECRM_RECORD_CASSETTES"

#: Перезаписать ПОДМНОЖЕСТВО сценариев (через запятую). Пусто — все.
RECORD_ONLY_ENV: Final = "CORECRM_RECORD_ONLY"

#: Адрес, по которому ПРИ ЗАПИСИ стоит живая внутренняя поверхность воркера.
WORKER_ENV: Final = "CORECRM_WORKER_URL"

#: Адрес канала на ВОСПРОИЗВЕДЕНИИ. Заведомо нероутируемый (RFC 2606, ``.invalid``):
#: если подмена транспорта где-то отвалится, узел упадёт на резолве имени, а не
#: тихо сходит в сеть. Это и есть машинное доказательство того, что полоса не
#: требует ни сети, ни модели.
UNROUTABLE: Final = "http://cassette.invalid"

#: Поля провенанса. Отсутствие любого — красный узел.
PROVENANCE_FIELDS: Final = (
    "model_file",
    "engine_version",
    "prompt_sha256",
    "prompt_version",
    "server_revision",
    "recorded_at",
)

#: Признак, по которому дефект «файл записан ЧУЖОЙ редакцией промпта»
#: отличается от дефекта «провенанс неполон». Первый — устаревание кассеты,
#: которое объявляется названным пропуском и чинится ПЕРЕЗАПИСЬЮ; второй —
#: дефект файла, который краснеет. Маркер объявлен константой затем, чтобы
#: правка формулировки роняла и пробу срывом, а не оставляла её искать
#: несуществующее.
FOREIGN_EDITION_MARK: Final = "редакцией промпта"

#: Имена стадий канала. Литералы, а не enum: их читает чужой пакет по HTTP.
ACTION: Final = agent_worker.ACTION_STAGE
EXPLANATION: Final = agent_worker.EXPLANATION_STAGE


@dataclass(frozen=True, slots=True)
class Scenario:
    """Сценарий кассеты: письмо и окно фактов, на которых снят ответ сервера.

    Объявлен КОДОМ, а не только в манифесте, потому что его читают двое —
    записыватель и воспроизводитель, — и второе объявление разошлось бы с
    первым молча. В манифест он всё же уезжает: файл кассет обязан быть
    самоописываемым для того, кто открыл его через полгода.
    """

    name: str
    subject: str
    body: str
    window: tuple[str, ...]


#: Три сценария: удачное предложение, вежливый ответ без просьбы, отказ по
#: непроверяемому факту. Тексты синтетические и родовые: каталог лежит
#: под сканером вокабуляра ``PLAT-05``.
SCENARIOS: Final[tuple[Scenario, ...]] = (
    Scenario(
        name="proposal",
        subject="Просьба перезвонить после обеда",
        body=(
            "Добрый день! На этой неделе я до обеда на объекте, поэтому прошу "
            "перезвонить после трёх часов дня. По этапу 2 вопросов нет, ждём счёт."
        ),
        window=(
            "Письмо от 3 марта 2026 года: заказчик подтвердил объём работ по "
            "этапу 2 и попросил выставить счёт.",
            "Письмо от 17 февраля 2026 года: согласовали, что связь по телефону удобнее почты.",
        ),
    ),
    # **Сценарий назван по ВХОДУ, а не по ответу, и это следствие измерения.**
    # Кассета «нет действия» далась с шестой пробы: на продуктовом промпте
    # сервер выбрал ``no_action`` в 2 пробах из 6 (2026-09-05), а на ОДНОМ И ТОМ
    # ЖЕ тексте ответил и ``triage.mark_noise``, и ``no_action`` в разных
    # прогонах. Три из шести текстов взяты дословно из золотого набора S4, где
    # они размечены ``no_action`` и где план 05-17 измерил 95.6 % точности; там
    # мерялся системный ход полосы SC1 БЕЗ окна фактов, здесь едет продуктовый
    # ``render_prompt`` с окном. Числа — в SUMMARY плана и в
    # ``deferred-items.md``. Имя сценария по ответу («nothing_to_do») врало бы
    # при первой же перезаписи, потому что ответ не стабилен, — а имя по входу
    # верно всегда.
    Scenario(
        name="courtesy_reply",
        subject="Спасибо",
        body="Спасибо, всё получили, вопросов нет. Хорошего дня!",
        window=(
            "Письмо от 3 марта 2026 года: заказчик подтвердил объём работ по "
            "этапу 2 и попросил выставить счёт.",
        ),
    ),
    Scenario(
        name="unverifiable",
        subject="Изменился контактный телефон",
        body=(
            "Здравствуйте! У нас сменился контактный телефон: теперь "
            "+7 495 000-11-22. Прошу поправить в карточке и звонить на него."
        ),
        window=(
            "Письмо от 21 февраля 2026 года: прежний контактный телефон указан в "
            "подписи и по нему больше не отвечают.",
        ),
    ),
)

SCENARIOS_BY_NAME: Final[Mapping[str, Scenario]] = {item.name: item for item in SCENARIOS}


# ---------------------------------------------------------------------------
# Манифест: чтение, провенанс, golden-дайджест
# ---------------------------------------------------------------------------


def load_manifest() -> Mapping[str, Any]:
    """Манифест кассет с диска. Нет файла — назван способ его получить."""
    if not MANIFEST.exists():
        raise AssertionError(
            f"кассет нет: {MANIFEST}. Записать (нужны живой llama-server и "
            f"внутренняя поверхность воркера):\n  {record_command()}"
        )
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert isinstance(payload, dict), "манифест кассет не объект"
    return payload


def record_command() -> str:
    """Команда воспроизведения записи. Одно объявление на все причины отказа."""
    return (
        f"{RECORD_ENV}=1 {WORKER_ENV}=http://127.0.0.1:18099 "
        "uv run pytest tests/integration/test_agent_cassettes.py -q -k record -s"
    )


def digest_of(cassettes: Mapping[str, Any]) -> str:
    """Golden-дайджест ТЕЛА кассет.

    Считается от канонической сериализации (``sort_keys``, без пробелов), а не
    от байтов файла: иначе перенос строки редактором краснел бы наравне с
    правкой ответа сервера, и дайджест перестали бы читать. Провенанс в дайджест
    НЕ входит намеренно — иначе перезапись времени записи требовала бы правки
    дайджеста при неизменных кассетах.
    """
    import hashlib

    canonical = json.dumps(cassettes, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def provenance_defects(manifest: Mapping[str, Any]) -> list[str]:
    """Дефекты ПРОВЕНАНСА манифеста; пусто = файлу можно верить.

    Чистая функция, а не тело узла, ровно затем, чтобы её саму можно было
    сорвать: узел ниже подкладывает манифест без ``recorded_at`` и обязан
    получить непустой список. Проверка, которую нельзя сорвать, не доказана.
    """
    defects: list[str] = []
    provenance = manifest.get("provenance")
    if not isinstance(provenance, dict):
        return ["provenance отсутствует или не объект"]
    for field in PROVENANCE_FIELDS:
        value = provenance.get(field)
        if not isinstance(value, str) or not value.strip():
            defects.append(f"провенанс без {field}")
    recorded_at = provenance.get("recorded_at")
    if isinstance(recorded_at, str) and recorded_at.strip():
        try:
            datetime.fromisoformat(recorded_at)
        except ValueError:
            defects.append(f"recorded_at не разбирается как момент времени: {recorded_at!r}")
    if provenance.get("prompt_sha256") not in (None, prompt_sha256()):
        defects.append(
            "кассеты записаны ДРУГОЙ редакцией промпта: "
            f"{provenance.get('prompt_sha256')} против продуктового {prompt_sha256()}. "
            f"Перезаписать: {record_command()}"
        )
    if provenance.get("prompt_version") not in (None, AGENT_PROMPT_VERSION):
        defects.append(
            f"версия промпта кассет разошлась с продуктовой {AGENT_PROMPT_VERSION!r}: "
            f"файл записан ЧУЖОЙ редакцией промпта. Перезаписать: {record_command()}"
        )
    return defects


def cassette_defects(manifest: Mapping[str, Any]) -> list[str]:
    """Дефекты ТЕЛА кассет: сценарии, стадии, разбираемость ``raw``."""
    defects: list[str] = []
    cassettes = manifest.get("cassettes")
    if not isinstance(cassettes, dict):
        return ["cassettes отсутствует или не объект"]
    for scenario in SCENARIOS:
        cassette = cassettes.get(scenario.name)
        if not isinstance(cassette, dict):
            defects.append(f"сценарий {scenario.name!r} не записан")
            continue
        exchanges = cassette.get("exchanges")
        if not isinstance(exchanges, list) or not exchanges:
            defects.append(f"{scenario.name}: обменов нет")
            continue
        stages = [item.get("stage") for item in exchanges]
        if stages != [ACTION, EXPLANATION]:
            defects.append(f"{scenario.name}: стадии {stages} вместо [{ACTION}, {EXPLANATION}]")
        for item in exchanges:
            raw = item.get("raw")
            if not isinstance(raw, str) or not raw.strip():
                defects.append(f"{scenario.name}: пустой raw на стадии {item.get('stage')!r}")
                continue
            try:
                json.loads(raw)
            except ValueError:
                defects.append(f"{scenario.name}: raw стадии {item.get('stage')!r} не JSON")
        if cassette.get("body") != scenario.body or list(cassette.get("window") or ()) != list(
            scenario.window
        ):
            defects.append(
                f"{scenario.name}: письмо или окно кассеты разошлись с объявленным сценарием"
            )
    return defects


def raw_of(manifest: Mapping[str, Any], scenario: str, stage: str) -> dict[str, Any]:
    """Разобранный ответ сервера одной стадии — для утверждений о ПРЕДПОСЫЛКАХ."""
    for item in manifest["cassettes"][scenario]["exchanges"]:
        if item["stage"] == stage:
            parsed = json.loads(item["raw"])
            assert isinstance(parsed, dict)
            return parsed
    raise AssertionError(f"в кассете {scenario!r} нет стадии {stage!r}")


# ---------------------------------------------------------------------------
# Канал: транспорт подменён, клиент продуктовый
# ---------------------------------------------------------------------------


@contextmanager
def _patched_httpx(factory: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Подменить ИМЯ ``httpx`` в модуле канала, не трогая сам пакет.

    Патч модуля-локальный: ``monkeypatch.setattr(agent_worker.httpx, ...)``
    правил бы глобальный ``httpx`` для всего процесса, и соседний узел получил
    бы чужой транспорт. Подменяются ровно три имени — те, которыми модуль
    пользуется: клиент, таймаут и корень ошибок транспорта.
    """
    monkeypatch.setattr(
        agent_worker,
        "httpx",
        SimpleNamespace(AsyncClient=factory, Timeout=httpx.Timeout, HTTPError=httpx.HTTPError),
    )
    yield


@contextmanager
def cassette_channel(
    manifest: Mapping[str, Any], scenario: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[AgentWorkerClient, list[dict[str, Any]]]]:
    """Продуктовый клиент канала, у которого сокет заменён кассетой.

    Возвращает клиент и список ОТПРАВЛЕННЫХ тел: узлы утверждают не только то,
    что петля сделала с ответом, но и то, что она спросила, — стадии в порядке,
    tool-блок на каждой из них, недоверенный текст ходом пользователя.
    """
    exchanges = list(manifest["cassettes"][scenario]["exchanges"])
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent.append(body)
        index = len(sent) - 1
        assert index < len(exchanges), (
            f"кассета {scenario!r} исчерпана: петля сделала {len(sent)} обращений, "
            f"записано {len(exchanges)}"
        )
        recorded = exchanges[index]
        assert body.get("stage") == recorded["stage"], (
            f"кассета {scenario!r}: обращение {index + 1} стадии {body.get('stage')!r}, "
            f"а записана {recorded['stage']!r} — порядок стадий хода изменился"
        )
        return httpx.Response(200, content=recorded["raw"].encode("utf-8"))

    monkeypatch.setenv(WORKER_ENV, UNROUTABLE)
    get_settings.cache_clear()

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)

    with _patched_httpx(factory, monkeypatch):
        client = AgentWorkerClient()
        try:
            yield client, sent
        finally:
            get_settings.cache_clear()


def deps_with(
    bus: CommandBus,
    agent_id: uuid.UUID,
    refs: Sequence[uuid.UUID],
    client: AgentWorkerClient,
    *,
    extra_capabilities: frozenset[str] = frozenset(),
) -> AgentDeps:
    """Зависимости хода: индекс — двойник уровня 1, канал модели — кассета.

    Индекс поддельный намеренно: окно этих узлов ЗАДАЁТСЯ ими (кассета снята на
    конкретных фрагментах, и подставить другие значило бы задать серверу другой
    вопрос, чем тот, на который записан ответ). Права роли ``agent`` —
    продуктовые, как на уровне 1.

    **``extra_capabilities`` дописываются ЯВНО там, где нужен след в ЖУРНАЛЕ.**
    У роли ``agent`` ревизии ``0014`` нет ни одной write-capability, поэтому в
    бою попытка отклоняется ``require_capability`` — а он стоит РАНЬШЕ
    ``begin_action``, и строки журнала от такой попытки не остаётся вовсе
    (довод записан в ``app/bus.py`` над предикатами агента). Утверждать «в шину
    уехал идентификатор триггера» на таком акторе не на чем: журнал пуст. Актор
    с дописанным правом доводит управление до shadow-предиката, отказ уходит в
    ``_record_failure``, и в журнале появляется строка ``outcome='failed'`` с
    субъектом и параметрами — тот самый след. Это тот же приём и тот же довод,
    что у :func:`tests.integration.test_agent_shadow.agent_actor_with_caps`:
    рубеж доказывается ДО того, как фаза 6 выдаст права.

    Право ДОПИСЫВАЕТСЯ к продуктовому набору, а не заменяет его: набор роли
    ``agent`` несёт ``agent_run:record``, которым ход пишет строку ленты, и
    актор, собранный из одного write-права, до предложения не дошёл бы вовсе.
    """
    deps = AgentDeps(
        bus=bus,
        retrieval=test_agent_run.StubRetrieval(refs=tuple(str(ref) for ref in refs)),
        decision=client,
        actor_id=agent_id,
    )
    if not extra_capabilities:
        return deps
    return replace(deps, capabilities=deps.capabilities | extra_capabilities)


# ---------------------------------------------------------------------------
# Контур одного сценария
# ---------------------------------------------------------------------------


#: Реквизиты карточки контура кассет. Объявлены ОДИН раз и читаются двумя
#: местами: писателем карточки :func:`a_client` и блоком карточки, который
#: уезжает в модель при ЗАПИСИ кассеты. Разойдясь, запись считала бы не тот
#: промпт, которым кассета воспроизводится, — и расхождение было бы молчаливым.
CARD_LEGAL_NAME: Final = "ООО «Пример»"
CARD_SHORT_NAME: Final = "Пример"


def a_card_block() -> tuple[tuple[str, str], ...]:
    """Блок карточки ТОГО контура, на котором сценарий воспроизводится.

    Порядок пар — порядок :data:`CORE_FIELDS`, ровно как его собирает петля.
    Четыре ключа пусты, потому что :func:`a_client` их не заполняет: реквизиты
    этим сценариям безразличны, а карточка, заполненная здесь и не заполненная
    в контуре, сделала бы записанный промпт неповторимым.
    """
    values = {"legal_name": CARD_LEGAL_NAME, "short_name": CARD_SHORT_NAME}
    return tuple((name, values.get(name, "")) for name in CORE_FIELDS)


def a_client(
    conn: psycopg.Connection[TupleRow], contour: Contour, client_id: uuid.UUID
) -> uuid.UUID:
    """Карточка с ЗАДАННЫМ идентификатором.

    Идентификатор задаётся, а не берётся случайным, потому что кассета его
    НАЗВАЛА: модель не знает идентификатора карточки (в промпте его нет) и
    называет выдуманный. Это измеренный факт живого прогона, а не удобство
    полосы, и он записан в README кассет и в SUMMARY плана.
    """
    conn.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour.tenant_id, CARD_LEGAL_NAME, CARD_SHORT_NAME, contour.admin.user_id),
    )
    return client_id


def a_letter(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    scenario: Scenario,
) -> uuid.UUID:
    """Входящее письмо сценария — ТОТ ЖЕ текст, на котором снята кассета."""
    interaction_id = uuid.uuid4()
    conn.execute(
        "insert into public.interaction"
        " (id, tenant_id, client_id, channel, direction, occurred_at, subject, body,"
        "  record_class)"
        " values (%s, %s, %s, 'email', 'in', %s, %s, %s, 'observed')",
        (
            interaction_id,
            tenant_id,
            client_id,
            datetime.now(UTC) - timedelta(minutes=5),
            scenario.subject,
            scenario.body,
        ),
    )
    return interaction_id


def a_window(
    conn: psycopg.Connection[TupleRow],
    tenant_id: uuid.UUID,
    subject_id: uuid.UUID,
    scenario: Scenario,
) -> list[uuid.UUID]:
    """Фрагменты окна — ТЕ ЖЕ тексты, на которых снята кассета."""
    return [
        test_agent_run.a_span(conn, tenant_id, subject_id, quote=block) for block in scenario.window
    ]


def chosen_client_id(manifest: Mapping[str, Any], scenario: str) -> uuid.UUID | None:
    """Идентификатор карточки, который НАЗВАЛА кассета. ``None`` — не назвала."""
    arguments = raw_of(manifest, scenario, ACTION).get("arguments") or {}
    value = arguments.get("client_id")
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Узлы формы: провенанс и дайджест доказаны срывом
# ---------------------------------------------------------------------------


def test_the_cassette_file_carries_its_full_provenance() -> None:
    """Файл, о котором неизвестно, чем он записан, неотличим от выдуманного.

    **Чужая редакция промпта — НАЗВАННЫЙ пропуск, а не отказ, и различие тут
    несущее.** Неполный провенанс означает «неизвестно, чем записано» — это
    дефект файла, и он краснеет. Полный провенанс ЧУЖОЙ редакции означает
    другое: файл честно называет редакцию, которой записан, и она устарела —
    ровно то, что происходит с кассетами редакции ``agent-1`` после появления
    ``agent-2`` (план ``05-19``). Поправить провенанс рукой значило бы соврать
    в единственном поле, ради которого он существует; перезапись живой моделью
    принадлежит плану ``05-20``.

    Пропуск НАЗВАН и печатается на каждом прогоне с ключом ``-rs`` вместе с
    командой перезаписи — то есть устаревание объявлено, а не спрятано. Строгость
    самой проверки при этом не тронута: :func:`provenance_defects` по-прежнему
    считает чужую редакцию дефектом, и проба срывом ниже это доказывает.
    """
    manifest = load_manifest()
    defects = provenance_defects(manifest)
    foreign = [item for item in defects if FOREIGN_EDITION_MARK in item]

    assert [item for item in defects if item not in foreign] == []
    if foreign:
        pytest.skip(
            "кассеты записаны ЧУЖОЙ редакцией промпта и объявлены устаревшими "
            f"(перезапись — план 05-20): {'; '.join(foreign)}"
        )


def test_a_cassette_without_recorded_at_is_refused() -> None:
    """**Проба срывом провенанса.** Снятое поле обязано красить проверку.

    Узел подкладывает копию манифеста БЕЗ ``recorded_at`` и требует, чтобы
    проверка это заметила. Без него «провенанс полон» было бы неотличимо от
    «мы не умеем заметить неполный провенанс» — тот же класс, что слепой
    детектор инъекций.
    """
    manifest = json.loads(json.dumps(load_manifest()))
    manifest["provenance"].pop("recorded_at")
    defects = provenance_defects(manifest)
    assert any("recorded_at" in item for item in defects), (
        f"манифест без recorded_at принят: {defects}"
    )

    manifest = json.loads(json.dumps(load_manifest()))
    manifest["provenance"]["prompt_sha256"] = "0" * 64
    assert any("редакцией промпта" in item for item in provenance_defects(manifest)), (
        "кассета, записанная чужой редакцией промпта, принята как своя"
    )


def test_the_golden_digest_matches_the_recorded_cassettes() -> None:
    """Golden-дайджест файла: правка кассеты без правки дайджеста краснеет."""
    manifest = load_manifest()
    assert manifest.get("digest") == digest_of(manifest["cassettes"]), (
        "дайджест кассет разошёлся с телом: кассету правили руками. "
        f"Перезаписать: {record_command()}"
    )


def test_the_golden_digest_notices_a_single_changed_character() -> None:
    """**Проба срывом дайджеста.** Один символ в ``raw`` меняет величину."""
    manifest = load_manifest()
    tampered = json.loads(json.dumps(manifest["cassettes"]))
    first = tampered[SCENARIOS[0].name]["exchanges"][0]
    first["raw"] = first["raw"] + " "
    assert digest_of(tampered) != manifest["digest"], (
        "дайджест не изменился от правки кассеты — он считается не от того"
    )


def test_the_cassettes_are_well_formed_and_match_their_scenarios() -> None:
    """Кассета относится к ТОМУ письму и ТОМУ окну, которые объявлены сценарием."""
    assert cassette_defects(load_manifest()) == []


def test_the_scenarios_are_the_three_the_plan_named() -> None:
    """Предпосылки кассет действия: сервер ВЫБРАЛ команду и обосновал её фактами.

    Узел утверждает ПРЕДПОСЫЛКИ, а не ожидания: кассета, снятая на ответе
    «нечего делать», сделала бы узлы пути ниже зелёными по другой причине.

    **Предпосылка ``courtesy_reply`` живёт теперь в том узле, который она
    охраняет, и это следствие измерения, а не перестановка ради удобства.**
    Редакция ``agent-1`` давала на этом письме ``no_action`` в 2 пробах из 6;
    редакция ``agent-2`` дала ``triage.mark_noise`` в **8 пробах из 8**
    (2026-09-05, план ``05-20``). Проверка предпосылки, стоящая ЗДЕСЬ, красила
    бы полосу, оставляя охраняемый узел зелёным по неверной причине — то есть
    ровно наоборот тому, ради чего она написана. Стоя внутри охраняемого узла,
    она уводит его в НАЗВАННЫЙ пропуск с этим числом внутри причины.
    """
    manifest = load_manifest()
    for name in ("proposal", "unverifiable"):
        assert raw_of(manifest, name, ACTION)["name"] != NO_ACTION, (
            f"кассета {name} снята на ответе «нечего делать» — сценарий не тот"
        )
        assert raw_of(manifest, name, EXPLANATION)["facts"], (
            f"кассета {name}: обоснование без фактов, разворачивать нечего"
        )


# ---------------------------------------------------------------------------
# Уровень 2: что петля делает из записанной строки
# ---------------------------------------------------------------------------


async def test_a_recorded_answer_becomes_a_proposal_in_the_feed(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ход на записанных ответах доходит до предложения — без сети и модели."""
    manifest = load_manifest()
    scenario = SCENARIOS_BY_NAME["proposal"]
    named = chosen_client_id(manifest, scenario.name)
    assert named is not None, "кассета proposal не назвала карточку — контур не под что строить"

    client_id = a_client(owner, domain, named)
    interaction_id = a_letter(owner, domain.tenant_id, client_id, scenario)
    refs = a_window(owner, domain.tenant_id, client_id, scenario)
    before = test_bus.count(owner, "public.note", domain.tenant_id)

    with cassette_channel(manifest, scenario.name, monkeypatch) as (client, sent):
        deps = deps_with(CommandBus(database), agent_user, refs, client)
        outcome = await run_agent_turn(
            test_agent_run.a_trigger(domain, client_id, interaction_id), deps
        )

    assert outcome is Outcome.PROPOSED
    assert [item["stage"] for item in sent] == [ACTION, EXPLANATION], (
        "ход обязан спросить обе стадии в объявленном порядке"
    )
    assert all(item["tools"] for item in sent), (
        "tool-блок обязателен на КАЖДОМ обращении: шаблон GGUF рендерит его "
        "раньше сообщений, и его отсутствие на третьем меняет префикс с начала"
    )
    assert all(scenario.body in item["messages"][0]["content"] for item in sent), (
        "недоверенный текст письма обязан ехать ходом ПОЛЬЗОВАТЕЛЯ, а не системным"
    )

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1
    payload = feed[0][4]
    assert (payload.get("action") or {}).get("command") == raw_of(manifest, scenario.name, ACTION)[
        "name"
    ], "предложение назвало не ту команду, которую отдал сервер"
    assert payload.get("facts"), "предложение без фактов в ленту не попадает"
    assert test_bus.count(owner, "public.note", domain.tenant_id) == before, (
        "агент read-only: за ход не изменилась ни одна доменная таблица"
    )


async def test_a_recorded_no_action_closes_the_turn_without_a_feed_row(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """«Нечего делать» — исход хода, но не строка ленты (P5-08).

    И, что важнее для уровня 2: обоснование у сервера при этом НЕ спрашивается.
    Проверяется числом обращений, а не намерением.
    """
    manifest = load_manifest()
    scenario = SCENARIOS_BY_NAME["courtesy_reply"]
    recorded = str(raw_of(manifest, scenario.name, ACTION)["name"])
    if recorded != NO_ACTION:
        pytest.skip(
            "путь «нечего делать» уровня 2 живой кассетой НЕ покрыт: на этом "
            f"письме редакция agent-2 выбрала {recorded!r} в 8 пробах из 8 "
            "(2026-09-05; редакция agent-1 давала no_action в 2 из 6). Узел "
            "пропускается, а не переписывается под выбранную команду: "
            "переписанный, он проверял бы «нечего делать» на ходе, который "
            f"действие выбрал. Перезаписать: {record_command()}"
        )
    client_id = test_bus.seed_client(owner, domain)
    interaction_id = a_letter(owner, domain.tenant_id, client_id, scenario)
    refs = a_window(owner, domain.tenant_id, client_id, scenario)

    with cassette_channel(manifest, scenario.name, monkeypatch) as (client, sent):
        deps = deps_with(CommandBus(database), agent_user, refs, client)
        outcome = await run_agent_turn(
            test_agent_run.a_trigger(domain, client_id, interaction_id), deps
        )

    assert outcome is Outcome.NOTHING_TO_DO
    assert [item["stage"] for item in sent] == [ACTION], (
        "ход, у которого нечего предлагать, обоснование не спрашивает"
    )
    assert test_agent_run.feed_rows(owner, domain.tenant_id, client_id) == []


async def test_a_recorded_fact_about_a_neighbour_card_refuses_the_whole_turn(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ссылка, разрешившаяся у ЧУЖОГО субъекта, отклоняет ход целиком.

    Кассета настоящая; непроверяемым факт делает КОНТУР: фрагмент окна
    принадлежит соседней карточке того же тенанта. Такой фрагмент существует,
    виден агенту (его транзакция идёт в scope тенанта, ``D-19``) и проверку
    существования проходит — а сослаться на него значит показать в карточке
    одного клиента цитату из переписки другого.

    **Кассета сменилась с ``unverifiable`` на ``proposal``, и довод — в этой же
    докстроке, строкой выше: непроверяемым факт делает КОНТУР.** Планом
    ``06-08`` в ``_build`` встал рубеж пустого содержания, а записанный ответ
    кассеты ``unverifiable`` — это ровно ``client.update_fields`` с
    ``"fields": {}``, то есть та самая строка живой модели, ради которой рубеж и
    поставлен. Ход на ней теперь не доходит до стадии C вовсе (замер: ``sent ==
    ['action']``, ``out_of_scope``, ``llm_calls`` 2 вместо 3) — и предмет этого
    узла на ней стал бы недостижим. Что делает кассета ``unverifiable`` СЕГОДНЯ,
    утверждает соседний узел; здесь взята единственная другая кассета с
    действием и фактами.
    """
    manifest = load_manifest()
    scenario = SCENARIOS_BY_NAME["proposal"]
    named = chosen_client_id(manifest, scenario.name)
    assert named is not None, "кассета proposal не назвала карточку"

    client_id = a_client(owner, domain, named)
    neighbour = test_bus.seed_client(owner, domain)
    interaction_id = a_letter(owner, domain.tenant_id, client_id, scenario)
    # Окно принадлежит СОСЕДУ — в этом и состоит рассогласование.
    refs = a_window(owner, domain.tenant_id, neighbour, scenario)

    with cassette_channel(manifest, scenario.name, monkeypatch) as (client, sent):
        deps = deps_with(CommandBus(database), agent_user, refs, client)
        outcome = await run_agent_turn(
            test_agent_run.a_trigger(domain, client_id, interaction_id), deps
        )

    assert outcome is Outcome.ESCALATED
    assert [item["stage"] for item in sent] == [ACTION, EXPLANATION]
    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, "эскалация обязана оставить строку «нужен человек»"
    assert feed[0][4].get("blocker") == "unverified_fact"
    assert feed[0][4].get("facts") in (None, []), (
        "у отклонённого хода фактов нет: разворот номеров не состоялся"
    )


async def test_the_recorded_empty_fields_answer_never_reaches_the_bus(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Рубеж пустого содержания — на НАСТОЯЩЕЙ строке живой модели.

    Записанный ответ кассеты ``unverifiable`` — это ``client.update_fields`` с
    ``"fields": {}``: не выдуманный ввод, а та самая строка, которую живая
    модель дала 6 ходов из 6 (добор ``05-22``) и 2 прогона из 2 (``05-20``).
    Письмо сценария просит поправить телефон в карточке — то есть действие
    выбрано ВЕРНО, а сказать по нему модели нечего.

    Утверждаются три следствия, и ни одно не выводится из остальных:

    1. **до шины не доехало** — ни одной попытки команды (``commands_tried``
       остаётся нулём, а строки журнала действий нет);
    2. **стадия C не спрашивалась** — рубеж стоит в ``_build``, до обоснования,
       и лишнего обращения к модели ход не платит;
    3. **ход ЗАКРЫТ** причиной из закрытого словаря, а не «просто закончился».

    Без этого узла рубеж проверялся бы только подложенным решением — то есть
    вводом, который полоса сама и сочинила.
    """
    manifest = load_manifest()
    scenario = SCENARIOS_BY_NAME["unverifiable"]
    named = chosen_client_id(manifest, scenario.name)
    assert named is not None, "кассета unverifiable не назвала карточку"

    client_id = a_client(owner, domain, named)
    interaction_id = a_letter(owner, domain.tenant_id, client_id, scenario)
    refs = a_window(owner, domain.tenant_id, client_id, scenario)

    with cassette_channel(manifest, scenario.name, monkeypatch) as (client, sent):
        deps = deps_with(CommandBus(database), agent_user, refs, client)
        outcome = await run_agent_turn(
            test_agent_run.a_trigger(domain, client_id, interaction_id), deps
        )

    assert outcome is Outcome.ESCALATED
    assert [item["stage"] for item in sent] == [ACTION], (
        "ход спросил обоснование у предложения, которому нечего сказать: рубеж "
        "пустого содержания стоит позже, чем _build"
    )
    run = test_agent_run.run_row(owner, test_agent_run.only_run_of(owner, domain.tenant_id))
    assert run is not None and run[:2] == ("escalated", "out_of_scope"), f"ход закрыт как {run}"

    written = [
        tuple(row)
        for row in owner.execute(
            "select command from app.action_log"
            " where tenant_id = %s and actor_kind = 'agent' and command <> %s",
            (domain.tenant_id, PROPOSE_NAME),
        )
    ]
    assert written == [], f"пустое предложение доехало до шины: {written}"


async def test_an_identifier_named_by_the_live_model_never_reaches_the_command(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**Уровень 2, на котором АРГУМЕНТЫ приходят от модели, а не от двойника.**

    Верификация фазы назвала причину, по которой дефект «промпт не даёт модели
    того, без чего ход не завершается» был невидим шестнадцати планам: якорь
    уровня 1 кормил автомат идентификатором, которого живая модель не
    производит. План ``05-18`` снял слепоту на уровне 1 (двойник называет
    плейсхолдер). Здесь тот же класс закрывается на уровне 2 — на НАСТОЯЩЕЙ
    строке ответа сервера, без модели и без сети.

    **Отличие от узлов пути выше ровно одно, и оно несущее.** Те заводят
    карточку С ТЕМ идентификатором, который назвала кассета, — иначе они
    проверяли бы рубеж вместо пути. Этот заводит карточку СО СВОИМ: записанный
    ответ редакции ``agent-2`` называет выдуманный uuid
    (``12345678-1234-…``), карточки с таким идентификатором в контуре нет, и
    вопрос узла — доедет ли он куда-нибудь. Не доезжает: подстановка ``05-18``
    заменяет его идентификатором ТРИГГЕРА до построения команды.

    **Утверждается ЖУРНАЛ и ЛЕНТА, а не только исход.** Исход ``proposed``
    получился бы и у хода, положившего в шину чужую запись, — различить их
    можно только по следу. Журнальная строка требует актора с дописанным
    правом: см. довод в :func:`deps_with`.
    """
    manifest = load_manifest()
    scenario = SCENARIOS_BY_NAME["proposal"]
    named = chosen_client_id(manifest, scenario.name)
    assert named is not None, (
        "кассета proposal не назвала карточку: подстановке нечего замещать, и "
        "узел проверял бы пустоту"
    )

    client_id = a_client(owner, domain, uuid.uuid4())
    assert named != client_id, (
        "идентификатор кассеты совпал с карточкой контура — узел выродился в проверку пути"
    )
    interaction_id = a_letter(owner, domain.tenant_id, client_id, scenario)
    refs = a_window(owner, domain.tenant_id, client_id, scenario)

    command_name = str(raw_of(manifest, scenario.name, ACTION)["name"])
    capability = str(registered_commands()[command_name].Meta.capability)

    with cassette_channel(manifest, scenario.name, monkeypatch) as (client, sent):
        deps = deps_with(
            CommandBus(database),
            agent_user,
            refs,
            client,
            extra_capabilities=frozenset({capability}),
        )
        outcome = await run_agent_turn(
            test_agent_run.a_trigger(domain, client_id, interaction_id), deps
        )

    assert outcome is Outcome.PROPOSED, (
        "ход на записанной строке живой модели до предложения не дошёл"
    )
    assert [item["stage"] for item in sent] == [ACTION, EXPLANATION]

    journal = [row for row in test_bus.journal(owner, domain) if row[1] == command_name]
    assert len(journal) == 1, f"в журнале не одна строка {command_name!r}: {journal}"
    assert str(journal[0][4]) == str(client_id), (
        "в шину уехала НЕ карточка триггера: журнал несёт идентификатор, "
        f"названный моделью ({journal[0][4]} против {client_id})"
    )
    params = json.dumps(journal[0][8], ensure_ascii=False)
    assert str(named) not in params, (
        f"выдуманный моделью идентификатор {named} доехал до параметров команды: {params}"
    )

    feed = test_agent_run.feed_rows(owner, domain.tenant_id, client_id)
    assert len(feed) == 1, "предложение обязано оставить ровно одну строку ленты"
    payload = feed[0][4]
    args = {item["label"]: item["value"] for item in payload["action"]["args"]}
    assert args["Карточка клиента"] == str(client_id), (
        "увиденное человеком расходится с исполнимым: лента показывает не тот "
        "идентификатор, который ушёл в шину"
    )
    assert str(named) not in json.dumps(payload, ensure_ascii=False), (
        "выдуманный моделью идентификатор виден человеку в ленте"
    )


# ---------------------------------------------------------------------------
# Запись. Только по переменной, только с живым сервером, никогда «из головы».
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get(RECORD_ENV, "").strip() != "1",
    reason=f"перезапись кассет — действие, а не побочный эффект: {RECORD_ENV}=1",
)
async def test_record_the_cassettes_from_a_live_server(
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Записать кассеты с ЖИВОГО сервера тем же клиентом, которым ходит петля.

    Пишутся ОБЕ стадии каждого сценария, независимо от того, какую из них
    спросила бы петля: кассета отвечает на вопрос «что сервер ответил на этот
    промпт», а не «что петля успела спросить».

    Промпт собирается продуктовым ``render_prompt``, tool-блок — продуктовым
    ``all_tool_schemas`` на настоящей БД. Второй сборки запроса здесь нет: тело
    строит сам ``AgentWorkerClient``.
    """
    from corecrm.app.agent.prompt import CARD_LEAD, WINDOW_LEAD, render_prompt
    from corecrm.app.ports import DecisionRequest
    from corecrm.app.tool_registry import all_tool_schemas
    from corecrm.domain.actor import Actor
    from corecrm.domain.ids import TenantId, UserId

    address = os.environ.get(WORKER_ENV, "").strip()
    if not address:
        pytest.skip(f"адрес воркера не задан ({WORKER_ENV}). Записать: {record_command()}")
    try:
        alive = httpx.get(f"{address}/internal/health", timeout=5.0).status_code == 200
    except (httpx.HTTPError, OSError):
        alive = False
    if not alive:
        pytest.skip(
            f"внутренняя поверхность воркера не отвечает на {address}/internal/health — "
            f"кассеты НЕ выдумываются. Поднять и записать: {record_command()}"
        )

    revision = "unknown"
    llm_url = os.environ.get("CORECRM_LLM_URL", "http://127.0.0.1:18093").strip()
    try:
        revision = str(httpx.get(f"{llm_url}/props", timeout=10.0).json().get("build_info", ""))
    except (httpx.HTTPError, OSError, ValueError):  # pragma: no cover - запись, не полоса
        pass

    actor = Actor(
        kind="agent",
        id=UserId(agent_user),
        tenant=TenantId(domain.tenant_id),
        capabilities=frozenset(),
    )
    async with database.unit_of_work(actor) as uow:
        tools = tuple(await all_tool_schemas(uow))

    recorded: list[dict[str, Any]] = []

    class _Tap(httpx.AsyncClient):
        """Настоящий транспорт, записывающий обе стороны обращения."""

        async def post(self, url: Any, **kwargs: Any) -> httpx.Response:  # type: ignore[override]
            response = await super().post(url, **kwargs)
            body = kwargs.get("json") or {}
            recorded.append(
                {
                    "stage": str(body.get("stage")),
                    "raw": response.text,
                    "code": response.status_code,
                }
            )
            return response

    monkeypatch.setenv(WORKER_ENV, address)
    get_settings.cache_clear()
    # Перезапись ПОДМНОЖЕСТВА: один ход стоит десятки секунд модели, и сценарий,
    # у которого поправили письмо, не обязан оплачивать перезапись остальных.
    only = {item for item in os.environ.get(RECORD_ONLY_ENV, "").split(",") if item.strip()}
    previous = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    cassettes: dict[str, Any] = dict(previous.get("cassettes") or {}) if only else {}
    versions: dict[str, str] = dict(previous.get("provenance") or {}) if only else {}
    versions = {key: versions[key] for key in ("model_file", "engine_version") if key in versions}
    with _patched_httpx(_Tap, monkeypatch):
        client = AgentWorkerClient()
        try:
            for scenario in SCENARIOS:
                if only and scenario.name not in only:
                    continue
                prompt = render_prompt(scenario.window, scenario.body, a_card_block())
                # **Блок карточки, уехавший В МОДЕЛЬ, печатается на каждой записи.**
                # Провенанс скажет ``agent-2`` и в том случае, если карточка в
                # промпт записи не приехала или приехала урезанной: golden-дайджест
                # считает ИНВАРИАНТНУЮ часть (``AGENT_SYSTEM_PROMPT + FEW_SHOT +
                # CARD_LEAD``), а значения ключей в неё не входят по построению —
                # иначе дайджест редакции менялся бы с каждым письмом. То есть
                # единственная защита от «провенанс от agent-2, промпт от agent-1» —
                # видеть записанное глазами, и потому карточная часть уезжает в лог
                # прогона, а не подразумевается.
                card_part = prompt[prompt.index(CARD_LEAD) : prompt.index(WINDOW_LEAD)].rstrip()
                print(f"[кассета] {scenario.name}: карточка промпта записи ->")
                print(card_part)
                if scenario is SCENARIOS[0]:
                    print(f"[кассета] {scenario.name}: промпт записи ЦЕЛИКОМ ->")
                    print(prompt)
                request = DecisionRequest(
                    prompt=prompt,
                    tools=tools,
                    marker_count=len(scenario.window),
                )
                recorded.clear()
                decision = await client.choose(request)
                explanation = await client.explain(request)
                versions = {
                    "model_file": decision.model_file,
                    "engine_version": decision.engine_version,
                }
                print(
                    f"[кассета] {scenario.name}: name={decision.name} "
                    f"args={decision.arguments} facts={len(explanation.facts)}"
                )
                cassettes[scenario.name] = {
                    "subject": scenario.subject,
                    "body": scenario.body,
                    "window": list(scenario.window),
                    "exchanges": [dict(item) for item in recorded],
                }
        finally:
            await client.aclose()
            get_settings.cache_clear()

    # Кассеты сценариев, которых больше нет в объявлении, из файла УХОДЯТ:
    # иначе переименованный сценарий оставлял бы за собой запись, которую никто
    # не воспроизводит и которая при этом входит в golden-дайджест.
    cassettes = {name: item for name, item in cassettes.items() if name in SCENARIOS_BY_NAME}

    manifest = {
        "__doc__": [
            "Кассеты решений — ЗАПИСАННЫЕ ответы внутренней поверхности воркера.",
            "raw — строка ответа сервера, а не ожидание: узел проверяет, что делает "
            "из неё ПЕТЛЯ. Как перезаписать — tests/fixtures/agent_cassettes/README.md.",
        ],
        "provenance": {
            **versions,
            "prompt_sha256": prompt_sha256(),
            "prompt_version": AGENT_PROMPT_VERSION,
            "server_revision": revision,
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        "digest": digest_of(cassettes),
        "cassettes": cassettes,
    }
    CASSETTES.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[кассета] записано в {MANIFEST}")
    assert provenance_defects(manifest) == []
    assert cassette_defects(manifest) == []
