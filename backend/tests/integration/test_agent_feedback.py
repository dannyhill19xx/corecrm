"""AUDIT-10: «это неверно» кладёт кейс в оценочный набор ТОЙ ЖЕ формы, что S4.

Полоса держит четыре утверждения, и каждое куплено отдельно:

* пометка человека превращается в СТРОКУ БД, а не в мнение: команда, журнал,
  лента, откат — обычный домен;
* форма кейса совпадает с формой золотого набора S4 КЛЮЧ В КЛЮЧ, то есть экспорт
  «БД → JSON» является переименованием ноля колонок;
* причина замкнута закрытым словарём из четырёх ключей (``06-UI-SPEC`` P6-18):
  свободного текста нет ни в модели, ни в таблице — набор живёт в репозитории, и
  свободное поле было бы каналом, которым туда попадут персональные данные;
* право ``agent_feedback:create`` выдано ОБЕИМИ половинами, и половины проверены
  ПОРОЗНЬ: узел свежего контура читает ``app.role_capability`` (краснеет от
  снятия ``app/defaults.py``), узел ``test_migrations.py`` читает права
  СУЩЕСТВУЮЩЕГО тенанта (краснеет от снятия миграции данных ревизии ``0023``).

**Файл фикстуры S4 эта полоса не трогает и тронуть не может.** Его неизменность
— отдельный предмет, и живёт он в ``tests/boundary/test_tool_schema_fixture.py``
вместе с экспортом: у прибора сравнимости перемеров один дом.
"""

from __future__ import annotations

import json
import locale
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandRejected, SubjectNotFound
from corecrm.app.commands.agent_feedback import (
    CASE_GROUP,
    FEEDBACK_CAPABILITY,
    FEEDBACK_REASONS,
    NO_TRIGGER_TEXT,
    NOT_THE_AGENTS_DOING,
    ORIGIN_UNKNOWN,
    REASON_WORDING,
    S4_CASE_KEYS,
    MarkAgentActionIncorrect,
)
from corecrm.app.commands.base import Reversibility
from corecrm.app.commands.client_add_note import AddClientNote
from corecrm.app.defaults import capabilities_of
from corecrm.app.tool_registry import model_facing_commands
from corecrm.domain.access import HUMAN_ROLES, Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.domain.records import RecordClass
from corecrm.settings import get_settings
from tests.integration import test_agent_shadow, test_auth, test_bus

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
seed_client = test_bus.seed_client
database = test_agent_shadow.database
agent_user = test_agent_shadow.agent_user
human_actor_with_caps = test_agent_shadow.human_actor_with_caps

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Право ЧЕЛОВЕКА пометить действие агента неверным. ``agent_run:record`` сюда не
#: годится: это право АГЕНТА записать свой ход, и выдать его человеку значило бы
#: смешать два разных актора в одной строке журнала.
FEEDBACK = FEEDBACK_CAPABILITY

#: Право откатить действие — «я передумал» работает generic-механизмом.
ACTION_REVERT = "action:revert"

#: Право завести заметку. Нужно АГЕНТУ: помечаемое действие обязано быть
#: настоящим действием агента, а не строкой, вставленной в журнал мимо шины.
NOTE_CREATE = "note:create"

#: Тело письма-триггера. Ровно оно обязано доехать в кейс: модель на шаге
#: обоснования видит ``body.strip() or subject.strip()`` (``loop.py:864``), и
#: кейс, положивший в набор ДРУГОЙ текст, мерил бы не тот вход.
LETTER_BODY = "Готовы сдвинуть приёмку на две недели и подписать допсоглашение."

#: Тема письма-триггера. В кейс она НЕ едет, пока тело непусто, — см. выше.
LETTER_SUBJECT = "Сроки приёмки этапа 2"

#: Золотой набор спайка S4 — тот самый файл, форму которого повторяет кейс.
#:
#: **Путь объявлен здесь, у первого читателя, а гейт неизменности — в
#: ``tests/boundary/test_tool_schema_fixture.py``**, и он импортирует эту
#: константу. Второй путь к тому же файлу и есть способ разойтись: гейт,
#: прибитый к своей копии пути, остался бы зелёным на переехавшем наборе.
S4_FIXTURE: Final[Path] = (
    Path(__file__).resolve().parents[3] / "worker" / "tests" / "fixtures" / "s4_cases.json"
)

#: Сколько имён видит модель в tool-блоке. ``agent.feedback`` в него НЕ попадает:
#: команда объявлена только на поверхности ``api``. Число записано, потому что
#: рост tool-блока — перестройка стабильного префикса, оплачиваемая холодным
#: prefill'ом; одиннадцать имён держит ``task.create`` (план ``06-11``).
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


