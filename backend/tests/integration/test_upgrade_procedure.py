"""``OPS-05``: обновление версии и путь отката — процедура, проверенная каталогом.

Три предмета, у каждого свой раздел модуля.

1. **Откат ФАЗЫ 11 до ``0040``.** Каждая из четырёх ревизий фазы откатывается
   своим узлом (``test_channel_poll.py``, ``test_tenant_provisioning.py``,
   ``test_tenant_create_command.py``, ``test_contour_journal.py``). Узел
   «каждая по отдельности» зелен и у цепочки, чьи откаты не складываются в
   обратную последовательность. Поэтому здесь откатывается фаза ЦЕЛИКОМ, и
   проверяется это запросами к каталогу по пяти родам объектов, а не
   отсутствием исключения на ``downgrade``.
2. **Процедура обновления и отката** — раздел ``docs/RUNBOOK.md``, привязанный
   узлами. Документ, на который не смотрит ни один гейт, устаревает молча.
3. **Дома версии схемы** — закрытый список под переписью продуктового дерева.

Узлы отката и круга помечены ``slow``: они опускают общую базу сессии. На
кластере контура разработки их не гоняют (быстрая полоса их не берёт), а
отдельно — только на свежем кластере testcontainers, без ``TEST_DATABASE_URL``.
"""

from __future__ import annotations

import ast
import hashlib
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.routing import APIRoute
from psycopg.rows import TupleRow
from pydantic import BaseModel

from corecrm.api.app import create_app
from corecrm.app.defaults import DEFAULT_ROLES
from corecrm.app.queries.health import ContourHealthView
from corecrm.cli import _alembic_config, migrations_path, schema_head, schema_revision
from tests.boundary.test_openapi_contract import _in_dispatch_order
from tests.conftest import APP_ROLE, BACKEND_ROOT
from tests.integration.test_migrations import SCANNED_SCHEMAS, _fingerprint, _rollback_states
from tests.integration.test_noisy_neighbour import _runbook_section
from tests.task_stage_support import forget_task_stages

# ---------------------------------------------------------------------------
# Задача 1: откат ФАЗЫ до 0040 — пять родов объектов
# ---------------------------------------------------------------------------

#: Граница фазы: последняя ревизия ДО фазы 11, полным идентификатором. Ту же
#: строку обязан назвать раздел ``RUNBOOK.md`` — это держит узел привязки.
BEFORE_PHASE: Final = "0040_duplicate_dismissal"

#: Ревизии фазы 11 в порядке применения. ЗАКРЫТЫЙ список, и он сверяется с
#: каталогом ревизий узлом
#: :func:`test_the_rollback_boundary_names_every_revision_after_0040`.
#:
#: Новая ревизия после ``0040`` краснит этот узел в БЫСТРОЙ полосе. Её автор
#: вносит её сюда, а её объекты — в :data:`PHASE_OBJECTS`. Делается это
#: осознанно, а не потому, что медленный узел однажды увидит лишнее. Медленный
#: узел её объекты всё равно поймает: всё, что откат снял сверх объявленного,
#: он печатает как «унесено сверх фазы».
#:
#: **Фаза 12 продолжает этот закрытый список, а не заводит свой** (план
#: ``12-07``, ревизия ``0045_tenant_config``; план ``12-12``, ревизия
#: ``0046_identity_match_key``). Граница релиза осталась ``0040``:
#: откат выпуска до ``BEFORE_PHASE`` снимает и объекты фазы 12, и узел обязан
#: знать их поимённо — иначе он печатал бы их как «унесено сверх фазы».
#: ``BEFORE_PHASE`` и раздел ``RUNBOOK.md`` «Обновление версии и откат» не
#: меняются: пример процедуры по-прежнему откатывает до той же границы, а
#: проверенный откат стал длиннее на ревизии фазы 12.
#:
#: **Фаза 12.1 — тем же списком** (план ``12.1-09``, ревизия ``0047_tenant_tombstone``).
#: Её ревизия первой в проекте ОТЗЫВАЕТ право, а не выдаёт: откат возвращает табличные
#: ``update, delete`` на ``app.tenant``, и без :data:`PHASE_REVOKED` узел читал бы их как
#: «заведено откатом».
PHASE_REVISIONS: Final[tuple[str, ...]] = (
    "0041_channel_poll_success",
    "0042_tenant_provisioning",
    "0043_contour_commands",
    "0044_contour_journal",
    "0045_tenant_config",
    # План ``12-12``: ключ сравнения идентичности (точка ``identity.canonicalize``).
    "0046_identity_match_key",
    # План ``12.1-09``: надгробие контура, три охраны, обезличивание, права на реестр.
    "0047_tenant_tombstone",
    # План ``12.1-12``: АТС контура в его строке телефонии, дверь процесса ``ari``.
    "0048_telephony_pbx",
    # План ``12.1-13``: дорожки записи звонка и дверь сметания телефонии процесса ``sweep``.
    "0049_call_tracks",
    # План ``12.1-15``: момент заявки расшифровки и третья ветка двери сметания.
    "0050_transcription_claim_moment",
    # План ``12.1-17``: ключ отправителя реплики мессенджера (критерий 20, ``D-12-21``).
    "0051_messenger_sender_match_key",
    # План ``12.1-22``: индексы связи письма и звонка с записью ленты (критерий 26, ``D-12-39``).
    # Объектов пяти родов у неё нет — индексы в :data:`PHASE_OBJECTS` не входят.
    "0052_interaction_link_indexes",
    # План ``12.1-23``: дверь «слаг занят» — отказ контуру, заложенному не проходом (``D-12-38``).
    "0053_contour_slug_door",
    # План ``12.1-23``: проверка живости контура при установке тенанта (``D-12.1-21``).
    "0054_contour_liveness",
    # План ``12.2-01``: этапы задач контура, ранг карточки и рубеж «закрыта ⇔ финальный этап».
    "0055_task_board",
    # Поверхность MCP: ключи внешних агентов и дверь опознания ключа.
    "0056_mcp_token",
)

#: Пять родов объектов в порядке проверок узла отката.
KINDS: Final[tuple[str, ...]] = ("tables", "columns", "rights", "routines", "capabilities")

