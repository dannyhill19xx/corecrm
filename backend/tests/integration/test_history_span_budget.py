"""Бюджет ``GET /api/clients/{id}/history?span=`` на контуре ``large``: медиана трёх ≤ 2,0 с.

**Критерий 26 § Phase 12.1, ``D-12-39``.** На ``demo`` профиля ``large`` ручка отвечала 13 с
(план ``12-20``: 13,12 / 13,12 / 13,46 с через ``web``; план ``12.1-22``: 13,06 / 12,75 / 12,60 с
медианами в процессе). Решение владельца (``12.1-CONTEXT.md``): чинить с объявленным бюджетом не
дольше 2 с на профиле ``large``, узел держит бюджет. Причина и лечение — в комментарии над
``history_feed._ITEM_SOURCE``; форму плана держит ``test_history_span_plan.py``.

**Два узла, а не один, и это довод, а не избыточность.** Этот узел меряет ВРЕМЯ на настоящем сиде
``large`` — на нём видна главная причина (построитель собирал всю ленту контура: проба — 13 с), но
не видны индексы ревизии ``0052``: сид не кладёт ни одной строки ``app.mail_message`` и всего 240
звонков. Снятый индекс связи здесь времени не меняет; его краснит узел формы плана на контуре в
9 000 записей. Каждый узел держит то, что на его контуре наблюдаемо.

**Контур — сид ТЕСТОВОЙ идентичности на testcontainers** (``TEST_MASTER_SEED``, сторож ``demo`` в
``tests/conftest.py``, уборка по выведенному идентификатору): сид ``large`` в базу разработки
запрещён — он снял бы ``demo`` (``D-11-49``). Модуль кладёт сид ОДИН раз. Замер исполнимости плана
``12.1-22`` (2026-11-30): сборка набора 4,6 с, загрузка 51,7 с, уборка 8,2 с, база 224 МБ, весь
модуль 73 с; запас фиксации в нижней точке 6,80 ГБ, свободная физическая 3 035 МБ.

**Меряется функция ручки** (:func:`history_window`) под РОЛЬЮ ПРИЛОЖЕНИЯ с теми же пятью GUC, что
ставит ``adapters/db/uow.py`` для администратора контура, — тот же путь, что у
``api/history.py``, без HTTP-обвязки: бюджет назван для запроса ленты, а не для сети.
"""

from __future__ import annotations

import statistics
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

import psycopg
import pytest
from psycopg import AsyncConnection

from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.queries.history_feed import DEFAULT_HALF_WINDOW, history_window
from corecrm.domain.ids import ClientId
from corecrm.seed import loader
from corecrm.seed.generator import build
from corecrm.seed.profiles import profile_named
from tests.integration import test_auth
from tests.seed_identity_support import TEST_MASTER_SEED, TEST_TENANT_ID, wipe_seed_tenant

app_role_url = test_auth.app_role_url

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Объявленный бюджет ручки (решение владельца, ``12.1-CONTEXT.md``). Не ослабляется: замер выше
#: бюджета — следующая итерация лечения, а не новое число здесь.
BUDGET_S: Final = 2.0

#: Прогонов на карточку; судит медиана — первый прогон холодный, и одиночный выброс не решает.
RUNS: Final = 3

#: Карточек — три с наибольшим числом писем: у них самая длинная лента контура.
CARDS: Final = 3

#: Те же пять ``set_config``, что ставит ``adapters/db/uow.py`` (``_SET_CONTEXT_SQL``).
_CONTEXT_SQL: Final = (
    "select set_config('app.tenant_id', %s, true),"
    "       set_config('app.actor_id', %s, true),"
    "       set_config('app.actor_kind', %s, true),"
    "       set_config('app.run_id', %s, true),"
    "       set_config('app.visibility_scope', %s, true)"
)

#: Цель окна на карточке — фрагмент письма из СЕРЕДИНЫ её ленты: окно открывается с обеими
#: половинами, как у ссылки на источник ответа ASK, а не у края ленты.
_TARGETS_SQL: Final = """
with letters as (
  select i.client_id, count(*) as letters
    from public.interaction i
   where i.tenant_id = %(tenant)s and i.channel = 'email'
   group by i.client_id
   order by letters desc, i.client_id
   limit %(cards)s
),
spans as (
  select l.client_id, s.id as span_id,
         row_number() over (partition by l.client_id
                            order by e.occurred_at, e.id, s.ord, s.id) as n,
         count(*) over (partition by l.client_id) as total
    from letters l
    join public.history_event e
      on e.tenant_id = %(tenant)s and e.client_id = l.client_id and e.source_kind = 'interaction'
    join public.interaction i
      on i.tenant_id = e.tenant_id and i.id = e.source_id and i.channel = 'email'
    join public.content_span s
      on s.tenant_id = e.tenant_id and s.source_kind = i.channel and s.source_id = e.source_id
)
select client_id, span_id from spans where n = total / 2 + 1 order by client_id
"""