@pytest.fixture(autouse=True)
def _settings_cache_is_clean() -> Any:
    """Умолчание полосы — shadow ВКЛЮЧЁН, как в контуре без настройки."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def cases_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    """Кейсы тенанта — ДОМЕННАЯ таблица, а не журнал о ней.

    Колонки перечислены поимённо и в форме золотого набора: узел, читающий
    ``select *``, зеленел бы при переименовании колонки, ради которого вся
    таблица и заведена.
    """
    columns = ("id", '"group"', "reason", "text", "expected_tool", "expected_args", "why")
    rows = conn.execute(
        f"select {', '.join(columns)}, action_id, run_id, client_id, created_by"
        "  from app.agent_eval_case where tenant_id = %s order by created_at, id",
        (tenant_id,),
    ).fetchall()
    names = (
        "id",
        "group",
        "reason",
        "text",
        "expected_tool",
        "expected_args",
        "why",
        "action_id",
        "run_id",
        "client_id",
        "created_by",
    )
    return [dict(zip(names, tuple(row), strict=True)) for row in rows]


def a_letter(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client_id: uuid.UUID
) -> uuid.UUID:
    """Входящее письмо клиента — то, с чего начинается ход агента.

    Форма ровно та, которую кладёт ingest и которую читает ``loop._TRIGGER_SQL``:
    тема и тело у ``public.interaction``. Копия, а не импорт из
    ``test_agent_run``, здесь была бы вторым домом формы, поэтому литералы
    вынесены в константы полосы.
    """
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
            LETTER_SUBJECT,
            LETTER_BODY,
        ),
    )
    return interaction_id


def a_run(
    conn: psycopg.Connection[TupleRow],
    contour: Contour,
    client_id: uuid.UUID,
    agent_id: uuid.UUID,
    trigger_event_id: uuid.UUID,
) -> uuid.UUID:
    """Закрытый ход агента по этому письму.

    Строка кладётся ВЛАДЕЛЬЦЕМ, а не петлёй: предмет полосы — обратная связь по
    ходу, а не сам ход, и поднимать ради него модель значило бы мерить чужое.
    ``trigger_event_id`` совпадает с идентификатором взаимодействия — то же
    объявленное равенство, на котором стоит ``queries/agent_runs._PENDING_SQL``.
    """
    run_id = uuid.uuid4()
    conn.execute(
        "insert into app.agent_run"
        " (id, tenant_id, trigger_event_id, client_id, actor_id, started_at, finished_at,"
        "  outcome, finished_by)"
        " values (%s, %s, %s, %s, %s, now(), now(), 'proposed', 'loop')",
        (run_id, contour.tenant_id, trigger_event_id, client_id, agent_id),
    )
    return run_id


def agent_of_the_run(agent_id: uuid.UUID, tenant_id: uuid.UUID, run_id: uuid.UUID) -> Actor:
    """Актор-агент, знающий свой ход: ``run_id`` едет GUC-ом в журнал (``0016``)."""
    return Actor(
        kind="agent",
        id=UserId(agent_id),
        tenant=TenantId(tenant_id),
        capabilities=frozenset({NOTE_CREATE}),
        run_id=run_id,
    )


def let_the_agent_write_notes(conn: psycopg.Connection[TupleRow], contour: Contour) -> None:
    """Ревизия политики, разрешающая агенту заметку.

    Кладёт ревизию ВЛАДЕЛЕЦ, а не продуктовая команда: ``agent.policy_set``
    проверяет ДЕЙСТВУЮЩИЙ вердикт (добор ``06-07``), и ставить политику ею
    значило бы мерить чужой валидатор вместо предмета узла. Форма и довод —
    ``test_tasks.let_the_agent_put_tasks`` дословно.
    """
    conn.execute(
        "insert into app.agent_policy (id, tenant_id, revision, paused, rules, default_mode)"
        " select %s, %s, coalesce(max(revision), 0) + 1, false, %s::jsonb, 'deny'"
        "   from app.agent_policy where tenant_id = %s",
        (uuid.uuid4(), contour.tenant_id, '{"client.add_note": "auto"}', contour.tenant_id),
    )


async def an_agent_action(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[uuid.UUID, int, uuid.UUID]:
    """Настоящее действие агента по настоящему ходу: карточка, письмо, заметка.

    Возвращает ``(client_id, action_id, run_id)``. Действие идёт ЧЕРЕЗ ШИНУ и
    настоящим актором-агентом — иначе ``app.action_log.actor_kind`` и
    ``run_id`` пришлось бы вписать руками, и узел «помечается действие агента»
    проверял бы вставку теста, а не продукт.
    """
    monkeypatch.setenv("CORECRM_AGENT_SHADOW", "0")
    get_settings.cache_clear()
    client_id = seed_client(owner, domain)
    interaction_id = a_letter(owner, domain.tenant_id, client_id)
    run_id = a_run(owner, domain, client_id, agent_id, interaction_id)
    let_the_agent_write_notes(owner, domain)

    outcome = await CommandBus(database).execute(
        AddClientNote(client_id=ClientId(client_id), body="Записал: приёмка сдвигается."),
        agent_of_the_run(agent_id, domain.tenant_id, run_id),
        idempotency_key=f"note-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"действие агента не прошло шину: {outcome}"
    return client_id, int(outcome.action_id), run_id


def _feedback(client_id: uuid.UUID, **overrides: Any) -> MarkAgentActionIncorrect:
    payload: dict[str, Any] = {"client_id": ClientId(client_id), "reason": "wrong_action"}
    payload.update(overrides)
    return MarkAgentActionIncorrect(**payload)


# ---------------------------------------------------------------------------
# Декларация: право ЧЕЛОВЕКА, субъект-клиент, обратимость
# ---------------------------------------------------------------------------


def test_the_declaration_says_human_surface_client_subject_and_reversible() -> None:
    """Шесть утверждений декларации, и каждое куплено отдельно.

    ``surfaces = {"api"}`` — агент себя неверным не помечает: обратная связь
    существует ровно затем, чтобы её давал ЧЕЛОВЕК, и второй актор в этой
    таблице сделал бы оценочный набор самооценкой модели.

    ``Subject("client", "client_id")`` — кейс всегда о конкретном действии по
    конкретной карточке. Шина пишет строку ленты только субъектам-клиентам, а
    generic-откат знает ровно два вида субъекта; любой другой потребовал бы
    правки механики фазы 1 ради формы, которая ничего не добавляет.
    """
    meta = MarkAgentActionIncorrect.Meta
    assert meta.name == "agent.feedback"
    assert meta.surfaces == frozenset({"api"})
    assert meta.capability == FEEDBACK
    assert meta.authorize is None
    assert meta.reversibility is Reversibility.REVERSIBLE
    assert (meta.subject.kind, meta.subject.field) == ("client", "client_id")
    assert meta.feed.record_class is RecordClass.OBSERVED, (
        "пометка — наблюдение о суждении ЧЕЛОВЕКА, а не вывод модели: класс "
        "различает наблюдённое и выведенное, а не человека и машину"
    )


def test_the_tool_block_did_not_grow() -> None:
    """Цена в стабильном префиксе — НОЛЬ, и это проверяется числом.

    Команда человека в tool-блок не попадает, значит холодный prefill хода не
    подорожал ни на токен. Утверждение записано числом, а не словом «не
    выросло»: рост блока — перестройка стабильного префикса (``CLAUDE.md`` § 1).
    """
    names = [name for name, _ in model_facing_commands()]
    assert len(names) == TOOL_BLOCK_NAMES, f"состав tool-блока: {names}"
    assert "agent.feedback" not in names, "инструмент обратной связи показан модели"


# ---------------------------------------------------------------------------
# Закрытый словарь причин: один дом в коде, второй в CHECK'е базы
# ---------------------------------------------------------------------------


def test_the_four_reasons_are_the_ones_the_interface_offers() -> None:
    """Четыре ключа P6-18, и у каждого своя формулировка. Свободного текста нет."""
    assert len(FEEDBACK_REASONS) == 4, f"причин в словаре: {FEEDBACK_REASONS}"
    assert set(REASON_WORDING) == set(FEEDBACK_REASONS), (
        "словарь формулировок разошёлся с типом причины: "
        f"{sorted(set(REASON_WORDING) ^ set(FEEDBACK_REASONS))}"
    )
    assert sorted(REASON_WORDING.values()) == sorted(
        [
            "Действие верное, но не нужно",
            "Действие не то",
            "Клиент не тот",
            "Факт не подтверждается источником",
        ]
    ), f"формулировки разошлись с 06-UI-SPEC P6-18: {sorted(REASON_WORDING.values())}"


def test_the_check_in_the_database_carries_the_same_four_keys(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Второй дом словаря — ``CHECK`` ревизии ``0023``, и он сверяется ЗАПРОСОМ.

    Запрос к ``pg_constraint``, а не разбор текста миграции: предмет — что
    действует В БАЗЕ, а не что написано в файле, который мог быть заменён
    следующей ревизией. Тот же приём, которым фаза сверяет словарь ``blocker``.
    """
    row = owner.execute(
        "select pg_get_constraintdef(oid) from pg_constraint"
        " where conrelid = 'app.agent_eval_case'::regclass and conname = %s",
        ("agent_eval_case_reason_is_one_of_four",),
    ).fetchone()
    assert row is not None, "CHECK причины не найден — словарь в базе не замкнут"
    definition = str(row[0])
    for key in FEEDBACK_REASONS:
        assert f"'{key}'" in definition, f"{key} нет в CHECK'е базы: {definition}"