#: Что фаза 11 положила в схему и в данные прав — ЛИТЕРАЛАМИ, по родам.
#:
#: Константы ревизий сюда не импортируются намеренно: узел читает БАЗУ, а не
#: декларацию. Ревизия, чей ``upgrade`` выдал право, которого нет в её
#: константах, прошла бы сверку с собственными константами молча.
#:
#: Сверяется РАЗНОСТЬ: что было на ``head`` и исчезло после отката, обязано
#: совпасть с этим списком ТОЧНО. Красно в обе стороны: объявленное, но
#: оставленное — откат неполон; снятое сверх объявленного — откат унёс чужое
#: (строчный ``revoke`` вместо колоночного, о котором предупреждает ``0041``)
#: либо пришла ревизия, которой список не знает.
PHASE_OBJECTS: Final[dict[str, frozenset[str]]] = {
    # 0044: журнал отказов контура. 0045: конфигурация контура и байты логотипа.
    # 0049: дорожки записи звонка — по строке на плечо. 0055: этапы задач контура.
    # 0056: ключи внешних агентов (MCP).
    "tables": frozenset(
        {
            "app.contour_error",
            "app.tenant_config",
            "app.tenant_logo",
            "app.call_track",
            "app.task_stage",
            "app.mcp_token",
        }
    ),
    # 0041: величина последнего успешного опроса на трёх конфигах каналов.
    # Колонки самой таблицы журнала сюда не входят: род (2) смотрит колонки
    # ТАБЛИЦ, ПЕРЕЖИВШИХ откат, иначе оставленная таблица красила бы его заодно.
    "columns": frozenset(
        {
            "app.mailbox.last_success_at",
            "app.messenger_channel.last_success_at",
            "app.telephony_config.last_success_at",
            # 0046: ключ сравнения идентичности рядом со значением «как записано».
            "public.identity.match_key",
            # 0047: надгробие контура — строка реестра остаётся, слаг занят навсегда.
            "app.tenant.deleted_at",
            # 0048: АТС контура и политика копии записи на АТС — в строке телефонии.
            "app.telephony_config.pbx_host",
            "app.telephony_config.pbx_port",
            "app.telephony_config.pbx_app",
            "app.telephony_config.pbx_username",
            "app.telephony_config.pbx_password_file",
            "app.telephony_config.keep_copy_on_pbx",
            # 0050: момент заявки расшифровки — часы возврата зависшей (критерий 15).
            "app.call.transcription_claimed_at",
            # 0051: ключ отправителя реплики — соединение карточки по ключу (критерий 20).
            "app.messenger_message.sender_match_key",
            # 0055: этап задачи на доске и ручной порядок карточки внутри этапа.
            "app.task.stage_id",
            "app.task.rank",
        }
    ),
    # 0041 — колоночные гранты, 0044 — табличные на журнал, 0042 — дверь.
    "rights": frozenset(
        {
            "UPDATE on app.mailbox.last_success_at",
            "UPDATE on app.messenger_channel.last_success_at",
            "UPDATE on app.telephony_config.last_success_at",
            "SELECT on app.contour_error",
            "INSERT on app.contour_error",
            "DELETE on app.contour_error",
            "EXECUTE on app.provision_default_roles(uuid, jsonb)",
            # 0045: табличные на конфигурацию и байты, колоночный update конфигурации
            # без ключа и запрет по праву на канале — колоночными insert и update.
            # Наблюдения канала (`last_seen_at`, `last_success_at`) откат 0045 НЕ
            # трогает: первую ставит 0026, вторую — 0041 выше.
            "SELECT on app.tenant_config",
            "INSERT on app.tenant_config",
            "UPDATE on app.tenant_config.regulated_41fz",
            "UPDATE on app.tenant_config.accent_light",
            "UPDATE on app.tenant_config.accent_foreground_light",
            "UPDATE on app.tenant_config.accent_dark",
            "UPDATE on app.tenant_config.accent_foreground_dark",
            "UPDATE on app.tenant_config.logo_sha256",
            "UPDATE on app.tenant_config.logo_mime",
            "UPDATE on app.tenant_config.logo_width",
            "UPDATE on app.tenant_config.logo_height",
            "UPDATE on app.tenant_config.layer_tools",
            "UPDATE on app.tenant_config.identity_canonicalize",
            "UPDATE on app.tenant_config.updated_at",
            "SELECT on app.tenant_logo",
            "INSERT on app.tenant_logo",
            "INSERT on app.messenger_channel.tenant_id",
            "INSERT on app.messenger_channel.channel",
            "INSERT on app.messenger_channel.forbidden_by_law",
            "UPDATE on app.messenger_channel.forbidden_by_law",
            # 0046: колоночный update ключа — объявление писателя пересчёта (12-14);
            # табличные гранты 0003 на public.identity откат не трогает.
            "UPDATE on public.identity.match_key",
            # 0047: вместо табличных update, delete — колоночный update (id): блокировка
            # строки реестра `for no key update` в pipeline.create и agent.account_create;
            # вместо табличного insert — колонки tenant.create (без deleted_at).
            "UPDATE on app.tenant.id",
            "INSERT on app.tenant.id",
            "INSERT on app.tenant.slug",
            "INSERT on app.tenant.display_name",
            "INSERT on app.tenant.timezone",
            # 0048: колоночный update шести колонок АТС — писатель `tenant.set_telephony`;
            # табличный insert 0031 новые колонки покрывает сам. Дверь процесса `ari`.
            "UPDATE on app.telephony_config.pbx_host",
            "UPDATE on app.telephony_config.pbx_port",
            "UPDATE on app.telephony_config.pbx_app",
            "UPDATE on app.telephony_config.pbx_username",
            "UPDATE on app.telephony_config.pbx_password_file",
            "UPDATE on app.telephony_config.keep_copy_on_pbx",
            "EXECUTE on app.telephony_list()",
            # 0049: дорожки — select, insert и delete (сметание и откат команды), без update;
            # дверь сметания телефонии процесса `sweep` — два момента параметрами.
            "SELECT on app.call_track",
            "INSERT on app.call_track",
            "DELETE on app.call_track",
            # 0050: колоночный update момента заявки — писатель заявки и возврата; дверь
            # сметания пересоздана с третьим моментом (порог зависшей расшифровки), и на
            # head стоит только она — двухпараметровую 0050 снимает.
            "UPDATE on app.call.transcription_claimed_at",
            # 0050 (D-12.1-31): колоночный update подтверждения снятия копии на АТС — писатель
            # процесс ari. Сама колонка в род (2) не входит: таблица дорожек откат не переживает.
            "UPDATE on app.call_track.pbx_copy_removed_at",
            # 0050 (D-12.1-34): колоночный update отметки «копия оставлена на АТС по политике
            # контура» — тот же писатель; повтор снятия такую копию не трогает.
            "UPDATE on app.call_track.pbx_copy_kept_at",
            "EXECUTE on app.telephony_sweep_tenants"
            "(timestamp with time zone, timestamp with time zone, timestamp with time zone)",
            # 0051: колоночный update ключа отправителя — объявление писателя пересчёта
            # (`tenant.set_layer`); табличные select, insert, update 0026 откат не трогает.
            "UPDATE on app.messenger_message.sender_match_key",
            # 0053: дверь «слаг занят» прохода tenant configure (D-12-38).
            "EXECUTE on app.contour_slug_taken(text)",
            # 0054: проверка живости контура — роли приложения (D-12.1-21).
            "EXECUTE on app.assert_contour_alive(uuid)",
            # 0055: этапы задач — select, insert и колоночный update (is_final неизменяем,
            # delete не выдан); задача — колоночный update вместо табличного 0022 (писатели
            # client.merge, task.close, команды доски, generic-откат); рубеж — роли приложения.
            "SELECT on app.task_stage",
            "INSERT on app.task_stage",
            "UPDATE on app.task_stage.name",
            "UPDATE on app.task_stage.position",
            "UPDATE on app.task_stage.archived_at",
            "UPDATE on app.task_stage.updated_at",
            "UPDATE on app.task.client_id",
            "UPDATE on app.task.closed_at",
            "UPDATE on app.task.stage_id",
            "UPDATE on app.task.rank",
            "EXECUTE on app.task_stage_fits()",
            # 0056: роль приложения читает ключи и отмечает момент обращения; выпуск и отзыв —
            # только владельцем схемы (`corecrm mcp issue|revoke`). Дверь опознания ключа.
            "SELECT on app.mcp_token",
            "UPDATE on app.mcp_token.last_used_at",
            "EXECUTE on app.resolve_mcp_token(text)",
        }
    ),
    # 0042: дверь провижининга и триггер аудита реестра контуров. 0045: триггер
    # аудита конфигурации контура.
    "routines": frozenset(
        {
            "function app.provision_default_roles(uuid, jsonb)",
            "trigger zz_audit on app.tenant",
            "trigger zz_audit on app.tenant_config",
            # 0046: умолчание ключа для вставки мимо продукта — match_key := value.
            "function public.identity_match_key_default()",
            "trigger identity_match_key_default on public.identity",
            # 0047: обезличивание журналов удалённого контура — только владельцем.
            "function app.depersonalise_contour(uuid)",
            # 0048: перечень АТС всех контуров для процесса `ari`.
            "function app.telephony_list()",
            # 0049: тенанты с работой сметания телефонии; аудит дорожек — ради отката команды.
            # 0050: та же дверь с третьим моментом — порогом зависшей расшифровки.
            "function app.telephony_sweep_tenants"
            "(timestamp with time zone, timestamp with time zone, timestamp with time zone)",
            "trigger zz_audit on app.call_track",
            # 0051: умолчание ключа отправителя для вставки мимо продукта — ключ := отправитель.
            "function app.messenger_message_sender_match_key_default()",
            "trigger messenger_message_sender_match_key_default on app.messenger_message",
            # 0053: дверь «слаг занят» — отказ контуру, заложенному не проходом (D-12-38).
            "function app.contour_slug_taken(text)",
            # 0054: живость контура при установке тенанта — for key share и отказ TD002.
            "function app.assert_contour_alive(uuid)",
            # 0055: рубеж «закрыта ⇔ финальный этап; этап живой» и аудит этапов задач.
            "function app.task_stage_fits()",
            "trigger task_stage_fits on app.task",
            "trigger zz_audit on app.task_stage",
            # 0056: дверь опознания ключа MCP — тенант ещё неизвестен.
            "function app.resolve_mcp_token(text)",
        }
    ),
    # 0043 — три права заведения контура, 0044 — право чтения журнала. Только
    # администратору: остальные роли их не получают ни в одном доме.
    "capabilities": frozenset(
        {
            "admin: tenant:create",
            "admin: user:create",
            "admin: pipeline:create",
            "admin: contour:read",
            # 0045: три объявления заказчика о контуре — тема, класс, слой.
            "admin: tenant:theme",
            "admin: tenant:legal_class",
            "admin: tenant:layer",
            # 0048: настройка телефонии контура — АТС, срок хранения, политика копии.
            "admin: tenant:telephony",
            # 0055: перенос задачи по этапам — трём ролям людей и агенту; настройка этапов
            # задач — только администратору.
            "admin: task:move",
            "head: task:move",
            "manager: task:move",
            "agent: task:move",
            "admin: task_stage:create",
            "admin: task_stage:rename",
            "admin: task_stage:reorder",
            "admin: task_stage:archive",
        }
    ),
}