@dataclass(frozen=True, slots=True)
class Large:
    """Контур профиля ``large``: администратор и цели окна на трёх карточках."""

    admin_id: uuid.UUID
    targets: tuple[tuple[uuid.UUID, uuid.UUID], ...]


@pytest.fixture(scope="module")
def large(migrated_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Large]:
    """Сид ``large`` тестовой идентичности — один раз на модуль, уборка по выведенному тенанту."""
    dataset = build(profile=profile_named("large"), master_seed=TEST_MASTER_SEED)
    assert dataset.tenant.id == TEST_TENANT_ID, "набор лёг бы не под тестовой идентичностью"
    loader.load(
        dataset,
        database_url=migrated_db,
        announce=lambda _line: None,
        store=FileDocumentStore(root=tmp_path_factory.mktemp("documents")),
    )
    try:
        with psycopg.connect(migrated_db, autocommit=True) as conn:
            # Статистика после массовой загрузки — то, что на установке сделал бы autovacuum;
            # без неё планировщик судил бы о 35 000 записях ленты по пустым таблицам.
            for table in (
                "public.client",
                "public.contact",
                "public.interaction",
                "public.history_event",
                "public.content_span",
                "app.action_log",
                "app.call",
                "app.document",
                "app.mail_message",
                "app.messenger_message",
                "audit.change_log",
            ):
                conn.execute(f"analyze {table}")
            admin = conn.execute(
                "select u.id from app.app_user u"
                "  join app.role r on r.tenant_id = u.tenant_id and r.id = u.role_id"
                " where u.tenant_id = %s and r.code = 'admin' and u.is_active"
                " order by u.created_at, u.id limit 1",
                (TEST_TENANT_ID,),
            ).fetchone()
            assert admin is not None, "у контура сида нет активного администратора"
            rows = conn.execute(_TARGETS_SQL, {"tenant": TEST_TENANT_ID, "cards": CARDS}).fetchall()
        assert len(rows) == CARDS, rows
        yield Large(
            admin_id=uuid.UUID(str(admin[0])),
            targets=tuple((uuid.UUID(str(row[0])), uuid.UUID(str(row[1]))) for row in rows),
        )
    finally:
        wipe_seed_tenant(migrated_db, TEST_TENANT_ID)


async def test_the_span_window_holds_the_budget_on_a_large_contour(
    large: Large, app_role_url: str
) -> None:
    """Медиана трёх ``history_window(…, span=…)`` на каждой из трёх карточек — не дольше 2,0 с.

    Окно обязано открыться ВОКРУГ цели (``span`` разрешился, позиция цели есть): промах отдаёт
    обычную первую страницу, и узел мерил бы другой запрос.
    """
    lines: list[str] = []
    medians: list[float] = []
    async with await AsyncConnection.connect(app_role_url) as conn:
        for client_id, span_id in large.targets:
            samples: list[float] = []
            for _ in range(RUNS):
                async with conn.transaction():
                    await conn.execute(
                        _CONTEXT_SQL,
                        (str(TEST_TENANT_ID), str(large.admin_id), "human", "", "user"),
                    )
                    started = time.perf_counter()
                    page = await history_window(
                        conn, ClientId(client_id), span_id=span_id, half_window=DEFAULT_HALF_WINDOW
                    )
                    samples.append(time.perf_counter() - started)
                assert page.span is not None and page.target_index is not None, (
                    f"окно карточки {client_id} не открылось вокруг фрагмента {span_id}"
                )
            median = statistics.median(samples)
            medians.append(median)
            lines.append(
                f"карточка {client_id}: {' / '.join(f'{s:.3f}' for s in samples)} с,"
                f" медиана {median:.3f} с, записей окна {len(page.items)}"
            )
    report = "\n".join(lines)
    print(report)
    assert all(median <= BUDGET_S for median in medians), (
        f"history?span= на контуре large дольше бюджета {BUDGET_S} с:\n{report}"
    )