def test_an_unknown_reason_is_refused_by_the_model() -> None:
    """Пятая причина не собирается вовсе: словарь закрыт ТИПОМ, а не проверкой."""
    with pytest.raises(ValidationError):
        MarkAgentActionIncorrect(
            client_id=ClientId(uuid.uuid4()), reason="слишком длинно и не то", action_id=1
        )


# ---------------------------------------------------------------------------
# Права ОБЕИМИ половинами. Первая — объявление; вторая — в test_migrations.py
# ---------------------------------------------------------------------------


def test_every_human_role_carries_the_feedback_right_in_the_code() -> None:
    """Половина ПЕРВАЯ: ``DEFAULT_ROLES`` — источник прав НОВОГО тенанта.

    Отсюда права берут онбординг, сид (``seed/generator.py``) и актор ПРОЦЕССА
    агента (``cli.py``, ``loop.py``), который строит набор В КОДЕ и в базу за ним
    не ходит. Правка только этой половины оставила бы без прав СУЩЕСТВУЮЩИЕ
    контуры; правка только миграции — свежий контур и процесс.

    Ролей людей три (D-16), и проверяются все три: «менеджер умеет» и «все умеют»
    — разные утверждения, и первое зелено при забытых ``head``/``admin``.
    """
    for role in sorted(HUMAN_ROLES):
        assert FEEDBACK in capabilities_of(role), (
            f"роль {role.value} не умеет помечать действие агента неверным"
        )