#: Что фаза ОТОЗВАЛА — по родам. Откат обязан это вернуть, а на ``head`` этого быть не
#: должно. Без списка возврат читался бы как «заведено откатом» (графа :class:`Gap`), а
#: откат, НЕ вернувший отозванное, был бы зелёным: прежний узел смотрит лишь на снятое.
#:
#: 0047: роль приложения теряет табличные ``update``, ``delete`` и ``insert`` на реестре —
#: иначе она поставила бы надгробие своему контуру (или вставила бы строку, рождённую
#: надгробием) и тем открыла бы себе правку журнала.
#:
#: 0055: табличный ``update`` на ``app.task`` (``0022``) сужен до колонок ``client_id``,
#: ``closed_at``, ``stage_id``, ``rank`` — второй в проекте отзыв права (форма ``0047``).
PHASE_REVOKED: Final[dict[str, frozenset[str]]] = {
    "rights": frozenset(
        {
            "UPDATE on app.tenant",
            "DELETE on app.tenant",
            "INSERT on app.tenant",
            "UPDATE on app.task",
        }
    ),
}

#: Показания каталога по пяти родам.
Readings = dict[str, frozenset[str]]


@dataclass(frozen=True)
class Gap:
    """Расхождение отката с объявленным составом фазы по одному роду объектов."""

    #: Объявленное, которое после отката осталось на месте.
    left: tuple[str, ...]
    #: Снятое откатом сверх объявленного.
    beyond: tuple[str, ...]
    #: Появившееся после отката, хотя на ``head`` его не было.
    added: tuple[str, ...]
    #: Объявленное, которого прибор не видит даже на ``head``: чтение слепо
    #: либо список устарел. Без этой графы слепое чтение было бы зелёным.
    unseen: tuple[str, ...]
    #: Отозванное фазой (:data:`PHASE_REVOKED`), которое откат НЕ вернул.
    unreturned: tuple[str, ...] = ()
    #: Объявленное отозванным, но стоящее на ``head``: отзыв не исполнен либо список устарел.
    unrevoked: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(
            self.left
            or self.beyond
            or self.added
            or self.unseen
            or self.unreturned
            or self.unrevoked
        )

    def __str__(self) -> str:
        parts = (
            ("оставлено откатом", self.left),
            ("унесено сверх фазы", self.beyond),
            ("заведено откатом", self.added),
            ("объявлено, но не видно на head", self.unseen),
            ("отозвано фазой, но не возвращено откатом", self.unreturned),
            ("объявлено отозванным, но стоит на head", self.unrevoked),
        )
        return "; ".join(f"{name}: {list(items)}" for name, items in parts if items)


def _gap(kind: str, at_head: Readings, rolled: Readings) -> Gap:
    """Сверить разность «head минус откат» по роду ``kind`` с объявленным составом."""
    head, back = at_head[kind], rolled[kind]
    if kind == "columns":
        surviving = at_head["tables"] & rolled["tables"]
        head = frozenset(item for item in head if item.rpartition(".")[0] in surviving)
        back = frozenset(item for item in back if item.rpartition(".")[0] in surviving)
    declared = PHASE_OBJECTS[kind]
    revoked = PHASE_REVOKED.get(kind, frozenset())
    return Gap(
        left=tuple(sorted(declared & back)),
        beyond=tuple(sorted((head - back) - declared)),
        added=tuple(sorted((back - head) - revoked)),
        unseen=tuple(sorted(declared - head)),
        unreturned=tuple(sorted(revoked - back)),
        unrevoked=tuple(sorted(revoked & head)),
    )