def test_the_agent_does_not_carry_the_feedback_right() -> None:
    """Агент себя неверным не помечает, и множество сравнивается ТОЧНОЕ.

    Декоративное право хуже отсутствующего: выданное «за компанию», оно
    выглядело бы рубежом, ничего не ограничивая, — а здесь оно было бы ещё и
    вредным, потому что оценочный набор перестал бы быть суждением ЧЕЛОВЕКА.
    """
    assert capabilities_of(Role.AGENT) == frozenset(
        {
            "agent_run:record",
            "note:create",
            "client:update",
            "email:draft",
            "email:send",
            "task:create",
            # `digest:send` приехало планом `06-14` (ревизия `0025`): дайджест
            # отправляет ПРОЦЕСС между ходами, а не человек кнопкой. Первое и
            # пока единственное право набора, которого НЕТ ни у одной роли людей.
            "digest:send",
            # `document:update` приехало планом `08-08` (ревизия `0030`) —
            # ВОСЬМОЕ право набора и ВТОРОЕ, которым агент пользуется по выбору
            # модели. Оно НЕ `client:update`: то открывает правку РЕКВИЗИТОВ
            # карточки, а извлечение поля из договора реквизитов не трогает
            # вовсе, и право, покрывающее оба действия, сделало бы «разрешить
            # агенту читать договоры» неотличимым от «разрешить переписывать
            # ИНН». Множество сравнивается ЦЕЛИКОМ ровно затем, чтобы восьмое
            # право нельзя было добавить молча.
            "document:update",
            # `deal:move_stage` приехало планом `10-10` (ревизия `0036`) —
            # ДЕВЯТОЕ право набора и ТРЕТЬЕ, которым агент пользуется по выбору
            # модели. Того же рода, что `document:update`: рубеж держит
            # ПРОВЕНАНС — `deal.move_stage` не принимает переноса без ссылки на
            # наблюдённый фрагмент истории клиента (`span_id` стоит в `required`
            # tool-схемы, DEAL-05). Выдано затем, чтобы строка
            # `deal.move_stage: deny` дефолтной политики была доказуема срывом:
            # без права отказ приходил бы от `require_capability`, а не от
            # политики. `deal:create` и `deal:update` агенту НЕ выданы — у обеих
            # команд нет поверхности `agent` (P10-12), право было бы
            # декоративным. Множество сравнивается ЦЕЛИКОМ ровно затем, чтобы
            # девятое право нельзя было добавить молча.
            "deal:move_stage",
            # `task:move` приехало планом `12.2-01` (ревизия `0055`) — перенос
            # задачи по этапам доски, тем же доводом, что `deal:move_stage`: право
            # даёт ЧЕМ, политика решает, действовать ли; рубеж «только между
            # рабочими этапами» держит команда (решение C4 фазы 12.2).
            "task:move",
        }
    )


def test_a_fresh_contour_carries_the_feedback_right_in_the_database(
    contour: Contour, owner: psycopg.Connection[TupleRow]
) -> None:
    """Половина ПЕРВАЯ, доехавшая до БАЗЫ: свежий контур несёт право в СТРОКАХ.

    **Узел читает ``app.role_capability``, а не ``DEFAULT_ROLES``, и это условие
    его существования.** Проба «только код без миграции» на узле, который читает
    объявление, зелена по построению — четвёртый случай каталога холостых проб
    (план ``06-06``). Здесь предмет другой: право доехало до СТРОК свежего
    контура, потому что онбординг читает объявление.

    Свежий контур миграцией НЕ покрыт и покрыт быть не может: ревизия ``0023``
    отрабатывает ДО того, как контур появится, и её ``insert … select`` проходит
    по пустому множеству. Значит красным этот узел делает снятие правки
    ``defaults.py`` — то есть ПЕРВАЯ половина пробы срывом. Вторая половина
    (снятие миграции данных) краснит узел в ``test_migrations.py``.
    """
    for code, expected in (("agent", False), ("manager", True), ("head", True), ("admin", True)):
        rows = {
            str(row[0])
            for row in owner.execute(
                "select rc.capability from app.role_capability as rc"
                "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
                " where rc.tenant_id = %s and r.code = %s",
                (contour.tenant_id, code),
            )
        }
        assert (FEEDBACK in rows) is expected, (
            f"в свежем контуре у роли {code} право {FEEDBACK} "
            f"{'отсутствует' if expected else 'появилось'}"
        )


# ---------------------------------------------------------------------------
# Форма кейса: ключ в ключ с золотым набором
# ---------------------------------------------------------------------------