def _column_rights(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Колоночные гранты роли приложения — из ``pg_attribute.attacl``.

    Не из ``information_schema.column_privileges``: это представление
    разворачивает ТАБЛИЧНЫЙ грант в строку на каждую колонку, и колонки журнала
    попали бы в род (3) дважды — грантом таблицы и его тенью. ``attacl`` несёт
    только то, что выдано колонке, и по нему видно ровно ``update
    (last_success_at)`` ревизии ``0041``. Видно и то, что строчный ``revoke``
    снял бы заодно с соседних колонок.
    """
    return frozenset(
        f"{row[0]} on {row[1]}"
        for row in conn.execute(
            """
            select acl.privilege_type, n.nspname || '.' || c.relname || '.' || a.attname
              from pg_attribute as a
              join pg_class as c on c.oid = a.attrelid
              join pg_namespace as n on n.oid = c.relnamespace
              cross join lateral aclexplode(a.attacl) as acl
              join pg_roles as r on r.oid = acl.grantee
             where n.nspname = any(%s) and r.rolname = %s
               and a.attnum > 0 and not a.attisdropped
            """,
            (SCANNED_SCHEMAS, APP_ROLE),
        )
    )


def _routine_rights(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Права роли приложения на функции — из ``pg_proc.proacl``, по сигнатуре.

    Сигнатура, а не ``specific_name`` из ``information_schema.routine_privileges``:
    там к имени приклеен oid, а он меняется при пересоздании функции. Тогда
    повторный ``upgrade`` выглядел бы как новое право.
    """
    return frozenset(
        f"{row[0]} on {row[1]}"
        for row in conn.execute(
            """
            select acl.privilege_type,
                   n.nspname || '.' || p.proname || '(' || oidvectortypes(p.proargtypes) || ')'
              from pg_proc as p
              join pg_namespace as n on n.oid = p.pronamespace
              cross join lateral aclexplode(p.proacl) as acl
              join pg_roles as r on r.oid = acl.grantee
             where n.nspname = any(%s) and r.rolname = %s
            """,
            (SCANNED_SCHEMAS, APP_ROLE),
        )
    )


def _routines(conn: psycopg.Connection[TupleRow]) -> frozenset[str]:
    """Функции наблюдаемых схем по сигнатуре и пользовательские триггеры таблиц.

    Тела функций этот род не сверяет: ``0043`` переписывает тело
    ``audit.log_change`` и при откате возвращает тело ``0004``. Тела сверяет
    круг (:func:`test_the_phase_downgrade_upgrade_roundtrip_returns_the_fingerprint`)
    против эталона ``0040``.
    """
    functions = {
        f"function {row[0]}"
        for row in conn.execute(
            """
            select n.nspname || '.' || p.proname || '(' || oidvectortypes(p.proargtypes) || ')'
              from pg_proc as p
              join pg_namespace as n on n.oid = p.pronamespace
             where n.nspname = any(%s)
            """,
            (SCANNED_SCHEMAS,),
        )
    }
    triggers = {
        f"trigger {row[0]} on {row[1]}"
        for row in conn.execute(
            """
            select t.tgname, n.nspname || '.' || c.relname
              from pg_trigger as t
              join pg_class as c on c.oid = t.tgrelid
              join pg_namespace as n on n.oid = c.relnamespace
             where n.nspname = any(%s) and not t.tgisinternal
            """,
            (SCANNED_SCHEMAS,),
        )
    }
    return frozenset(functions | triggers)


def _capabilities(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> frozenset[str]:
    """Выданные права ролей контура узла: ``код роли: capability``."""
    return frozenset(
        f"{row[0]}: {row[1]}"
        for row in conn.execute(
            "select r.code, rc.capability from app.role_capability as rc"
            "  join app.role as r on r.tenant_id = rc.tenant_id and r.id = rc.role_id"
            " where rc.tenant_id = %s",
            (tenant_id,),
        )
    )


def _readings(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> Readings:
    """Пять показаний каталога.

    Таблицы, колонки и табличные гранты берутся из ``_fingerprint``, тем же
    прибором, что у кругов ``test_migrations.py``. Остальное он не видит —
    колоночные гранты, права на функции, сами функции, триггеры и данные прав —
    и это читается здесь.
    """
    fingerprint = _fingerprint(conn)
    table_rights = {
        f"{privilege} on {schema}.{table}"
        for schema, table, _grantee, privilege in fingerprint["grants"]
    }
    return {
        "tables": frozenset(f"{schema}.{table}" for schema, table, *_ in fingerprint["tables"]),
        "columns": frozenset(
            f"{schema}.{table}.{column}" for schema, table, column, *_ in fingerprint["columns"]
        ),
        "rights": frozenset(table_rights) | _column_rights(conn) | _routine_rights(conn),
        "routines": _routines(conn),
        "capabilities": _capabilities(conn, tenant_id),
    }


def _a_contour_laid_by_default_roles(conn: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Контур на ``head`` с ролями и правами ровно из ``DEFAULT_ROLES``.

    Строится владельцем, потому что дверь провижининга — объект самой фазы. На
    свежем кластере контуров нет вовсе, и без этого контура род (5) был бы
    зелёным на любом откате: `_revoke` ревизий снимал бы права у пустого
    множества ролей.
    """
    tenant_id = uuid.uuid4()
    conn.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (tenant_id, f"t-{tenant_id.hex[:12]}", "Контур отката фазы 11"),
    )
    for role, defaults in DEFAULT_ROLES.items():
        role_id = uuid.uuid4()
        conn.execute(
            "insert into app.role (id, tenant_id, code, display_name) values (%s, %s, %s, %s)",
            (role_id, tenant_id, role.value, defaults.display_name),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                "insert into app.role_capability (tenant_id, role_id, capability)"
                " values (%s, %s, %s)",
                [(tenant_id, role_id, capability) for capability in sorted(defaults.capabilities)],
            )
    return tenant_id


def _drop_contour(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> None:
    """Убрать контур узла: этапы задач, права, роли, строку реестра.

    Этапы — потому что повторный ``upgrade head`` после отката проходит ``0055``, а она
    засевает этапы КАЖДОМУ живому контуру кластера, этому тоже: без их снятия строка реестра
    не удалилась бы (внешний ключ ``app.task_stage``). Таблицы на кластере может не быть —
    узел, упавший посередине цепочки, оставил бы базу ниже ``0055``.
    """
    forget_task_stages(conn, tenant_id)
    conn.execute("delete from app.role_capability where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.role where tenant_id = %s", (tenant_id,))
    conn.execute("delete from app.tenant where id = %s", (tenant_id,))


@pytest.mark.slow
@pytest.mark.db
def test_the_phase_rollback_reaches_the_state_of_0040(migrated_db: str) -> None:
    """Контур, откатанный до ``0040``, — контур, в котором фазы 11 не существует.

    Проверяется ЗАПРОСОМ к каталогу, а не отсутствием исключения на
    ``downgrade``: ревизия, чей ``downgrade`` оставляет таблицу, право или
    функцию, объявляет откат существующим и им не является. Пять родов
    объектов — пять утверждений с пятью сообщениями. Одно сообщение «откат
    неполон» пришлось бы чинить перебором пяти каталогов.

    **Пятый род — тот, которого у прежних фаз не было.** Права ролей — это
    ДАННЫЕ (``app.role_capability``), а не схема. Откат, снявший таблицы и
    функции и оставивший выданные capability, оставляет контур в состоянии,
    которого не было никогда: на ``0040`` такого права не существует, а у
    администратора оно есть.

    ``finally: upgrade(head)`` стоит ДО первого утверждения: узел, упавший
    посередине цепочки, оставил бы недомигрированную базу всем последующим
    узлам сессии.

    **Отказ повторного ``upgrade`` не заслоняет вердикт каталога.** Откат,
    оставивший объект, ломает повторный ``upgrade`` (замер пробы: дверь,
    оставленная откатом ``0042``, даёт ``DuplicateFunction`` на ``create
    function``). Сообщение драйвера называет следствие, а не то, что оставил
    откат. Поэтому отказ запоминается, пять проверок идут по показаниям отката,
    и только потом отказ поднимается.
    """
    cfg = _alembic_config(migrated_db)
    tenant_id: uuid.UUID | None = None
    upgrade_failure: Exception | None = None
    restored: Readings | None = None
    try:
        try:
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                tenant_id = _a_contour_laid_by_default_roles(conn)
                at_head = _readings(conn, tenant_id)
            command.downgrade(cfg, BEFORE_PHASE)
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                rolled = _readings(conn, tenant_id)
        finally:
            # Если упал сам downgrade, его исключение поднимется после этого
            # блока: запомненный отказ upgrade его не подменяет.
            try:
                command.upgrade(cfg, "head")
            except Exception as failure:
                upgrade_failure = failure
        if upgrade_failure is None:
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                restored = _readings(conn, tenant_id)
    finally:
        if tenant_id is not None:
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                _drop_contour(conn, tenant_id)

    tables = _gap("tables", at_head, rolled)
    assert not tables, (
        f"(1) ТАБЛИЦЫ: откат фазы до {BEFORE_PHASE} разошёлся с составом фазы — {tables}"
    )

    columns = _gap("columns", at_head, rolled)
    assert not columns, (
        f"(2) КОЛОНКИ таблиц, переживших откат: откат фазы до {BEFORE_PHASE} разошёлся с "
        f"составом фазы — {columns}"
    )

    rights = _gap("rights", at_head, rolled)
    assert not rights, (
        f"(3) ПРАВА роли {APP_ROLE}: ревизия, чей откат оставляет право, объявляет откат "
        f"существующим и им не является; откат, унёсший чужое право, ломает то, что "
        f"работало до фазы — {rights}"
    )

    routines = _gap("routines", at_head, rolled)
    assert not routines, (
        f"(4) ФУНКЦИИ И ТРИГГЕРЫ: откат фазы до {BEFORE_PHASE} разошёлся с составом фазы — "
        f"{routines}"
    )

    capabilities = _gap("capabilities", at_head, rolled)
    assert not capabilities, (
        f"(5) ВЫДАННЫЕ ПРАВА контура (данные app.role_capability): откат, снявший схему и "
        f"оставивший capability, оставляет контур в состоянии, которого не было никогда — "
        f"{capabilities}"
    )

    if upgrade_failure is not None:
        raise AssertionError(
            f"повторный upgrade head после отката до {BEFORE_PHASE} упал, и база сессии осталась "
            f"на {schema_revision(migrated_db)}: {upgrade_failure}"
        ) from upgrade_failure
    assert schema_revision(migrated_db) == schema_head()
    assert restored is not None
    drifted = [kind for kind in KINDS if restored[kind] != at_head[kind]]
    assert not drifted, (
        f"повторный upgrade не вернул показания head по родам {drifted}: "
        + "; ".join(
            f"{kind}: пропало {sorted(at_head[kind] - restored[kind])}, "
            f"появилось {sorted(restored[kind] - at_head[kind])}"
            for kind in drifted
        )
    )


@pytest.mark.slow
@pytest.mark.db
def test_the_phase_downgrade_upgrade_roundtrip_returns_the_fingerprint(migrated_db: str) -> None:
    """Круг ``downgrade 0040 → upgrade head`` возвращает схему побайтово.

    Прибор — ``_fingerprint`` и ``_plpgsql_functions`` из ``test_migrations.py``
    через их общий помощник ``_rollback_states``, ИМПОРТОМ. Копия прибора
    разошлась бы с оригиналом в тот день, когда отпечаток начнёт учитывать
    шестой род объектов, и круг стал бы зелёным на неполной сверке.

    Эталон ``0040`` строится заново в ОТДЕЛЬНОЙ базе (довод — в докстроке
    помощника). Поэтому узел утверждает две разные вещи: откат дал ровно
    ``0040``, а не «то, что мы про ``0040`` думаем»; повторный ``upgrade``
    вернул ровно ``head``.
    """
    at_head, rolled_back, restored, reference = _rollback_states(migrated_db, BEFORE_PHASE)

    assert schema_revision(migrated_db) == schema_head()
    assert at_head != reference, (
        f"отпечаток head равен эталону {BEFORE_PHASE}: фаза не видна прибору, и круг "
        "сравнивал бы одинаковое"
    )
    assert rolled_back == reference, f"downgrade до {BEFORE_PHASE} оставил схему не в его состоянии"
    assert restored == at_head, "повторный upgrade head не вернул отпечаток head побайтово"


def test_the_rollback_boundary_names_every_revision_after_0040() -> None:
    """Ревизии после ``0040`` — ровно :data:`PHASE_REVISIONS`, в том же порядке.

    Узел быстрый и без базы: читает каталог ревизий. Он стоит здесь затем,
    чтобы новая ревизия краснила БЫСТРУЮ полосу в тот же день, а не ждала
    прогона медленного узла отката.
    """
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_path()))
    script = ScriptDirectory.from_config(cfg)
    chain = tuple(
        reversed([revision.revision for revision in script.iterate_revisions("head", BEFORE_PHASE)])
    )
    unknown = [revision for revision in chain if revision not in PHASE_REVISIONS]
    missing = [revision for revision in PHASE_REVISIONS if revision not in chain]
    assert chain == PHASE_REVISIONS, (
        f"после {BEFORE_PHASE} стоят ревизии {list(chain)}, а прибор отката фазы знает "
        f"{list(PHASE_REVISIONS)}. Неизвестные прибору: {unknown}; известные, но пропавшие: "
        f"{missing}. Ревизия фазы 11 входит в PHASE_REVISIONS осознанно, вместе со своими "
        "объектами в PHASE_OBJECTS. Если это ревизия следующей фазы, граница фазы 11 больше "
        "не совпадает с head, и узел отката должен её назвать"
    )


# ---------------------------------------------------------------------------
# Задача 2: раздел `docs/RUNBOOK.md` «Обновление версии и откат», привязанный узлами
# ---------------------------------------------------------------------------

#: Заголовок раздела литералом. Переименование раздела красит узел (а).
UPGRADE_SECTION: Final = "## Обновление версии и откат"

#: Что теряется вместе с разделом — для сообщения общего помощника.
UPGRADE_SECTION_LOST: Final = "процедура обновления версии и отката выпала из документа"

#: Прибор, который раздел обязан назвать. Путь считается от СВОЕГО файла, а не
#: пишется вторым литералом: переезд модуля обязан покрасить узел (в), а не
#: оставить раздел ссылаться на файл, которого нет.
ROLLBACK_INSTRUMENT: Final = Path(__file__).resolve().relative_to(BACKEND_ROOT).as_posix()


def test_the_runbook_has_the_upgrade_and_rollback_section() -> None:
    """(а) Раздел процедуры существует по заголовку, ровно один, и он не пуст."""
    assert _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST).strip(), (
        f"раздел «{UPGRADE_SECTION[3:]}» пуст"
    )


def test_the_runbook_upgrade_section_names_the_boundary_the_instrument_rolls_back_to() -> None:
    """(б) Пример отката в разделе — та же граница, которую проверяет узел задачи 1.

    Цель отката в процедуре — параметр («ревизия до выпуска»). Пример обязан
    назвать ровно :data:`BEFORE_PHASE`, полным идентификатором: процедура,
    чей пример расходится с проверенным откатом, описывает непроверенный.
    """
    assert BEFORE_PHASE in _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST), (
        f"раздел не называет границу {BEFORE_PHASE}, до которой прибор откатывает фазу: "
        "пример процедуры разошёлся с проверенным откатом"
    )


def test_the_runbook_upgrade_section_names_the_instrument_module() -> None:
    """(в) Раздел называет модуль-прибор путём, по которому его запускают."""
    assert ROLLBACK_INSTRUMENT in _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST), (
        f"раздел не называет прибор {ROLLBACK_INSTRUMENT}: процедура отката есть, а чем она "
        "проверена — нет, и следующий читатель поверит ей на слово"
    )


#: Ревизия ключа сравнения идентичностей и команда, восстанавливающая ключи после её отката.
KEY_REVISION: Final = "0046_identity_match_key"
KEY_RECOMPUTE_COMMAND: Final = "tenant.set_layer"


def test_the_runbook_upgrade_section_names_the_key_recompute_after_0046() -> None:
    """(г) ``D-12-19``: раздел называет повтор ``tenant.set_layer`` после подъёма через ``0046``.

    Откат ``0046`` снимает ключи, посчитанные реализацией контура, подъём засевает их
    значением; восстановление — повтор команды с прежней конфигурацией НОВЫМ ключом
    идемпотентности (команда пересчитывает всегда — узел E6
    ``test_identity_canonicalize.py``). Процедура, которая этот шаг не называет, оставляет
    канонизирующий контур на точных ключах молча.
    """
    section = _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST)
    for needed in (KEY_REVISION, KEY_RECOMPUTE_COMMAND, "НОВЫМ ключом идемпотентности"):
        assert needed in section, (
            f"раздел не называет «{needed}»: после подъёма через {KEY_REVISION} ключи "
            f"канонизирующего контура точные, и восстановить их можно только повтором "
            f"{KEY_RECOMPUTE_COMMAND} новым ключом"
        )


#: Ревизия ключа отправителя реплики (критерий 20 § Phase 12.1, ``D-12-21``). Её откат и
#: повторный подъём засевают ключ реплики отправителем «как пришёл» — ключи идентичностей при
#: этом целы, и шаг, срабатывающий только на ``0046``, оставил бы карточку канонизирующего
#: контура без строк каналов мессенджера молча.
SENDER_KEY_REVISION: Final = "0051_messenger_sender_match_key"

#: Как шаг называет предмет пересчёта сверх ключей идентичностей.
SENDER_KEYS_NAMED: Final = "ключи отправителя"


def test_the_runbook_upgrade_step_6_also_recomputes_the_sender_keys_after_0051() -> None:
    """(г2) Шаг 6 процедуры обновления срабатывает и на ``0051``, и повтор файла слоя называет
    ключи отправителя реплик.

    Проход ``tenant configure`` узнаёт устаревшие ключи реплик тем же расчётом, что пишет
    команда (узел ``test_tenant_configure.py::test_a_rerun_after_a_0051_rollback_and_upgrade_
    recomputes_the_sender_keys``), — но оператор дойдёт до повтора, только если условие шага
    называет ревизию, чей откат ключи сбросил.
    """
    section = _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST)
    procedure = section.split("### Процедура обновления", maxsplit=1)[1].split("\n### ")[0]
    step = procedure.split("**6. ", maxsplit=1)[1].split("**7. ", maxsplit=1)[0]
    condition = step.split("\n", maxsplit=1)[0]
    for needed in (KEY_REVISION, SENDER_KEY_REVISION):
        assert needed in condition, f"условие шага 6 не называет {needed}: {condition!r}"
    for needed in (SENDER_KEYS_NAMED, KEY_RECOMPUTE_VERB):
        assert needed in step, f"шаг 6 не называет «{needed}»"


#: Исполнимая форма повтора ``tenant.set_layer``: тот же файл слоя через обёртку — одноразовый
#: ``api``, без потребителей; ключ части — от поколения в журнале, то есть новый.
KEY_RECOMPUTE_VERB: Final = "bin/corecrm tenant configure --slug"

#: Подъём контура, который запускает потребителей каналов (и с ними — поиск по ключам).
CONTOUR_UP: Final = "bin/corecrm up"

#: Миграция образом нового выпуска без подъёма потребителей.
MIGRATE_ONLY: Final = "docker compose run --rm migrate corecrm migrate"


def _sh_blocks(text: str) -> list[tuple[int, str]]:
    """Блоки ``sh`` процедуры с позицией начала: команды, а не проза вокруг них."""
    return [
        (match.start(), match.group(1)) for match in re.finditer(r"```sh\n(.*?)```", text, re.S)
    ]


def test_the_runbook_recomputes_the_keys_with_a_runnable_command_before_the_consumers_start() -> (
    None
):
    """(д) WR-D07 ревью фазы 12: повтор ключей — командой, которую можно исполнить как написано,
    и ДО подъёма потребителей.

    Прежний шаг 7 говорил «повторить команду ``tenant.set_layer`` … НОВЫМ ключом» без команды:
    у ``tenant.set_layer`` одна поверхность — ``POST /api/commands/…`` с сессией и ключом, и
    процедура не давала ни того, ни другого. И стоял он после ``bin/corecrm up``, который уже
    поднял ``ingest``, ``tgingest``, ``ari``…: между подъёмом и пересчётом известные клиенты
    уходили в разбор, а второе написание значения падало на уникальности.
    """
    section = _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST)
    procedure = section.split("### Процедура обновления", maxsplit=1)[1].split("\n### ")[0]
    blocks = _sh_blocks(procedure)
    recompute = [at for at, body in blocks if KEY_RECOMPUTE_VERB in body]
    migrate = [at for at, body in blocks if MIGRATE_ONLY in body]
    up = [at for at, body in blocks if CONTOUR_UP in body]
    assert recompute, (
        f"процедура обновления не даёт исполнимой команды повтора ключей ({KEY_RECOMPUTE_VERB})"
    )
    assert up, f"процедура обновления не поднимает контур ({CONTOUR_UP})"
    assert migrate and migrate[0] < recompute[0], (
        f"миграция образом выпуска ({MIGRATE_ONLY}) не стоит до повтора ключей: повтор шёл бы "
        "по схеме без колонки ключа"
    )
    assert recompute[0] < up[0], (
        "повтор ключей стоит после подъёма контура: потребители каналов уже сравнивают ключ "
        "реализации с точным ключом и шлют известных клиентов в разбор"
    )
    assert "docker exec corecrm-db-1" not in procedure, (
        "запрос контуров зовёт контейнер по имени проекта по умолчанию — `docker compose exec db`"
    )


# ---------------------------------------------------------------------------
# Перенос раскладки тома байтов — шаг обновления и шаг отката (критерий 6, план 12.1-08)
# ---------------------------------------------------------------------------

#: Шаг обновления: лежащие файлы — под каталог тенанта. Шаг отката — обратно, НОВЫМ образом.
RELAYOUT_FORWARD: Final = "bin/corecrm storage relayout"
RELAYOUT_BACK: Final = "bin/corecrm storage relayout --to hash"

#: Снятие ревизий выпуска в процедуре отката.
DOWNGRADE: Final = "alembic downgrade"


def _commands(procedure: str) -> str:
    """Блоки ``sh`` процедуры одной строкой по порядку: позиции команд, а не прозы."""
    return "\n".join(body for _at, body in _sh_blocks(procedure))


def _part(section: str, heading: str) -> str:
    return section.split(heading, maxsplit=1)[1].split("\n### ")[0]


#: Перенос раскладки при обновлении делает сам ``bin/corecrm up`` (``D-12.1-17``, решение
#: владельца 2026-11-28 «переносить сам»): процедура обязана это сказать и назвать узел, который
#: держит порядок вызовов обёртки на поддельном ``docker``.
UP_RELAYOUTS_ITSELF: Final = "`bin/corecrm up` переносит раскладку сам"
UP_ORDER_NODE: Final = "backend/tests/boundary/test_backend_image.py"


def test_the_runbook_relayouts_the_volume_after_the_migration_and_before_the_contour_starts() -> (
    None
):
    """(е) Перенос раскладки — между миграцией образом выпуска и подъёмом контура.

    До переноса читатели байтов отвечают «байт нет» (``D-12.1-14``): поднять контур раньше —
    карточки без кнопок и разбор в 404. С ``D-12.1-17`` шаг не держится на операторе: его делает
    ``bin/corecrm up`` после ``migrate`` и до подъёма сервисов, одноразовым ``migrate`` с
    проектным томом, то есть образом нового выпуска. Раздел обязан это сказать и назвать узел
    порядка; ручная команда, если раздел её называет, стоит между миграцией и подъёмом.
    """
    procedure = _part(
        _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST), "### Процедура обновления"
    )
    assert UP_RELAYOUTS_ITSELF in procedure, (
        f"процедура обновления не говорит «{UP_RELAYOUTS_ITSELF}» — оператор, пропустивший "
        "ручной перенос, не узнает, что его делает подъём (D-12.1-17)"
    )
    assert UP_ORDER_NODE in procedure, f"процедура не называет узел порядка {UP_ORDER_NODE}"
    commands = _commands(procedure)
    forward = [line for line in commands.splitlines() if line.strip() == RELAYOUT_FORWARD]
    if forward:
        at = commands.index(forward[0])
        assert commands.index(MIGRATE_ONLY) < at < commands.index(CONTOUR_UP), (
            "ручной перенос раскладки стоит не между миграцией и подъёмом контура"
        )


# ---------------------------------------------------------------------------
# АТС из окружения — в файл контура (D-12.1-25, поправка координатора в 12.1-16)
# ---------------------------------------------------------------------------

#: Прежний вход АТС (выпуск до ``0048_telephony_pbx``): переменная окружения ``ari`` → ключ
#: раздела ``[telephony]`` файла контура. Контур назывался ``CORECRM_ARI_TENANT_ID``.
PBX_FROM_ENVIRONMENT: Final = {
    "CORECRM_ARI_HOST": "pbx_host",
    "CORECRM_ARI_PORT": "pbx_port",
    "CORECRM_ARI_APP": "pbx_app",
    "CORECRM_ARI_USERNAME": "pbx_username",
}
PBX_TENANT_FROM_ENVIRONMENT: Final = "CORECRM_ARI_TENANT_ID"

#: Прежний файл пароля АТС и новый — по машинному имени контура (план ``12.1-12``).
PBX_OLD_PASSWORD: Final = ".secrets/ari_password"
PBX_NEW_PASSWORD: Final = ".secrets/ari/"

#: Команда шага: есть ли у установки АТС в окружении.
PBX_ENVIRONMENT_CHECK: Final = "grep '^CORECRM_ARI_' .env"

#: Команда, которой АТС ложится в контур, — часть «Телефония» файла контура.
CONFIGURE_VERB: Final = "bin/corecrm tenant configure"


def test_the_upgrade_moves_the_pbx_from_the_environment_into_the_contour_file_before_up() -> None:
    """``D-12.1-25``: обновление установки, у которой АТС приезжала окружением, переносит её в
    раздел ``[telephony]`` файла контура и пароль — в ``.secrets/ari/<машинное имя>`` ДО подъёма.

    С ``0048_telephony_pbx`` процесс ``ari`` переменных ``CORECRM_ARI_*`` не читает вовсе, а
    ревизия строк АТС не заводит. Без шага контур поднимается с живым ``ari`` и ни одной АТС —
    входящие звонки в историю не попадают, а прежние переменные остаются мусором, похожим на
    настройку. Шаг стоит после миграции (часть «Телефония» пишет колонки ``0048``) и до
    ``bin/corecrm up`` (на подъёме ``ari`` берёт перечень АТС).
    """
    procedure = _part(
        _runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST), "### Процедура обновления"
    )
    lines = procedure.splitlines()
    for old, key in PBX_FROM_ENVIRONMENT.items():
        assert any(old in line and f"`{key}`" in line for line in lines), (
            f"процедура обновления не переводит {old} в ключ {key} раздела [telephony] (D-12.1-25)"
        )
    for name in (PBX_TENANT_FROM_ENVIRONMENT, PBX_OLD_PASSWORD, PBX_NEW_PASSWORD, "[telephony]"):
        assert name in procedure, f"процедура обновления не называет {name} (D-12.1-25)"
    commands = _commands(procedure)
    assert PBX_ENVIRONMENT_CHECK in commands, (
        f"шаг перехода АТС без проверки окружения «{PBX_ENVIRONMENT_CHECK}» (D-12.1-25)"
    )
    check = commands.index(PBX_ENVIRONMENT_CHECK)
    up = commands.index(CONTOUR_UP)
    assert commands.index(MIGRATE_ONLY) < check < up, (
        "переход АТС из окружения стоит не между миграцией и подъёмом контура"
    )
    configure = commands.find(CONFIGURE_VERB, check)
    assert check < configure < up, (
        "после проверки окружения процедура не кладёт АТС в контур командой "
        f"«{CONFIGURE_VERB}» до подъёма"
    )


def test_the_runbook_rollback_relayouts_back_with_this_release_before_the_downgrade() -> None:
    """(ж) Откат: обратный перенос — ДО ``downgrade``, образом откатываемого выпуска.

    Прежний образ ищет ``ab/cd/<хэш>`` и обратного переноса не знает; ссылки читаются по
    схеме ЭТОГО выпуска, которую снимет ``downgrade``.
    """
    commands = _commands(
        _part(_runbook_section(UPGRADE_SECTION, UPGRADE_SECTION_LOST), "### Процедура отката")
    )
    assert RELAYOUT_BACK in commands, f"процедура отката не называет «{RELAYOUT_BACK}»"
    assert commands.index(RELAYOUT_BACK) < commands.index(DOWNGRADE), (
        "обратный перенос стоит после downgrade: снимать ревизии нужно, когда байты уже там,"
        " где их ищет прежний образ"
    )


def test_the_runbook_restore_says_that_it_relayouts_the_volume_itself() -> None:
    """(з) Восстановление переносит раскладку само; снимок старой раскладки — прежним образом."""
    section = _runbook_section("## Снятие бэкапа и восстановление", "раздел бэкапа выпал")
    assert "restore: перенос раскладки" in section and "storage relayout" in section, (
        "раздел восстановления не говорит, что restore переносит раскладку сам"
    )


def _lay_two_tenants_of_one_document(conn: psycopg.Connection[TupleRow]) -> None:
    """Документ одного содержимого у A и у B, второй документ у B — владельцем, без ключей."""
    with conn.transaction():
        conn.execute("set local session_replication_role = replica")
        for tenant in (LAYOUT_A, LAYOUT_B):
            conn.execute(
                "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
                (tenant, f"layout-{tenant.hex[:8]}", "Круг раскладки"),
            )
        for tenant, digest, data in (
            (LAYOUT_A, LAYOUT_SHARED[1], LAYOUT_SHARED[0]),
            (LAYOUT_B, LAYOUT_SHARED[1], LAYOUT_SHARED[0]),
            (LAYOUT_B, LAYOUT_OWN[1], LAYOUT_OWN[0]),
        ):
            conn.execute(
                "insert into app.document (id, tenant_id, client_id, interaction_id,"
                " content_hash, filename, mime, size_bytes)"
                " values (%s, %s, %s, %s, %s, 'a.txt', 'text/plain', %s)",
                (uuid.uuid4(), tenant, uuid.uuid4(), uuid.uuid4(), digest, len(data)),
            )
        # Звонок ДВУХ дорожек у A (план 12.1-13, D-12.1-16): адрес звонка — первое плечо,
        # второе адресуемо только строкой app.call_track.
        call_uuid = uuid.uuid4()
        conn.execute(
            "insert into app.call (id, tenant_id, call_id, direction, counterpart, started_at,"
            " transcript_state, recording_path, recording_sha256)"
            " values (%s, %s, 'layout-call', 'in', '+70000000000', now(), 'queued', 'r.wav16', %s)",
            (call_uuid, LAYOUT_A, LAYOUT_LEGS[0][1]),
        )
        for side, (_data, digest) in zip(("client", "internal"), LAYOUT_LEGS, strict=True):
            conn.execute(
                "insert into app.call_track (id, tenant_id, call_uuid, side, content_hash,"
                " recording_format, filename) values (%s, %s, %s, %s, %s, 'wav16', %s)",
                (uuid.uuid4(), LAYOUT_A, call_uuid, side, digest, f"{side}.wav16"),
            )


def _bytes_of(name: str) -> tuple[bytes, str]:
    data = f"круг раскладки: {name}\n".encode()
    return data, hashlib.sha256(data).hexdigest()


LAYOUT_A: Final = uuid.UUID("2a2a2a2a-0000-4000-8000-0000000000a2")
LAYOUT_B: Final = uuid.UUID("2b2b2b2b-0000-4000-8000-0000000000b2")
LAYOUT_SHARED: Final = _bytes_of("общий документ A и B")
LAYOUT_OWN: Final = _bytes_of("документ только B")
#: Два плеча одной записи звонка A (план ``12.1-13``).
LAYOUT_LEGS: Final = (_bytes_of("плечо клиента A"), _bytes_of("плечо оператора A"))


@pytest.mark.slow
@pytest.mark.db
def test_the_layout_goes_forward_with_the_upgrade_and_back_with_the_rollback(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Круг «вперёд — назад» тома: шаг 5 обновления и шаг 2 отката, глаголом с базой.

    Том старой раскладки (четыре файла: общий документ A и B, свой документ B, два плеча
    записи звонка A) → ``storage relayout`` → пять файлов под каталогами тенантов (у A и B —
    свой файл одного содержимого) → ``storage relayout --to hash`` → те же четыре пути и те же
    байты, в каталогах тенантов ни одного файла. База — своя одноразовая в кластере сессии.

    **Второе плечо адресуемо только строкой ``app.call_track``** (план ``12.1-13``, поправка
    координатора ``D-12.1-16``): ссылки переноса, не знающие дорожек, оставили бы его сиротой
    в старой раскладке по пути вперёд — или в каталоге тенанта по пути назад, где его не видят
    ни прежний образ, ни его сметание.
    """
    from corecrm.app.documents.layout import legacy_path
    from corecrm.app.documents.storage import path_for
    from corecrm.settings import get_settings
    from tests.integration.test_backup_restore import _run_cli
    from tests.integration.test_storage_relayout import _throwaway

    volume = tmp_path / "documents"
    for data, digest in (LAYOUT_SHARED, LAYOUT_OWN, *LAYOUT_LEGS):
        target = volume / legacy_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def files() -> dict[str, bytes]:
        return {
            path.relative_to(volume).as_posix(): path.read_bytes()
            for path in volume.rglob("*")
            if path.is_file() and path.relative_to(volume).parts[0] != "_staging"
        }

    original = files()
    monkeypatch.setenv("CORECRM_DOCUMENT_STORE_ROOT", str(volume))
    get_settings.cache_clear()
    try:
        with _throwaway(database_url, _lay_two_tenants_of_one_document) as owner_url:
            code, forward_out = _run_cli(["--database-url", owner_url, "storage", "relayout"])
            assert code == 0, forward_out
            forward = files()
            code, back_out = _run_cli(
                ["--database-url", owner_url, "storage", "relayout", "--to", "hash"]
            )
            assert code == 0, back_out
    finally:
        get_settings.cache_clear()
    print(forward_out, back_out, sep="\n")

    assert forward == {
        path_for(LAYOUT_A, LAYOUT_SHARED[1]).as_posix(): LAYOUT_SHARED[0],
        path_for(LAYOUT_B, LAYOUT_SHARED[1]).as_posix(): LAYOUT_SHARED[0],
        path_for(LAYOUT_B, LAYOUT_OWN[1]).as_posix(): LAYOUT_OWN[0],
        path_for(LAYOUT_A, LAYOUT_LEGS[0][1]).as_posix(): LAYOUT_LEGS[0][0],
        path_for(LAYOUT_A, LAYOUT_LEGS[1][1]).as_posix(): LAYOUT_LEGS[1][0],
    }, sorted(forward)
    left_in_tenants = sorted(
        path for path in files() if path.split("/", 1)[0] in {str(LAYOUT_A), str(LAYOUT_B)}
    )
    assert not left_in_tenants, (
        f"после отката в каталогах тенантов осталось файлов {len(left_in_tenants)}: "
        f"{left_in_tenants} — прежний образ их не видит, его сметание тоже"
    )
    assert files() == original, sorted(set(files()) ^ set(original))
    assert len(files()) == len(original) == 4
    assert not any((volume / str(tenant)).exists() for tenant in (LAYOUT_A, LAYOUT_B))


# ---------------------------------------------------------------------------
# Задача 3: версия схемы видна в ТРЁХ домах — закрытый список под переписью
# ---------------------------------------------------------------------------
#
# Четвёртый дом значил бы четвёртую правду об одном факте. Расходиться правды
# начали бы в тот день, когда одну из них закешировали бы.

#: Корень репозитория: перепись идёт по продуктовому дереву, а не по тестам.
REPO_ROOT: Final = BACKEND_ROOT.parent

#: Где живёт продуктовый Python. Тесты, миграции и ``.venv`` в перепись не входят:
#: миграции ревизию ПИШУТ, а не показывают.
PRODUCT_PYTHON: Final[tuple[Path, ...]] = (
    BACKEND_ROOT / "src" / "corecrm",
    REPO_ROOT / "worker" / "src",
)

#: Скрипты поставки. Шелл, читающий ``alembic_version`` сам, — тоже место.
DELIVERY_SCRIPTS: Final[tuple[Path, ...]] = (REPO_ROOT / "bin", REPO_ROOT / "deploy")


@dataclass(frozen=True)
class Home:
    """Дом версии схемы: вопрос, на который он отвечает, и места в коде."""

    question: str
    places: tuple[str, ...]
    why: str


#: Три дома — по одному на вопрос (``api/system.py:3-6``). Мест в коде четыре.
#:
#: Четвёртое место нашла перепись, а не намерение. Это ``corecrm version``
#: (``cli._cmd_version``, план ``01-01``) — команда образа по умолчанию
#: (``deploy/Dockerfile.backend``: ``CMD ["corecrm", "version"]``: «без явной
#: команды контейнер печатает свою идентичность и выходит»). Докстрока OPS-04
#: её не называет (``D-11-19``). Вопрос у неё тот же, что у баннера старта, —
#: «что подняли», только про контейнер без роли. Поля те же, что в
#: ``startup.banner``: версия приложения, ревизия базы, профиль сборки. Поэтому
#: это второе место дома «баннер», а не четвёртый дом. Читает она ревизию тем
#: же читателем, что ``migrate --check``, и в момент вызова; кеша, который
#: развёл бы её с остальными, у неё нет.
SCHEMA_VERSION_HOMES: Final[dict[str, Home]] = {
    "banner": Home(
        question="что подняли",
        places=("corecrm.api.app:lifespan", "corecrm.cli:_cmd_version"),
        why=(
            "строка startup.banner в логе api: ревизия, на которой процесс поднялся. Это первое, "
            "что читает администратор после bin/corecrm up, и единственный дом, переживающий "
            "сам процесс: строка остаётся в логе. Второе место того же дома — corecrm version, "
            "идентичность контейнера, поднятого без роли (CMD образа по умолчанию)"
        ),
    ),
    "answer": Home(
        question="что отвечает прямо сейчас",
        places=("corecrm.api.system:system_version",),
        why=(
            "поле schema_version ответа GET /api/system/version: ревизия, которую видит "
            "работающий процесс в момент запроса. Экран «Система» печатает именно его, "
            "своего чтения у экрана нет"
        ),
    ),
    "migrate": Home(
        question="надо ли мигрировать",
        places=("corecrm.cli:_cmd_migrate",),
        why=(
            "код возврата corecrm migrate --check (0 — база на голове образа, 1 — нет) и "
            "строки лога обоих режимов команды. Единственный дом, отвечающий КОДОМ: на нём "
            "стоит точка решения процедуры обновления (RUNBOOK.md)"
        ),
    ),
}

#: Читатели ревизии базы — НЕ дома: они достают ревизию и никому её не печатают.
#: Два, потому что у процессов два способа ходить в базу; третьего не нужно.
SCHEMA_VERSION_READERS: Final[dict[str, str]] = {
    "corecrm.cli:schema_revision": (
        "синхронно через MigrationContext alembic — для процессов без пула (CLI, migrate)"
    ),
    "corecrm.adapters.db.pool:read_schema_version": (
        "асинхронно служебным пулом — для процесса api, который не держит alembic в горячем пути"
    ),
}

#: Места, читающие ревизию СНИМКА, а не контура (план ``11-19``) — НЕ дома. Ни одно
#: не отвечает на вопрос «на чём стоит контур»: снятие пишет в опись ревизию той же
#: транзакции ``REPEATABLE READ``, что и данные (её читатель вне транзакции дал бы
#: ревизию другого момента), а восстановление сверяет базу-приёмник с ревизией
#: снимка и при расхождении отказывает. Найдены переписью, а не вписаны заранее:
#: первый прогон назвал оба места «домом, заведённым молча».
SNAPSHOT_REVISION_PLACES: Final[dict[str, str]] = {
    "corecrm.cli:_snapshot_database": (
        "ревизия снимка для описи — SQL по alembic_version внутри транзакции снятия"
    ),
    "corecrm.cli:_cmd_restore": (
        "ревизия базы-приёмника: пустую размечает образом, чужую отвергает кодом 78"
    ),
}

#: Имена читателей: вызов любого из них — признак места.
_READER_NAMES: Final = frozenset(name.rpartition(":")[2] for name in SCHEMA_VERSION_READERS)

#: Признак чтения ревизии мимо читателей: SQL по таблице версий alembic.
_VERSION_SQL: Final = re.compile(r"\bversion_num\b|\balembic_version\b.*\bselect\b", re.I | re.S)

#: Признак того же в шелле поставки.
_VERSION_SHELL: Final = re.compile(r"\bversion_num\b|alembic\s+(current|history)\b")

#: Методы alembic, читающие ревизию базы.
_ALEMBIC_READS: Final = frozenset({"get_current_heads", "get_current_revision"})

#: Команды alembic, печатающие ревизию базы.
_ALEMBIC_PRINTS: Final = frozenset({"current", "history"})


def _module_name(path: Path) -> str:
    """Имя модуля по пути файла внутри одного из корней :data:`PRODUCT_PYTHON`."""
    for root in PRODUCT_PYTHON:
        if path.is_relative_to(root.parent):
            return ".".join(path.relative_to(root.parent).with_suffix("").parts)
    raise AssertionError(f"{path} вне продуктового дерева")


def _evidence(node: ast.AST) -> str | None:
    """Что в узле AST достаёт ревизию схемы; ``None`` — ничего."""
    if isinstance(node, ast.Call):
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name in _READER_NAMES:
            return f"вызов {name}()"
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "command"
            and func.attr in _ALEMBIC_PRINTS
        ):
            return f"alembic command.{func.attr}()"
    if isinstance(node, ast.Attribute) and node.attr in _ALEMBIC_READS:
        return f"alembic {node.attr}"
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _VERSION_SQL.search(node.value)
    ):
        return "SQL по alembic_version"
    return None


def _python_places(path: Path) -> dict[str, set[str]]:
    """Места одного модуля: ``модуль:функция`` → чем она достаёт ревизию."""
    module = _module_name(path)
    places: dict[str, set[str]] = {}

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                visit(child, (*scope, child.name))
                continue
            found = _evidence(child)
            if found is not None:
                places.setdefault(f"{module}:{'.'.join(scope) or '<module>'}", set()).add(found)
            visit(child, scope)

    visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)), ())
    return places


def _schema_version_places() -> dict[str, set[str]]:
    """Перепись: каждое место продуктового дерева, которое достаёт ревизию схемы.

    Признак выбран ЗАМЕРОМ трёх кандидатов (числа — в SUMMARY плана ``11-18``):
    упоминание ``alembic_version`` находит одно место из четырёх, вызов
    ``schema_revision`` — два (только CLI), литерал ``schema_version`` — пять
    модулей вперемешку с примером в докстроке ``logging.py``. Признак ниже —
    вызов любого из двух читателей, ЛИБО чтение ревизии мимо них (SQL по
    ``alembic_version``, ``MigrationContext``, ``command.current``). Второе
    условие делает перепись закрытой: место, достающее ревизию своим путём, не
    ускользнёт оттого, что не зовёт читателя.
    """
    places: dict[str, set[str]] = {}
    for root in PRODUCT_PYTHON:
        for path in sorted(root.rglob("*.py")):
            if ".venv" in path.parts:
                continue
            for place, found in _python_places(path).items():
                places.setdefault(place, set()).update(found)
    for root in DELIVERY_SCRIPTS:
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if _VERSION_SHELL.search(text):
                place = path.relative_to(REPO_ROOT).as_posix()
                places.setdefault(place, set()).add("шелл читает ревизию сам")
    return places