def test_the_shape_of_a_case_matches_the_golden_set_key_for_key(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Множество ключей записи набора == множество колонок формы кейса.

    Сверка идёт с ЖИВЫМ файлом набора, а не со списком, переписанным сюда:
    список рядом был бы вторым домом формы и разошёлся бы с файлом молча.

    Сравнивается с записью группы ``routing`` БЕЗ ключа ``pair``: таких в наборе
    семнадцать из сорока пяти, то есть форма достижима и законна. ``pair``
    колонкой не заводится намеренно — он называет ПАРУ противопоставленных
    кейсов, а у кейса, приехавшего из обратной связи, пары нет: её образует тот,
    кто вливает кейс в набор.
    """
    cases = json.loads(S4_FIXTURE.read_text("utf-8"))
    shapes = {frozenset(case) for case in cases if case.get("group") == "routing"}
    assert frozenset(S4_CASE_KEYS) in shapes, (
        f"форма кейса {sorted(S4_CASE_KEYS)} не встречается в золотом наборе: "
        f"{sorted(sorted(shape) for shape in shapes)}"
    )

    columns = {
        str(row[0])
        for row in owner.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'app' and table_name = 'agent_eval_case'"
        )
    }
    missing = sorted(set(S4_CASE_KEYS) - columns)
    assert missing == [], (
        f"ключи набора без своей колонки: {missing}. Экспорт «БД → JSON» обязан "
        f"быть переименованием ноля колонок — иначе форматы разойдутся на границе"
    )


def test_the_group_of_a_case_is_a_group_the_golden_set_already_knows() -> None:
    """Кейс приезжает в ту группу, что уже есть в наборе, а не в новую.

    Новая группа была бы вторым набором под видом одного: сравнивать перемеры с
    ней было бы не с чем. ``routing`` — потому что все четыре причины P6-18
    говорят об ОДНОМ и том же: «вход → команда и аргументы» назван неверно.
    """
    groups = {str(case.get("group")) for case in json.loads(S4_FIXTURE.read_text("utf-8"))}
    assert CASE_GROUP in groups, f"группы золотого набора: {sorted(groups)}"
    assert CASE_GROUP == "routing"


# ---------------------------------------------------------------------------
# Запись кейса
# ---------------------------------------------------------------------------


async def test_marking_an_agent_action_lands_a_case_in_the_form_of_the_golden_set(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверяется ДОМЕННАЯ таблица, а не исход шины.

    «Команда прошла» и «кейс существует» — разные утверждения, и первое зелено у
    обработчика, который не написал ничего.

    ``expected_tool`` и ``expected_args`` остаются ПУСТЫМИ, и это решение:
    человек говорит «не так», а не «вот как» — закрытый список из четырёх причин
    правильного ответа не содержит. Записать сюда выбранный агентом инструмент
    значило бы объявить неверный ответ верным ровно в том файле, которым верность
    и меряется.
    """
    client_id, action_id, run_id = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK)

    outcome = await CommandBus(database).execute(
        _feedback(client_id, action_id=action_id),
        actor,
        idempotency_key=f"feedback-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"пометка не прошла шину: {outcome}"

    cases = cases_of(owner, domain.tenant_id)
    assert len(cases) == 1, f"кейсов в таблице: {len(cases)}"
    case = cases[0]
    assert case["group"] == CASE_GROUP
    assert case["reason"] == "wrong_action"
    assert case["text"] == LETTER_BODY, (
        "в кейс уехал не тот вход: модель на обосновании видит "
        "`body.strip() or subject.strip()` (loop.py:864)"
    )
    assert case["expected_tool"] is None, "неверный ответ записан как правильный"
    assert case["expected_args"] is None
    assert case["action_id"] == action_id
    assert case["run_id"] == run_id
    assert case["client_id"] == client_id
    assert case["created_by"] == domain.admin.user_id


async def test_the_why_of_a_case_is_written_by_code_and_names_no_prose_of_a_human(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``why`` собирается из ПРИЧИНЫ и ИМЕНИ команды, а не пишется человеком.

    Довод — P6-18, и он сильнее довода про форму: свободное поле есть канал,
    которым в оценочный набор попадут персональные данные и цитаты переписки, а
    набор живёт в репозитории. Поэтому у команды нет ни одного текстового поля, а
    ``why`` строит код из двух известных ему величин.
    """
    client_id, action_id, _ = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK)

    await CommandBus(database).execute(
        _feedback(client_id, action_id=action_id, reason="wrong_client"),
        actor,
        idempotency_key=f"feedback-{uuid.uuid4()}",
    )

    why = str(cases_of(owner, domain.tenant_id)[0]["why"])
    assert REASON_WORDING["wrong_client"] in why, why
    assert "client.add_note" in why, f"в why нет имени выбранной команды: {why}"

    fields = set(MarkAgentActionIncorrect.model_fields)
    assert fields == {"client_id", "reason", "action_id", "run_id"}, (
        f"у команды появилось поле сверх четырёх объявленных: {sorted(fields)}. "
        f"Свободный текст — это канал персональных данных в репозиторий"
    )


async def test_a_turn_can_be_marked_by_its_run_and_not_only_by_one_action(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Обе половины AUDIT-10: помечается и ДЕЙСТВИЕ, и ОТВЕТ хода.

    Ход без единого действия (``escalated``, ``nothing_to_do``) действия не
    оставляет вовсе — значит без этой половины неверный ОТВЕТ агента пометить
    было бы нечем, и требование закрывалось бы наполовину.
    """
    client_id, _, run_id = await an_agent_action(database, domain, owner, agent_user, monkeypatch)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK)

    outcome = await CommandBus(database).execute(
        _feedback(client_id, run_id=run_id, reason="not_needed"),
        actor,
        idempotency_key=f"feedback-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"пометка хода не прошла шину: {outcome}"

    case = cases_of(owner, domain.tenant_id)[0]
    assert case["run_id"] == run_id
    assert case["action_id"] is None, "ход помечен, а в кейсе появилось чужое действие"
    assert case["text"] == LETTER_BODY


async def test_a_case_names_either_an_action_or_a_turn_and_never_neither() -> None:
    """Кейс без происхождения не собирается: «откуда взялся» — часть записи."""
    with pytest.raises(ValidationError):
        MarkAgentActionIncorrect(client_id=ClientId(uuid.uuid4()), reason="wrong_action")


# ---------------------------------------------------------------------------
# Скоуп: кейс о невидимой карточке не создаётся
# ---------------------------------------------------------------------------


async def test_a_case_about_an_invisible_card_is_not_created(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Текст письма копируется ПОД ВИДИМОСТЬЮ помечающего.

    Менеджер, не отвечающий за карточку, получает тот же 404, что при чтении
    карточки: «нет» и «не видно» неразличимы по построению (D-18) —
    RESTRICTIVE-политика ревизии ``0005`` отсекает строку до ``where``.

    Без этого узла обратная связь была бы каналом выноса переписки: пометить
    чужое действие и прочитать его письмо в экспорте.
    """
    client_id, action_id, _ = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    stranger = human_actor_with_caps(domain.manager.user_id, domain.tenant_id, FEEDBACK)

    with pytest.raises(SubjectNotFound):
        await CommandBus(database).execute(
            _feedback(client_id, action_id=action_id),
            stranger,
            idempotency_key=f"feedback-{uuid.uuid4()}",
        )
    assert cases_of(owner, domain.tenant_id) == [], "кейс о невидимой карточке создан"


async def test_an_action_of_another_card_is_refused(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Действие по ЧУЖОЙ карточке, названное со своим ``client_id``, отвергается.

    Иначе кейс приехал бы к субъекту, с которым ничего не происходило, а текст
    письма чужой карточки уехал бы в набор через видимую. Форма и довод —
    ``task.close``: пара «клиент + запись» проверяется ВМЕСТЕ.
    """
    client_id, action_id, _ = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    other_id = uuid.uuid4()
    owner.execute(
        "insert into public.client"
        " (id, tenant_id, legal_name, short_name, inn, responsible_user_id)"
        " values (%s, %s, %s, %s, %s, %s)",
        (other_id, domain.tenant_id, "ООО «Другое»", "Другое", "7717070000", domain.admin.user_id),
    )
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK)

    with pytest.raises(CommandRejected) as failure:
        await CommandBus(database).execute(
            _feedback(other_id, action_id=action_id),
            actor,
            idempotency_key=f"feedback-{uuid.uuid4()}",
        )
    assert str(failure.value) == ORIGIN_UNKNOWN
    assert cases_of(owner, domain.tenant_id) == []
    assert client_id != other_id


async def test_an_action_of_a_human_is_not_an_evaluation_case(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Неверным помечается действие АГЕНТА: оценочный набор мерит модель.

    Действие человека кейсом не становится ни при какой причине — иначе набор
    накопил бы записи, у которых «правильного ответа модели» не существует.
    """
    client_id = seed_client(owner, domain)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, NOTE_CREATE, FEEDBACK)
    bus = CommandBus(database)
    written = await bus.execute(
        AddClientNote(client_id=ClientId(client_id), body="Заметка человека."),
        actor,
        idempotency_key=f"note-{uuid.uuid4()}",
    )

    with pytest.raises(CommandRejected) as failure:
        await bus.execute(
            _feedback(client_id, action_id=int(written.action_id)),
            actor,
            idempotency_key=f"feedback-{uuid.uuid4()}",
        )
    assert str(failure.value) == NOT_THE_AGENTS_DOING
    assert cases_of(owner, domain.tenant_id) == []


async def test_a_turn_without_a_readable_letter_gives_no_case(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
) -> None:
    """Кейс без ВХОДА не создаётся: набор состоит из «вход → правильный ответ».

    Ход, чей триггер не читается (письмо ушло переиндексацией, вид триггера
    другой), кейсом стать не может: запись без ``text`` — это половина кейса,
    выдающая себя за целый, и в наборе она мерила бы пустоту.
    """
    client_id = seed_client(owner, domain)
    run_id = a_run(owner, domain, client_id, agent_user, uuid.uuid4())
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK)

    with pytest.raises(CommandRejected) as failure:
        await CommandBus(database).execute(
            _feedback(client_id, run_id=run_id),
            actor,
            idempotency_key=f"feedback-{uuid.uuid4()}",
        )
    assert str(failure.value) == NO_TRIGGER_TEXT
    assert cases_of(owner, domain.tenant_id) == []


# ---------------------------------------------------------------------------
# Откат: «я передумал» работает generic-механизмом
# ---------------------------------------------------------------------------


async def test_reverting_the_mark_removes_the_case(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Откат пометки удаляет кейс обратным диффом. Компенсации нет и не нужно."""
    from corecrm.app.commands.action_revert import RevertAction

    client_id, action_id, _ = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    bus = CommandBus(database)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK, ACTION_REVERT)
    marked = await bus.execute(
        _feedback(client_id, action_id=action_id),
        actor,
        idempotency_key=f"feedback-{uuid.uuid4()}",
    )
    assert cases_of(owner, domain.tenant_id), "кейса нет — откатывать нечего"

    outcome = await bus.execute(
        RevertAction(action_id=int(marked.action_id), subject_id=ClientId(client_id)),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"откат не прошёл: {outcome}"
    assert cases_of(owner, domain.tenant_id) == [], "откат пометки оставил кейс"


async def test_reverting_the_revert_brings_the_case_back(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Откат отката возвращает кейс — и это НЕ формальность, а рубеж имени.

    ``group`` — ЗАРЕЗЕРВИРОВАННОЕ слово PostgreSQL, и колонка так названа
    сознательно: экспорт «БД → JSON» обязан быть переименованием ноля колонок.
    Обратный дифф операции ``D`` перечисляет ВСЕ пишущие колонки таблицы
    (``action_revert._INSERT_TEMPLATE``), поэтому этот путь — единственное место
    продукта, где имя колонки попадает в SQL списком. Узел краснеет ``syntax
    error at or near "group"``, если идентификаторы журнала перестанут
    заключаться в кавычки.
    """
    from corecrm.app.commands.action_revert import RevertAction

    client_id, action_id, _ = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    bus = CommandBus(database)
    actor = human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK, ACTION_REVERT)
    marked = await bus.execute(
        _feedback(client_id, action_id=action_id),
        actor,
        idempotency_key=f"feedback-{uuid.uuid4()}",
    )
    reverted = await bus.execute(
        RevertAction(action_id=int(marked.action_id), subject_id=ClientId(client_id)),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert cases_of(owner, domain.tenant_id) == []

    outcome = await bus.execute(
        RevertAction(action_id=int(reverted.action_id), subject_id=ClientId(client_id)),
        actor,
        idempotency_key=f"revert-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", f"откат отката не прошёл: {outcome}"
    restored = cases_of(owner, domain.tenant_id)
    assert len(restored) == 1, "откат отката не вернул кейс"
    assert restored[0]["group"] == CASE_GROUP
    assert restored[0]["text"] == LETTER_BODY


# ---------------------------------------------------------------------------
# Экспорт: вливание кейса в прибор — РЕШЕНИЕ ЧЕЛОВЕКА, а не побочный эффект
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    """Итог подпроцесса: код, ДАННЫЕ и диагностика — три разных предмета."""

    returncode: int
    stdout: str
    stderr: str


def run_cli(environment: dict[str, str], *arguments: str) -> Run:
    """Запустить ``corecrm`` отдельным процессом и разобрать его потоки ПОРОЗНЬ.

    Подпроцессом, а не вызовом ``main()`` в этом же процессе: предмет узла —
    ПОДКОМАНДА как её запустит человек, включая разбор аргументов и код выхода.
    Форма взята у ``test_migrations.py`` дословно.

    **Потоки декодируются РАЗНЫМИ правилами, и это не придирка.** ``stdout`` —
    ДАННЫЕ с контрактом: подкоманда пишет туда UTF-8 байтами (``sys.stdout.buffer``),
    потому что JSON набора UTF-8 по объявлению, и молчаливая подмена символа
    здесь испортила бы кейс. ``stderr`` — сообщение для человека, и печатает его
    ``_say_err`` обычным ``print``, то есть в кодовой странице консоли: на
    Windows это cp1251, и строгий декодер уронил бы узел на ТЕКСТЕ ОТКАЗА, а не
    на отказе. Замерено при исполнении плана ``06-12``:
    ``UnicodeDecodeError: 'utf-8' codec can't decode byte 0xe2``.
    """
    finished = subprocess.run(
        [sys.executable, "-m", "corecrm.cli", *arguments],
        capture_output=True,
        check=False,
        env=environment,
    )
    return Run(
        returncode=finished.returncode,
        stdout=finished.stdout.decode("utf-8"),
        stderr=finished.stderr.decode(locale.getpreferredencoding(False), errors="replace"),
    )


def run_export(app_role_url: str, *arguments: str) -> Run:
    """Выгрузка кейсов под ролью ПРИЛОЖЕНИЯ.

    DSN приезжает ОКРУЖЕНИЕМ, а не флагом, и это не упрощение: строка
    подключения выбирает РОЛЬ, а роль приложения (``corecrm_app``,
    ``NOBYPASSRLS``, не владелец таблиц) — часть модели безопасности
    (докстрока :class:`~corecrm.adapters.db.uow.Database`). Именно поэтому
    выгрузка идёт под RLS, а не мимо неё.
    """
    environment = dict(os.environ)
    environment["CORECRM_DATABASE_URL"] = app_role_url
    return run_cli(environment, "agent-eval", "export", *arguments)


async def a_case_of_the_contour(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Один накопленный кейс в контуре — то, что экспорту предстоит выгрузить."""
    client_id, action_id, _ = await an_agent_action(
        database, domain, owner, agent_user, monkeypatch
    )
    await CommandBus(database).execute(
        _feedback(client_id, action_id=action_id, reason="unsupported_fact"),
        human_actor_with_caps(domain.admin.user_id, domain.tenant_id, FEEDBACK),
        idempotency_key=f"feedback-{uuid.uuid4()}",
    )


async def test_the_export_gives_cases_in_the_form_of_the_golden_set(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Выгрузка — массив записей, ключ в ключ совпадающих с записью набора S4.

    Сравнивается МНОЖЕСТВО КЛЮЧЕЙ с живым файлом, а не со списком, переписанным
    в узел: список рядом был бы вторым домом формы и разошёлся бы с набором
    молча — ровно тем способом, ради предотвращения которого колонки и названы
    чужими ключами.
    """
    await a_case_of_the_contour(database, domain, owner, agent_user, monkeypatch)

    finished = run_export(app_role_url, "--tenant", str(domain.tenant_id))
    assert finished.returncode == 0, f"экспорт упал: {finished.stderr}"

    exported = json.loads(finished.stdout)
    assert len(exported) == 1, f"выгружено записей: {len(exported)}"
    case = exported[0]
    assert set(case) == set(S4_CASE_KEYS), (
        f"форма выгруженного кейса {sorted(case)} не равна форме набора "
        f"{sorted(S4_CASE_KEYS)}: экспорт перестал быть переименованием ноля колонок"
    )

    shapes = {frozenset(item) for item in json.loads(S4_FIXTURE.read_text("utf-8"))}
    assert frozenset(case) in shapes, (
        "выгруженная запись не совпала по ключам НИ С ОДНОЙ записью золотого "
        "набора — то есть форматов стало два"
    )
    assert case["group"] == CASE_GROUP
    assert case["text"] == LETTER_BODY
    assert case["expected_tool"] is None
    assert case["expected_args"] is None
    assert REASON_WORDING["unsupported_fact"] in case["why"]


async def test_the_export_does_not_carry_the_cases_of_another_tenant(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Скоуп выгрузки — тенант запускающего, и ставит его RLS, а не фильтр.

    Проверяется ЧУЖИМ тенантом: при выгрузке под другим ``--tenant`` кейсы
    контура не видны вовсе. Роль процесса — ``corecrm_app`` (``NOBYPASSRLS``,
    не владелец), поэтому политика ``tenant_isolation`` ревизии ``0023``
    действует на него так же, как на HTTP-запрос.
    """
    await a_case_of_the_contour(database, domain, owner, agent_user, monkeypatch)

    stranger = run_export(app_role_url, "--tenant", str(uuid.uuid4()))
    assert stranger.returncode == 0, f"экспорт упал: {stranger.stderr}"
    assert json.loads(stranger.stdout) == [], (
        "выгрузка чужого тенанта вернула кейсы — RLS на таблице не действует"
    )


async def test_the_export_writes_only_where_a_human_named_it(
    database: Database,
    domain: Contour,
    owner: psycopg.Connection[TupleRow],
    agent_user: uuid.UUID,
    app_role_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--out`` пишет в НАЗВАННЫЙ файл, и золотой набор при этом не тронут.

    Второй половиной узел сверяет ``sha256`` набора ДО и ПОСЛЕ выгрузки: гейт
    неизменности в ``tests/boundary`` отвечает на вопрос «файл цел сегодня», а
    этот — на вопрос «его не трогает ИМЕННО ЭТА операция», и первый зелен даже
    если вторая допишет файл и вернёт его обратно.
    """
    await a_case_of_the_contour(database, domain, owner, agent_user, monkeypatch)
    before = S4_FIXTURE.read_bytes()

    target = tmp_path / "cases.json"
    finished = run_export(app_role_url, "--tenant", str(domain.tenant_id), "--out", str(target))
    assert finished.returncode == 0, f"экспорт упал: {finished.stderr}"
    assert finished.stdout.strip() == "", "с --out выгрузка всё равно уехала на STDOUT"

    written = json.loads(target.read_text("utf-8"))
    assert len(written) == 1 and set(written[0]) == set(S4_CASE_KEYS)
    assert S4_FIXTURE.read_bytes() == before, "выгрузка тронула золотой набор"


def test_the_export_refuses_without_a_dsn_instead_of_guessing_localhost() -> None:
    """Отказ КОНФИГУРАЦИИ кодом 78, а не подстановка умолчания.

    Форма и довод — ``corecrm relay`` дословно: отсутствие настройки объявляется
    явно. Выгрузка, молча ушедшая в чужую базу, — это не пустой файл, а кейсы
    другого контура в наборе, который лежит в репозитории.
    """
    environment = dict(os.environ)
    environment["CORECRM_DATABASE_URL"] = ""
    finished = run_cli(environment, "agent-eval", "export", "--tenant", str(uuid.uuid4()))
    assert finished.returncode == 78, f"код выхода {finished.returncode}: {finished.stderr}"
    assert finished.stdout == "", "отказ конфигурации напечатал что-то в поток ДАННЫХ"