def test_the_schema_version_homes_are_exactly_the_closed_list() -> None:
    """Места, достающие ревизию схемы, — ровно места домов плюс два читателя.

    Красно в ОБЕ стороны и разными сообщениями. Место без записи — четвёртый
    дом, заведённый молча. Запись без места — дом, исчезнувший молча, и
    процедура обновления сверяла бы версию по месту, которого нет.
    """
    census = _schema_version_places()
    declared = (
        set(SCHEMA_VERSION_READERS)
        | set(SNAPSHOT_REVISION_PLACES)
        | {place for home in SCHEMA_VERSION_HOMES.values() for place in home.places}
    )
    unrecorded = {place: sorted(census[place]) for place in sorted(set(census) - declared)}
    assert not unrecorded, (
        f"место без записи — дом версии схемы, заведённый молча: {unrecorded}. Версия схемы "
        f"видна в трёх домах ({sorted(SCHEMA_VERSION_HOMES)}), и четвёртая правда об одном "
        "факте разойдётся с тремя в день, когда её закешируют"
    )
    homeless = sorted(declared - set(census))
    assert not homeless, (
        f"запись без места — дом исчез молча: {homeless}. Процедура обновления (RUNBOOK.md) "
        "сверяет версию по трём домам, и сверка по исчезнувшему дому ничего не сверяет"
    )


#: Признак поля версии схемы в ответе: имя ключа.
_VERSION_FIELD: Final = re.compile(r"schema|revision|alembic|migrat|(^|_)version$", re.I)

#: Признак вывода версии схемы во фронтенде: ключ ответа о версии.
_VERSION_KEY_TS: Final = re.compile(r"\bschema_version\b|\bschemaVersion\b")

#: Экран дома «ответ» — единственный файл фронтенда, печатающий ключ версии.
SYSTEM_SCREEN: Final = "features/system/SystemVersionScreen.tsx"

#: Вкладка «Здоровье» (`11-UI-SPEC § 0.1`): версии схемы она не печатает.
HEALTH_TAB: Final = "features/settings/health/"


def _property_names(schema: dict[str, object]) -> set[str]:
    """Все имена свойств JSON-схемы, включая вложенные модели из ``$defs``."""
    names: set[str] = set()
    stack: list[object] = [schema]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            properties = item.get("properties")
            if isinstance(properties, dict):
                names.update(str(key) for key in properties)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return names


def test_the_health_tab_is_not_one_of_the_schema_version_homes() -> None:
    """Фаза 11 четвёртого дома не заводит: вкладка «Здоровье» версии не печатает.

    Проверяется и по ИСХОДНИКУ, и по ОТВЕТУ. Поле, попавшее в ответ и не
    напечатанное экраном, — всё равно четвёртый дом: его напечатает следующий
    план. Ответ — модель ``ContourHealthView`` (её отдаёт ручка вкладки, план
    ``11-11``) и модель каждого маршрута ``/api/settings/health``, сколько их
    есть в приложении. Маршрут один (план ``11-11``), и модель проверяется
    независимо от него: поле, попавшее в модель раньше ручки, — тот же дом.

    Исходник — весь ``frontend/src``, а не только каталог вкладки. Каталога
    вкладки до ``11-12`` нет, и узел по пустому каталогу был бы зелёным ни о
    чём. Ключ версии обязан печатать ровно один файл — экран «Система».
    """
    frontend = REPO_ROOT / "frontend" / "src"
    printing = sorted(
        path.relative_to(frontend).as_posix()
        for path in frontend.rglob("*")
        if path.suffix in {".ts", ".tsx"}
        and not path.name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".d.ts"))
        and _VERSION_KEY_TS.search(path.read_text(encoding="utf-8"))
    )
    assert printing == [SYSTEM_SCREEN], (
        f"версию схемы печатают {printing}, а должен ровно экран «Система» ({SYSTEM_SCREEN}); "
        f"на вкладке {HEALTH_TAB} версии нет по § 0.1 контракта"
    )

    models: list[type[BaseModel]] = [ContourHealthView]
    # Обход РАЗВЁРНУТЫЙ: с FastAPI 0.141 подключённый роутер лежит в
    # `create_app().routes` обёрткой `_IncludedRouter`, и плоский обход не видел ни
    # одного маршрута `/api/…` — ручку вкладки он пропустил бы и после её
    # появления (замер плана `11-11`: плоский обход — 0 маршрутов, развёрнутый — 1).
    for route in _in_dispatch_order(create_app().routes):
        if isinstance(route, APIRoute) and route.path.startswith("/api/settings/health"):
            model = route.response_model
            if isinstance(model, type) and issubclass(model, BaseModel):
                models.append(model)
    assert len(models) > 1, (
        "обход маршрутов не нашёл ни одной ручки /api/settings/health: ответ вкладки "
        "проверялся бы только по модели, а не по тому, что отдаёт приложение"
    )
    versioned = {
        model.__name__: sorted(
            name
            for name in _property_names(model.model_json_schema())
            if _VERSION_FIELD.search(name)
        )
        for model in models
    }
    assert not any(versioned.values()), (
        f"ответ вкладки «Здоровье» несёт поле версии схемы: {versioned}. Версия видна в трёх "
        "домах, и четвёртый фаза 11 не заводит (§ 0.1 контракта)"
    )
