"""Изоляция двух контуров, предъявленная на СИДОВЫХ данных, а не на самодельных строках.

**Зачем ещё один модуль про изоляцию, когда их в фазе уже три.** Кросс-тенантная
граница охраняется давно: ``test_client_card.py`` строит второго актора руками,
``test_index_isolation.py`` берёт два ``uuid4``, ``test_db_guards.py`` кладёт вектор
кэша чужого тенанта. Все три зелены и на наборе, в котором второго тенанта нет
вовсе — потому что второй тенант в них создаёт сам тест. Человек в UAT смотрит не
на них: он смотрит на данные, которые загрузил ``bin/corecrm seed``, и вывод
«изоляция не проверяема на этом профиле» сделан именно про них. Тот же довод
дословно записан у ``test_history_feed.py``, который читает классы записи ИЗ
НАБОРА, а не из своих строк.

Поэтому здесь всё снимается с двух тенантов профиля ``isolation`` (план ``02-58``),
загруженных ПРОДУКТОВОЙ командой.

**Роль владельца используется ТОЛЬКО для контрольных чисел.** Каждое утверждение
об изоляции снимается под ролью ПРИЛОЖЕНИЯ: в тестовом кластере владелец —
суперпользователь, политик на нём нет, и та же проверка его соединением была бы
зелена при полностью снятой RLS (``T-02-60-05``).

**Контекст ставится транзакционно** (``set_config(..., true)``, то есть
``SET LOCAL``). Плейн ``SET`` живёт до конца соединения и утёк бы через пул в
следующий запрос — ровно тот дефект, против которого написан ``adapters/db/uow.py``.

**Продуктовый код этот модуль не правит ни строкой.** Если утверждение краснеет на
настоящем продукте — это находка для SUMMARY, а не повод править продукт внутри
плана, который заводит наблюдение за продуктом.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.adapters.db.uow import Database
from corecrm.adapters.file_store import FileDocumentStore
from corecrm.app.agent.explanation import ExplanationUnverifiable, marker_map, resolve_facts
from corecrm.app.ask import store as ask_store
from corecrm.app.chunking import ACTIVE_CHUNKER_VERSION
from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES
from corecrm.app.exports import stream_rows
from corecrm.app.imports.match import RowIdentities, match_rows
from corecrm.app.queries import clients as clients_query
from corecrm.app.queries import duplicates as duplicates_query
from corecrm.app.queries import history_search
from corecrm.app.queries.client_card import client_card
from corecrm.app.queries.deals import board
from corecrm.app.queries.health import ContourHealthView, contour_health
from corecrm.app.queries.reports import funnel, load
from corecrm.app.queries.search import search_clients
from corecrm.app.telephony.retention import erase_recording
from corecrm.cli import _cmd_seed_deals, _ingest_uow, main
from corecrm.domain.actor import Actor
from corecrm.domain.ids import ClientId, TenantId, UserId
from corecrm.domain.spans import span_id
from corecrm.seed import generator, loader
from corecrm.seed.profiles import (
    NEIGHBOUR_TENANT_SLUG,
    SEED_TENANT_SLUG,
    profile_named,
)
from corecrm.settings import get_settings

# Список поверхностей берётся у гейта ИМПОРТОМ. Скопированный список согласился
# бы сам с собой в день, когда в гейт добавят десятую поверхность, — и прогон
# остался бы девятиэлементным (план ``11-16``, задача 2).
from tests.boundary.test_isolation_surfaces import ISOLATION_SURFACES
from tests.conftest import APP_ROLE, set_role_password
from tests.integration.test_auth import with_credentials
from tests.integration.test_recording_retention import (
    CACHE_DIM,
    CACHE_MODEL_VERSION,
    REPO,
    text_digest,
)

# Уборка берётся у сидовых тестов ИМПОРТОМ, а не копией: список таблиц внутри неё
# приходит из продуктового `loader.WIPE_ORDER`, и вторая копия разошлась бы с
# первой молча — это уже случалось, разбор в докстроке самой функции.
from tests.seed.test_seed_cli import _wipe_seed_tenant
from tests.seed_identity_support import (
    TEST_MASTER_SEED,
    TEST_NEIGHBOUR_TENANT_ID,
    TEST_TENANT_ID,
    laid_tenant,
)

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Профиль с соседом. Имя, а не флаг: --profile берёт choices=sorted(PROFILES).
ISOLATION_PROFILE: Final = "isolation"

#: Текст спана класса ``derived``, вставляемого мимо писателя. Форма взята у
#: ``test_index_corpus.py``: вывод модели, написанный словами вопроса.
DERIVED_SPAN_TEXT: Final = (
    "Итог по клиенту: приёмка по договору подряда закрывается тридцатого апреля."
)

#: Порядковый номер спана-пробы. Заведомо больше любого, который выдаёт нарезка
#: одной записи, поэтому ключ ``span_id`` не может совпасть с ключом настоящего
#: фрагмента того же источника.
DERIVED_SPAN_ORD: Final = 900


@dataclass(frozen=True, slots=True)
class Tenants:
    """Два загруженных контура. ``a`` — демонстрационный, ``b`` — соседний."""

    a: uuid.UUID
    b: uuid.UUID


@dataclass(frozen=True, slots=True)
class Shape:
    """Контрольные числа одного контура: то, что человек видит на экранах."""

    clients: int
    contacts: int
    feed: int
    active_spans: int


def _count(conn: psycopg.Connection[TupleRow], sql: str, *params: object) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return int(row[0])


def _shape(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> Shape:
    """Числа контура под владельцем — это КОНТРОЛЬ, а не утверждение об изоляции."""
    return Shape(
        clients=_count(conn, "select count(*) from public.client where tenant_id = %s", tenant_id),
        contacts=_count(
            conn, "select count(*) from public.contact where tenant_id = %s", tenant_id
        ),
        feed=_count(
            conn,
            "select count(*) from public.history_event where tenant_id = %s",
            tenant_id,
        ),
        active_spans=_count(
            conn,
            "select count(*) from public.content_span"
            " where tenant_id = %s and chunker_version = %s",
            tenant_id,
            ACTIVE_CHUNKER_VERSION,
        ),
    )


def _emails(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> set[str]:
    rows = conn.execute(
        "select lower(email) from app.app_user where tenant_id = %s", (tenant_id,)
    ).fetchall()
    return {str(row[0]) for row in rows}


def _seed_command(database_url: str, manifest: Path, profile: str = ISOLATION_PROFILE) -> int:
    """Ровно та команда, которой контур поднимает администратор, — под ТЕСТОВЫМ мастер-сидом.

    Флаг ``--master-seed`` — критерий 17 (``D-11-49``): без него оба контура
    профиля легли бы под идентификаторами демо и его соседа. Команда общая для
    трёх модулей (этот, ``test_health_api``, ``test_backup_restore``), поэтому
    тестовая идентичность у них одна и та же.
    """
    return main(
        [
            "--database-url",
            database_url,
            "seed",
            "--profile",
            profile,
            "--master-seed",
            str(TEST_MASTER_SEED),
            "--out-manifest",
            str(manifest),
        ]
    )


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им тест СМОТРИТ контрольные числа, а не судит об изоляции."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def two_tenants(migrated_db: str, tmp_path: Path) -> Iterator[Tenants]:
    """Профиль с соседом, загруженный ПРОДУКТОВОЙ командой. Убирает оба контура за собой.

    Загрузка идёт через ``main([... "seed", "--profile", ...])``, а не двумя
    ``loader.load`` подряд, и это условие: предмет модуля — то, что делает
    ``bin/corecrm seed``, а второй путь загрузки в фикстуре означал бы, что
    проверяется не он.

    Уборка — импортированная ``_wipe_seed_tenant``, по одному вызову на контур:
    её список таблиц приходит из продуктового ``loader.WIPE_ORDER``. Контуры
    берутся по ВЫВЕДЕННЫМ идентификаторам тестовой идентичности, а не по слагу
    (``D-12-04``, узел C7 ``test_seed_identity.py``): слаг у тестового набора тот же,
    что у демо, и уборка по найденному слагом снимала бы демо, где он лежит.
    """
    assert _seed_command(migrated_db, tmp_path / "anchors.isolation.json") == 0
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        tenants = Tenants(
            a=laid_tenant(conn, TEST_TENANT_ID),
            b=laid_tenant(conn, TEST_NEIGHBOUR_TENANT_ID),
        )
    try:
        yield tenants
    finally:
        _wipe_seed_tenant(migrated_db, tenants.b)
        _wipe_seed_tenant(migrated_db, tenants.a)


def test_the_isolation_profile_loads_two_tenants(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow]
) -> None:
    """Оба ОБЪЯВЛЕННЫХ слуга есть в ``app.tenant``, и это два разных контура.

    **Выборка сужена до двух слугов ПОД ПРОВЕРКОЙ, и это не ослабление.**
    ``database_url`` сессионный и разделяется с каждым другим ``db``-модулем
    прогона, а рецепт полосы эвала (``tests/eval/README.md`` § «Как запустить»)
    прямо рекомендует прогон против живой БД контура, где тенант ``demo`` может
    уже существовать. Поэтому остаток от ЧУЖОГО модуля краснил бы ЭТОТ узел
    сообщением, винящим уборку сида изоляции, — то есть отправлял бы читателя не
    в тот файл (``IN-03``). Прежняя редакция читала ``app.tenant`` целиком, и
    ДВУМЯ глобальными запросами: адрес —
    ``git show 492c51d:backend/tests/integration/test_tenant_isolation_seed.py``.

    Зубов равенству множеств сужение не стоит: объявленный тенант, которого в
    базе нет, по-прежнему роняет узел и называет, КАКОГО не хватает.

    **Прежнего утверждения «строк ровно две» здесь больше нет, и это следствие
    сужения, а не потеря.** ``app.tenant.slug`` объявлен ``unique`` (ревизия
    ``0001``), поэтому на выборке ПО ДВУМ СЛУГАМ ``count(*) == 2`` следует из
    равенства множеств — то есть стало бы утверждением, которое не может оказаться
    ложным отдельно от соседнего (класс находки ``IN-02``). «Третий тенант в
    базе», ради которого счёт стоял числом, — ровно та связь со всей сессией,
    которую ``IN-03`` и снимает.
    """
    slugs = {
        str(row[0])
        for row in owner.execute(
            "select slug from app.tenant where slug in (%s, %s) order by slug",
            (SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG),
        ).fetchall()
    }

    assert slugs == {SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG}, (
        f"из объявленных слугов в базе {sorted(slugs)}, ожидались"
        f" {sorted({SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG})}: профиль"
        f" {ISOLATION_PROFILE} обязан поднять ОБА контура, и отсутствующий означает"
        " несработавший проход загрузки — а не постороннюю строку чужого модуля,"
        " которую эта выборка не видит по построению"
    )
    assert two_tenants.a != two_tenants.b


def test_neither_tenant_is_empty(two_tenants: Tenants, owner: psycopg.Connection[TupleRow]) -> None:
    """У КАЖДОГО контура есть клиенты, лица, лента и спаны активной версии.

    Сообщение отказа называет ОБА набора чисел, а не только провалившийся:
    «пусто у соседа» и «пусто у обоих» — разные дефекты, и первый читатель идёт
    во второй проход загрузки, а второй — в саму загрузку.
    """
    first, second = _shape(owner, two_tenants.a), _shape(owner, two_tenants.b)
    empty = [
        name
        for name, shape in ((SEED_TENANT_SLUG, first), (NEIGHBOUR_TENANT_SLUG, second))
        for field in (shape.clients, shape.contacts, shape.feed, shape.active_spans)
        if field == 0
    ]

    assert not empty, (
        f"пусто у контуров {sorted(set(empty))}; demo={first}, neighbour={second}."
        " Наблюдать изоляцию на пустом контуре нечем: утверждения про чужие данные"
        " были бы истинны от отсутствия данных вовсе"
    )


def _acting_policy(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> tuple[int, bool, dict[str, str], str] | None:
    """Действующая ревизия политики тенанта, прочитанная ИЗ БАЗЫ.

    Тем же запросом, каким её берёт продукт (``app/policy.py``): «последняя по
    номеру». Читать константу из питона здесь нельзя — узел, спрашивающий тот же
    объект, который объявляет, проверяет сам себя.
    """
    row = conn.execute(
        "select revision, paused, rules, default_mode from app.agent_policy"
        " where tenant_id = %s order by revision desc limit 1",
        (tenant_id,),
    ).fetchone()
    if row is None:
        return None
    return (int(row[0]), bool(row[1]), dict(row[2]), str(row[3]))


def test_a_freshly_seeded_tenant_arrives_with_a_policy_that_names_the_send_denial(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow]
) -> None:
    """Свежий контур приезжает с ревизией политики 1, и в ней НАЗВАН ``email.send: deny``.

    **Узел читает БД ПОСЛЕ ``corecrm seed``, а не константу из питона, и это
    предмет узла, а не форма.** До плана ``06-07`` дефолтная политика
    существовала бы объявлением в ``app/policy.py`` и не применялась бы никем:
    сид политику не писал, миграции данных политики не было. Тогда «названный
    рубеж» был бы утверждением о константе, а держало бы агента по-прежнему
    ОТСУТСТВИЕ строки — тот самый случайный механизм, который фаза объявила
    заменённым на объявленный.

    **Правило именно НАЗВАНО, а не выведено из умолчания**, и узел проверяет обе
    половины порознь: ``rules['email.send'] == 'deny'`` И ``default_mode ==
    'deny'``. Первое несущее: ``default_mode`` — законно изменяемое значение
    команды ``agent.policy_set`` (валидатор ``06-04`` стережёт только поимённые
    пороги), и у тенанта, включившего автономию, единственное, что стоит между
    агентом и самостоятельной отправкой письма клиенту, — эта строка.

    **Пауза СНЯТА, и это проверяется.** Ревизия на паузе сделала бы ВСЕ правила
    декоративными: пауза сильнее и умолчания, и поимённых порогов, — то
    есть ``email.send: deny`` не удерживал бы ничего, и снятие правила не
    изменило бы поведения. Рубеж, который нельзя уронить срывом, неотличим от
    отсутствующего.

    Утверждение снимается с ОБОИХ контуров: онбординг, работающий на первом
    тенанте и молчащий на втором, — это ровно тот дефект, который на одном
    контуре не наблюдаем.
    """
    for name, tenant_id in (
        (SEED_TENANT_SLUG, two_tenants.a),
        (NEIGHBOUR_TENANT_SLUG, two_tenants.b),
    ):
        acting = _acting_policy(owner, tenant_id)
        assert acting is not None, (
            f"у контура {name} нет НИ ОДНОЙ ревизии политики: рубеж «агент не отправляет"
            " письмо» держит отсутствие строки, а не названное правило — то есть"
            " случайный механизм, который фаза объявила заменённым"
        )
        revision, paused, rules, default_mode = acting
        assert revision == 1, f"контур {name} приехал с ревизией {revision}, а не первой"
        assert not paused, (
            f"контур {name} приехал на паузе: пауза сильнее поимённых порогов, значит"
            " email.send: deny не удерживал бы ничего и снятие правила не краснило бы"
        )
        assert rules.get("email.send") == "deny", (
            f"в политике контура {name} нет НАЗВАННОГО правила email.send: deny;"
            f" rules={rules}. Правило, выведенное из умолчания, невидимо на Экране 20"
            " и исчезает в тот момент, когда администратор ставит default_mode = auto"
        )
        assert default_mode == "deny", (
            f"умолчание политики контура {name}: {default_mode}. Дефолт нового тенанта —"
            " deny на всё, кроме явно перечисленного (06-CONTEXT)"
        )


def test_loading_the_neighbour_does_not_wipe_the_first(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow], migrated_db: str
) -> None:
    """Второй проход не сносит первый — и наоборот. МЕХАНИЗМ назван в сообщениях.

    Контроль — загрузка ОДНОГО набора того же профиля тем же мастер-сидом, то
    есть ровно то, что делает первый проход команды. Числа контура demo обязаны
    совпасть с числами после полной загрузки: расширь уборку с
    ``dataset.tenant.id`` на «всё, что не наш тенант» — и соседний контур
    исчезал бы молча, а команда по-прежнему печатала бы ``seed.done``.

    Второе утверждение снимает ту же границу в обратную сторону: после
    одиночного прохода по demo контур соседа обязан остаться на месте.

    **Контроль — ДВА такта, а не один, и это замер, а не симметрия ради
    симметрии.** С плана ``10-26`` первый проход команды кладёт сделки ВНЕ
    ``loader.load``: их пишут команды ``deal.create``/``deal.move_stage`` через
    шину, потому что внутри загрузки триггеры погашены и ни одного образа
    ``audit.change_log`` не появилось бы. Контроль, оставшийся одним
    ``loader.load``, перестал быть тем, с чем сравнивается: на профиле
    ``isolation`` разница ровно 14 строк ленты — 8 заведённых сделок плюс 6
    переносов, — и узел краснел РАСХОЖДЕНИЕМ ЧИСЕЛ, хотя уборка ни одной чужой
    строки не тронула. Такт сделок добавлен сюда тем же вызовом, которым его
    делает команда (``cli._cmd_seed_deals``); второго пути к нему заводить
    нельзя — он разошёлся бы с продуктовым молча, и узел снова доказывал бы
    свойство собственной копии.

    **Проход соседа в контроль НЕ входит, и это условие узла:** предмет —
    ОДИНОЧНЫЙ проход по demo, и позови контроль команду целиком, второе
    утверждение («сосед на месте») стало бы истинным от того, что соседа заодно
    перезагрузили.
    """
    after_full = _shape(owner, two_tenants.a)

    single = generator.build(profile=profile_named(ISOLATION_PROFILE), master_seed=TEST_MASTER_SEED)
    loader.load(single, database_url=migrated_db, announce=lambda _: None)
    _cmd_seed_deals(migrated_db, single, announce=lambda _: None)
    after_single = _shape(owner, two_tenants.a)
    neighbour_after_single = _shape(owner, two_tenants.b)

    assert after_full == after_single, (
        f"числа контура demo разошлись: после полной загрузки {after_full},"
        f" после одиночного прохода {after_single}. Уборка каждого прохода привязана"
        " к dataset.tenant.id; расхождение означает, что проход соседа тронул чужие строки"
    )
    assert neighbour_after_single.clients > 0, (
        f"после одиночного прохода по demo контур соседа обнулился:"
        f" {neighbour_after_single}. Уборка первого прохода вышла за пределы своего"
        " tenant_id — то есть повторный запуск команды сносит соседа и делает её"
        " неидемпотентной"
    )


def test_the_two_tenants_share_no_email(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow]
) -> None:
    """Почта двух контуров не пересекается — адрес называет ОДИН контур.

    Довод переписан планом ``11-23``, утверждение — нет. С решения ``D-11-12``
    («пароль выбирает учётку», план ``11-21``: ``sessions.find_logins`` и сверка
    ``api.auth.confirmed_accounts``) общая почта у двух контуров законна, и вход
    по ней работает. Сид держит адреса разными потому, что человек, проверяющий
    изоляцию, по адресу понимает, в какой контур вошёл, а печать пар «почта
    пароль» не зависит от того, какой пароль он наберёт.
    """
    first, second = _emails(owner, two_tenants.a), _emails(owner, two_tenants.b)
    shared = sorted(first & second)

    assert first, "у контура demo нет ни одной учётки — утверждение было бы про пустоту"
    assert second, "у контура neighbour нет ни одной учётки"
    assert not shared, (
        f"почта заведена в обоих контурах: {shared}. Вход по ней законен (D-11-12), но"
        " адрес сида больше не называет один контур: человек, проверяющий изоляцию, не"
        " поймёт по адресу, в какой контур вошёл"
    )


def test_the_tenant_store_is_not_built_for_either_tenant(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow]
) -> None:
    """``D-08``: tenant-store не построен ни для одного из двух контуров.

    Второй тенант в данных tenant-store не порождает и породить не может: индекс
    строится ПО КЛИЕНТУ, а потребители tenant-store — триаж фазы 3 и агент
    фазы 5. Строить его сейчас значило бы держать в памяти индекс, которого никто
    не спрашивает, и платить за него временем сборки на каждом тенанте.

    Узел на СИДОВЫХ двух тенантах, а не на самодельном контуре: тот стоит в
    ``test_index_corpus.py::test_the_tenant_store_is_not_built_in_this_phase`` и
    требует ПОДНЯТОГО ВОРКЕРА, потому что мерит состояние после сборки. Здесь
    предмет другой — состояние после ЗАГРУЗКИ профиля, — и воркер ему не нужен.

    Не вакуумно: клиентские строки бампа ``epoch`` у обоих контуров ЕСТЬ, то есть
    «строк со скоупом tenant нет» не означает «строк нет вовсе».
    """
    for name, tenant_id in (
        (SEED_TENANT_SLUG, two_tenants.a),
        (NEIGHBOUR_TENANT_SLUG, two_tenants.b),
    ):
        tenant_rows = _count(
            owner,
            "select count(*) from app.index_state where tenant_id = %s and scope_kind = 'tenant'",
            tenant_id,
        )
        client_rows = _count(
            owner,
            "select count(*) from app.index_state where tenant_id = %s and scope_kind = 'client'",
            tenant_id,
        )
        assert tenant_rows == 0, (
            f"у контура {name} построен tenant-store ({tenant_rows} строк) вопреки D-08"
        )
        assert client_rows > 0, (
            f"у контура {name} нет ни одной клиентской строки состояния индекса:"
            " утверждение про отсутствие tenant-store было бы вакуумным"
        )


def test_the_second_load_is_idempotent(
    two_tenants: Tenants,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
    tmp_path: Path,
) -> None:
    """Повтор ТОЙ ЖЕ команды оставляет два контура и те же числа.

    Это же и способ починки половинчатой загрузки: проходы идут своими
    транзакциями, падение второго оставляет первый зафиксированным, и лечится
    повтором команды — потому что уборка каждого прохода привязана к его
    собственному ``tenant_id``.
    """
    before = (_shape(owner, two_tenants.a), _shape(owner, two_tenants.b))

    assert _seed_command(migrated_db, tmp_path / "anchors.again.json") == 0

    after = (_shape(owner, two_tenants.a), _shape(owner, two_tenants.b))
    # Счёт сужен до слугов ПОД ПРОВЕРКОЙ — довод целиком у
    # `test_the_isolation_profile_loads_two_tenants` (IN-03). Здесь он остаётся
    # счётом, а не множеством: утверждения о слугах в этом узле нет, и «оба
    # объявленных контура пережили повтор» — ровно то, что число говорит.
    total = _count(
        owner,
        "select count(*) from app.tenant where slug in (%s, %s)",
        SEED_TENANT_SLUG,
        NEIGHBOUR_TENANT_SLUG,
    )

    assert total == 2, (
        f"после повторного прогона объявленных контуров {total}, а не два: повтор"
        " ТОЙ ЖЕ команды обязан оставить оба"
    )
    assert before == after, f"числа изменились от повтора: было {before}, стало {after}"


#: Корень строки, которой команда объявляет снятие соседа. Подстрока, а не
#: строка целиком: в ней печатается число удалённых строк, и оно зависит от
#: профиля. Пересказ формулировки, а не её копия, — иначе правка текста печати
#: краснела бы здесь, ничего не сломав.
NEIGHBOUR_REMOVED_MARK: Final = "СОСЕДНИЙ тенант предыдущего прогона снят"


def test_switching_to_a_profile_without_a_neighbour_removes_the_neighbour(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``WR-05``: печать команды совпадает с базой ПОСЛЕ смены профиля.

    Фикстурой ``two_tenants`` этот узел не пользуется намеренно: её предмет —
    один загруженный профиль, а здесь предмет — ПЕРЕХОД между профилями, то есть
    свойство команды, а не состояния. Уборка своя, за оба возможных контура.

    Прежде второй проход исполнялся только при объявленном соседе, а уборка
    каждого прохода была привязана к его СОБСТВЕННОМУ ``tenant_id``. Поэтому
    после ``--profile isolation``, затем ``--profile small`` соседний тенант
    оставался в базе целиком — с работающими синтетическими учётками, — а команда
    печатала один контур, один дайджест и писала ``seed.done``. Ни один узел
    этого не видел: ``test_a_profile_without_a_neighbour_builds_none`` проверяет
    поле РЕЕСТРА, а не базу.

    **Утверждений три, и третье — проба на ложно-зелёный.** Печать о снятом
    соседе обязана появляться ТОЛЬКО при фактическом удалении: печатайся она
    всегда — «уборка сработала» было бы неотличимо от «строка есть в любом
    выводе». Поэтому ``small`` прогоняется ДВАЖДЫ, и на втором прогоне (соседа
    уже нет, удалять нечего) строки быть не должно.

    Граница третьего утверждения названа: второй прогон — это «удалять нечего»
    после удаления, а не «соседа никогда не объявляли». Различить их изнутри
    команды нечем, и разницы для оператора нет: в обоих случаях база после
    команды содержит ровно объявленный контур. Профиля, у которого соседа не
    было НИКОГДА, на сессионной БД не получить — она разделяется с чужими
    ``db``-модулями (тот же довод, что у сужения счёта тенантов ниже).

    Счёт сужен до двух слугов под проверкой по той же причине.
    """
    assert _seed_command(migrated_db, tmp_path / "anchors.isolation.json") == 0
    try:
        loaded = {
            str(row[0])
            for row in owner.execute(
                "select slug from app.tenant where slug in (%s, %s) order by slug",
                (SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG),
            ).fetchall()
        }
        assert loaded == {SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG}, (
            f"профиль {ISOLATION_PROFILE} поднял {sorted(loaded)}: переход между"
            " профилями наблюдать не с чего, пока второго контура нет"
        )

        capsys.readouterr()
        assert _seed_command(migrated_db, tmp_path / "anchors.small.json", "small") == 0
        switched = capsys.readouterr().out

        survivors = {
            str(row[0])
            for row in owner.execute(
                "select slug from app.tenant where slug in (%s, %s) order by slug",
                (SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG),
            ).fetchall()
        }
        assert survivors == {SEED_TENANT_SLUG}, (
            f"после смены профиля на small из двух слугов под проверкой в базе"
            f" {sorted(survivors)}, а объявлен один — {SEED_TENANT_SLUG}. Соседний"
            " тенант остался жив при профиле, который его не объявляет: его учётки"
            " по-прежнему пускают внутрь второго контура, а команда напечатала один"
            " тенант, один дайджест и записала seed.done"
        )
        assert NEIGHBOUR_REMOVED_MARK in switched, (
            "команда сняла соседа и НЕ сказала об этом: оператор строит модель"
            " контура по печати, и расхождение печати с базой делает изоляцию"
            f" ненаблюдаемой. Напечатано: {switched!r}"
        )

        capsys.readouterr()
        assert _seed_command(migrated_db, tmp_path / "anchors.small.2.json", "small") == 0
        repeated = capsys.readouterr().out
        assert NEIGHBOUR_REMOVED_MARK not in repeated, (
            "строка про снятого соседа напечатана на прогоне, где удалять было"
            " нечего: значит она появляется всегда, и предыдущее утверждение"
            f" ничего не доказывает. Напечатано: {repeated!r}"
        )
    finally:
        # По ВЫВЕДЕННЫМ идентификаторам тестовой идентичности, а не по слагу:
        # слаг у тестового набора тот же, что у демо (критерий 17).
        for leftover in (TEST_NEIGHBOUR_TENANT_ID, TEST_TENANT_ID):
            _wipe_seed_tenant(migrated_db, leftover)


# ---------------------------------------------------------------------------
# Задача 2: чужое не резолвится, чужое не видно, чужое и derived не в корпусе
# ---------------------------------------------------------------------------

#: Голова ПЕРЕЧИСЛЯЮЩЕЙ формы продуктового запроса корпуса. Разбор — в
#: :func:`corpus_query`.
_ENUMERATING_HEAD: Final = "select s.id, s.tenant_id, s.record_class, s.subject_id"

#: Имена переменных окружения, которыми кэш ответов ПЫТАЮТСЯ включить снаружи.
#: Набор повторён у формы, которая уже стережёт `TENANT-03` в воркере
#: (`worker/tests/test_config.py`), а не выдуман здесь: предмет один и тот же, и
#: два разных списка разошлись бы молча. Импортировать нельзя — `corecrm_worker`
#: рядом с бэкендом не ставится (`D-16`).
ANSWER_CACHE_ENV: Final = (
    "CORECRM_ANSWER_CACHE",
    "CORECRM_ANSWER_CACHE_ENABLED",
    "CORECRM_SEMANTIC_CACHE",
    "CORECRM_CACHE_THRESHOLD",
    "CORECRM_CACHE_ENABLED",
)

#: Корни ИМЕНИ, по которым таблица узнаётся как кэш ОТВЕТОВ. Форма та же, что у
#: :data:`ANSWER_CACHE_ENV` рядом, и по той же причине: признак, живущий
#: безымянным литералом внутри включения, никем не читается и не проверяется.
#:
#: Откуда взят каждый корень:
#:
#: * ``answer`` — единственный корень прежней редакции признака (адрес:
#:   ``git show 492c51d:backend/tests/integration/test_tenant_isolation_seed.py``)
#:   и он же в именах переменных окружения выше;
#: * ``reply`` — из находки ``IN-04``: таблица ``ask_reply_cache`` или
#:   ``reply_cache`` прежний признак МИНОВАЛА, и это было названо ревьюером
#:   поимённо;
#: * ``response`` — тот же предмет третьим синонимом (``response_cache``). Взят
#:   затем, чтобы набор описывал КЛАСС имён, а не два уже названных примера:
#:   иначе первый же не перечисленный синоним воспроизвёл бы находку целиком.
#:
#: **Граница названа, и она про ОСТАТОК, а не про дыру.** Имя, не содержащее ни
#: одного корня из набора, этим признаком не ловится. Ущерб от такого имени
#: ограничен ВТОРОЙ половиной узла — всякая ``%cache%``-таблица обязана быть
#: тенант-ключуемой и с принудительной RLS, — и эта половина не тронута: кэш,
#: ключуемый тенантом, оракулом существования не становится.
ANSWER_CACHE_NAME_ROOTS: Final = ("answer", "reply", "response")

#: Имена-кандидаты, на которых признак проверяется КАЖДЫМ прогоном. Первые два
#: названы ревьюером в ``IN-04``, третье — прямое имя, четвёртое — третий корень.
ANSWER_CACHE_NAME_PROBE: Final = (
    "ask_reply_cache",
    "reply_cache",
    "answer_cache",
    "ask_response_cache",
)

#: Нейтральное имя, которое признак ловить НЕ должен. Не выдумано: это
#: существующая таблица кэша эмбеддингов (``app.embed_cache``, ``ENGINE-04``),
#: то есть если бы признак ловил её, узел краснел бы на исправной поставке.
NEUTRAL_CACHE_NAME: Final = "embed_cache"


def _is_answer_cache(name: str) -> bool:
    """Похоже ли имя таблицы на кэш ОТВЕТОВ. Набор корней — :data:`ANSWER_CACHE_NAME_ROOTS`.

    Регистр снимается: ``relname`` в Postgres нормализуется в нижний, но имя,
    заведённое КАВЫЧКАМИ, сохраняет регистр как есть — и прежний признак
    (``"answer" in str(name)``) на ``"AnswerCache"`` не срабатывал вовсе.
    """
    lowered = name.lower()
    return any(root in lowered for root in ANSWER_CACHE_NAME_ROOTS)


def corpus_query(head: str = _ENUMERATING_HEAD) -> str:
    """ПЕРЕЧИСЛЯЮЩАЯ форма продуктового запроса корпуса, выведенная из него самого.

    Продуктовый запрос (:data:`corecrm.app.ask.store._HAS_ACTIVE_SPANS`) —
    существование, а не выборка: он отдаёт ``select 1 … limit 1``, потому что
    «сколько именно фрагментов у клиента» — число, которого вопрос не задавал.
    Перечислить его результат нужно, чтобы посмотреть на КАЖДЫЙ фрагмент, но
    переписать запрос заново нельзя: переписанный доказывал бы свойство своей
    копии. Поэтому голова заменяется, а ``where`` остаётся ПРОДУКТОВЫМ ТЕКСТОМ
    буква в букву — вместе с фильтром класса и с привязкой к активной версии.

    Три утверждения ниже — не паранойя, а связь с продуктом: смени продукт форму
    запроса, и производная форма перестанет собираться, то есть узел покраснеет
    ЗДЕСЬ, а не начнёт молча мерить что-то другое.
    """
    product = ask_store._HAS_ACTIVE_SPANS
    assert "select 1" in product, f"продуктовый запрос корпуса сменил голову: {product!r}"
    assert " limit 1" in product, f"продуктовый запрос корпуса сменил хвост: {product!r}"
    assert "record_class" in product, (
        "в продуктовом запросе корпуса больше нет фильтра класса записи:"
        " утверждение про derived ниже стерегло бы копию, а не продукт"
    )
    derived = product.replace("select 1", head, 1).replace(" limit 1", "", 1)
    assert "record_class" in derived
    return derived


@pytest.fixture
def app_role_url(migrated_db: str) -> str:
    """DSN роли ПРИЛОЖЕНИЯ. Пароль ставится здесь — в поставке это делает initdb.

    Фикстура ФУНКЦИОНАЛЬНАЯ, а не сессионная, и это правка не косметическая:
    пароль прикладной роли независимо задают несколько модулей, и сессионная
    область означала бы, что порядок файлов в прогоне решает, какой пароль
    действует (тот же довод дословно у ``test_client_card.py``).
    """
    password = f"iso{uuid.uuid4().hex[:16]}"
    with psycopg.connect(migrated_db, autocommit=True) as admin:
        set_role_password(admin, APP_ROLE, password)
    return with_credentials(migrated_db, APP_ROLE, password)


@pytest.fixture
def app_conn(app_role_url: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение под ролью ПРИЛОЖЕНИЯ: на владельце политик нет вовсе.

    Без ``autocommit``: контекст ставится ``SET LOCAL`` внутри транзакции, и
    соединение в autocommit сделало бы каждую постановку контекста своей
    транзакцией, то есть контекст исчезал бы до следующего запроса.
    """
    with psycopg.connect(app_role_url) as conn:
        yield conn


@pytest.fixture
async def database(app_role_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Database]:
    """Пул продукта, настроенный на роль приложения. Форма взята у ``test_client_card.py``."""
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    instance = Database(min_size=1, max_size=2)
    await instance.open()
    try:
        yield instance
    finally:
        await instance.close()
        get_settings.cache_clear()


def _set_context(
    conn: psycopg.Connection[TupleRow],
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor_kind: str,
    visibility: str,
) -> None:
    """Те же четыре ``set_config``, что ставит ``adapters/db/uow.py``.

    ``is_local = true`` обязателен: плейн ``SET`` живёт до конца соединения и
    утёк бы в следующий запрос через пул — ровно тот дефект, против которого
    ``uow`` и написан (``T-02-60-06``).
    """
    conn.execute(
        "select set_config('app.tenant_id', %s, true),"
        "       set_config('app.actor_id', %s, true),"
        "       set_config('app.actor_kind', %s, true),"
        "       set_config('app.visibility_scope', %s, true)",
        (str(tenant_id), str(actor_id), actor_kind, visibility),
    )


def _any_user(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> uuid.UUID:
    row = conn.execute(
        "select id from app.app_user where tenant_id = %s order by email limit 1",
        (tenant_id,),
    ).fetchone()
    assert row is not None, f"у тенанта {tenant_id} нет ни одной учётки"
    return uuid.UUID(str(row[0]))


def _client_ids(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> list[uuid.UUID]:
    rows = conn.execute(
        "select id from public.client where tenant_id = %s order by id", (tenant_id,)
    ).fetchall()
    return [uuid.UUID(str(row[0])) for row in rows]


def _insert_derived_span_at_active(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> uuid.UUID:
    """Вставить один спан класса ``derived`` АКТИВНОЙ версии — мимо писателя.

    **Зачем это нужно на сидовых данных.** Писатель активной версии
    (``loader.write_active_spans``) отбирает записи класса ``observed`` и пишет
    литерал ``'observed'``, поэтому ``derived``-спанов активной версии в контуре
    сида не бывает вовсе: все они лежат на СИДОВОЙ версии нарезки. Корпус же
    привязан к активной. Значит без этой строки класс отсекается ДВАЖДЫ
    независимо, и утверждение «в корпусе нет ``derived``» стережёт отсутствие
    данных, а не работу фильтра (``WR-03``; замер — у записи ``02-60`` в
    ``deferred-items.md``).

    Форма повторяет ``test_index_corpus.py::_insert_derived_span``, и ключ
    считается той же продуктовой функцией ``corecrm.domain.spans.span_id``:
    подделанный ключ означал бы строку, которой в поставке не бывает. Источник и
    носитель берутся у СУЩЕСТВУЮЩЕГО спана активной версии этого же тенанта —
    иначе фрагмент висел бы на клиенте, которого политика видимости не пускает, и
    зелень утверждения объяснялась бы видимостью, а не фильтром класса.

    Уборки за собой нет намеренно: фикстура ``two_tenants`` функциональная и
    сносит оба контура (``_wipe_seed_tenant`` гасит триггеры и проходит
    ``loader.WIPE_ORDER``, где ``public.content_span`` стоит первой).
    """
    row = conn.execute(
        "select source_kind, source_id, subject_id from public.content_span"
        " where tenant_id = %s and chunker_version = %s and record_class = 'observed'"
        "   and subject_id is not null"
        " order by id limit 1",
        (tenant_id, ACTIVE_CHUNKER_VERSION),
    ).fetchone()
    assert row is not None, (
        f"у тенанта {tenant_id} нет ни одного спана активной версии"
        f" ({ACTIVE_CHUNKER_VERSION}), от которого взять источник и носителя:"
        " загрузка профиля не дошла до прохода активной версии"
    )
    source_kind, source_id, subject_id = (
        str(row[0]),
        uuid.UUID(str(row[1])),
        uuid.UUID(str(row[2])),
    )
    identifier = span_id(source_id, DERIVED_SPAN_ORD, ACTIVE_CHUNKER_VERSION)
    conn.execute(
        "insert into public.content_span"
        " (id, tenant_id, source_kind, source_id, ord, chunker_version, subject_id,"
        "  record_class, quote, text)"
        " values (%s, %s, %s, %s, %s, %s, %s, 'derived', %s, %s)",
        (
            identifier,
            tenant_id,
            source_kind,
            source_id,
            DERIVED_SPAN_ORD,
            ACTIVE_CHUNKER_VERSION,
            subject_id,
            DERIVED_SPAN_TEXT,
            DERIVED_SPAN_TEXT,
        ),
    )
    return identifier


def _a_client_with_responsible(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID]:
    """Клиент «в работе» и его ответственный. Оба под владельцем — это КОНТРОЛЬ."""
    row = conn.execute(
        "select id, responsible_user_id from public.client"
        " where tenant_id = %s and archived_at is null and responsible_user_id is not null"
        " order by id limit 1",
        (tenant_id,),
    ).fetchone()
    assert row is not None, f"у тенанта {tenant_id} нет ни одного неархивного клиента"
    return uuid.UUID(str(row[0])), uuid.UUID(str(row[1]))


def _collect_corpus(
    conn: psycopg.Connection[TupleRow],
    *,
    viewer_tenant: uuid.UUID,
    viewer_user: uuid.UUID,
    clients: list[uuid.UUID],
) -> list[tuple[uuid.UUID, uuid.UUID, str, uuid.UUID]]:
    """Корпус ASK глазами ОДНОГО тенанта, собранный продуктовым ``where``.

    Режим видимости — ``tenant``: это ровно тот режим, в котором корпус читает
    сборка индекса (``D-19``), то есть САМАЯ ШИРОКАЯ видимость, которую продукт
    вообще выдаёт. Утверждение, снятое в ней, строго сильнее утверждения,
    снятого в видимости одного человека: сузишь режим — и «чужого не видно»
    станет верно ещё и от того, что не видно почти ничего.

    **Карточки перебираются ПООДИНОЧКЕ, но параметр всё равно СПИСОК**
    (``D-10-25`` исход 1). Продуктовый ``where`` спрашивает цепочку —
    ``s.subject_id = any(%(client_ids)s::uuid[])``, — и ключа ``client_id`` у
    него больше нет вовсе: ``psycopg`` на таком словаре отказывает
    ``query parameter missing``. Перебор при этом остаётся поштучным намеренно:
    предмет узла — «в корпусе тенанта A нет фрагментов тенанта B», и он
    требует знать, ОТ КАКОЙ карточки пришла каждая строка. Цепочка здесь ни при
    чём: объединений в сидовом контуре нет, звено ровно одно.
    """
    query = corpus_query()
    collected: list[tuple[uuid.UUID, uuid.UUID, str, uuid.UUID]] = []
    _set_context(
        conn,
        tenant_id=viewer_tenant,
        actor_id=viewer_user,
        actor_kind="agent",
        visibility="tenant",
    )
    for client_id in clients:
        rows = conn.execute(
            query,
            {"client_ids": [str(client_id)], "chunker_version": ACTIVE_CHUNKER_VERSION},
        ).fetchall()
        collected.extend(
            (
                uuid.UUID(str(row[0])),
                uuid.UUID(str(row[1])),
                str(row[2]),
                uuid.UUID(str(row[3])),
            )
            for row in rows
        )
    conn.rollback()
    return collected


def test_each_seeded_login_resolves_to_its_own_tenant(
    two_tenants: Tenants,
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
) -> None:
    """``app.resolve_login`` отдаёт КАЖДОЙ учётке её собственный тенант.

    Резолвер определяет тенант ПО ПОЧТЕ и обязан это делать: в момент входа
    тенант ещё неизвестен, а предикат политики без тенанта даёт ноль строк —
    поэтому функция ``SECURITY DEFINER`` и обходит RLS. Цена обхода прямая:
    ошибка здесь — это ВХОД В ЧУЖОЙ КОНТУР, а не неудобство.

    Проверяются ВСЕ учётки обоих контуров, а не по одной: «первый попавшийся»
    отличается от правильного ответа только на части набора, и выборка из одной
    почты его бы не поймала.
    """
    expected = {email: two_tenants.a for email in _emails(owner, two_tenants.a)} | {
        email: two_tenants.b for email in _emails(owner, two_tenants.b)
    }
    assert len(expected) >= 8, (
        f"учёток на двоих всего {len(expected)} — узел стерёг бы почти пустой набор"
    )

    wrong: list[str] = []
    for email, tenant_id in sorted(expected.items()):
        rows = app_conn.execute(
            "select tenant_id from app.resolve_login(%s) limit 2", (email,)
        ).fetchall()
        app_conn.rollback()
        if len(rows) != 1 or uuid.UUID(str(rows[0][0])) != tenant_id:
            wrong.append(f"{email}: ожидался {tenant_id}, получено {[str(r[0]) for r in rows]}")

    assert not wrong, (
        "app.resolve_login вернул не тот тенант: "
        + "; ".join(wrong)
        + ". Резолвер определяет тенант ПО ПОЧТЕ и обходит RLS (SECURITY DEFINER),"
        " поэтому ошибка здесь означает вход в ЧУЖОЙ контур, а не неудобство"
    )


async def test_a_client_of_the_other_tenant_is_indistinguishable_from_a_missing_one(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """``D-18`` на сидовых данных: чужая карточка не «закрыта», её НЕ СУЩЕСТВУЕТ.

    Снимается под ролью ПРИЛОЖЕНИЯ через продуктовый ``client_card`` и продуктовый
    ``unit_of_work``: на владельце-суперпользователе политик нет, и тот же узел
    его соединением был бы зелен при полностью снятой RLS.

    Форма сравнения взята у ``test_client_card.py``: исход на чужом клиенте обязан
    совпасть с исходом на случайном UUID. Различие само сообщало бы, что запись
    есть.

    Не вакуумно: СВОЯ карточка тем же вызовом отдаётся. Без этого утверждения оба
    ``None`` были бы истинны и при наглухо закрытой таблице.
    """
    own_client, responsible = _a_client_with_responsible(owner, two_tenants.a)
    foreign_client, _ = _a_client_with_responsible(owner, two_tenants.b)
    actor = Actor(
        kind="human",
        id=UserId(responsible),
        tenant=TenantId(two_tenants.a),
        capabilities=frozenset({"client:read"}),
    )

    async with database.unit_of_work(actor) as connection:
        own = await client_card(connection, ClientId(own_client))
        foreign = await client_card(connection, ClientId(foreign_client))
        missing = await client_card(connection, ClientId(uuid.uuid4()))

    assert own is not None, (
        f"своя карточка {own_client} не отдалась ответственному {responsible}:"
        " утверждения ниже были бы истинны от того, что не видно вообще ничего"
    )
    assert foreign is None, (
        f"на запрос карточки {foreign_client} ЧУЖОГО тенанта актору тенанта"
        f" {two_tenants.a} вернулась карточка {foreign.id if foreign else None}."
        " Возвращённый идентификатор назван РЯДОМ с запрошенным намеренно: совпадают"
        " они — не сработала тенант-политика public.client (RLS снята или обойдена"
        " ролью с BYPASSRLS); расходятся — запрос ушёл не туда, и чинить надо не RLS"
    )
    assert foreign == missing, (
        f"исход на чужом клиенте ({foreign!r}) отличается от исхода на несуществующем"
        f" ({missing!r}): различие само отвечает «такая запись есть», то есть форма"
        " ответа стала оракулом существования (D-18)"
    )


def test_the_corpus_of_one_tenant_holds_nothing_of_the_other_and_nothing_derived(
    two_tenants: Tenants,
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
) -> None:
    """``ASK-07`` на СИДОВЫХ данных: два факта — ДВУМЯ утверждениями.

    Корпус собирается ``where``-частью ПРОДУКТОВОГО запроса (см.
    :func:`corpus_query`), под ролью приложения, в режиме видимости ``tenant`` —
    то есть в самом широком режиме, который продукт вообще выдаёт (``D-19``).

    **Утверждения разведены намеренно.** Фильтр класса стоит на входе корпуса
    НЕЗАВИСИМО от тенанта, поэтому одно объединённое утверждение прошло бы за
    оба: «в корпусе нет derived» было бы верно и в корпусе, целиком набранном из
    чужого контура. Разбор этой ловушки — в SUMMARY плана ``02-58``.

    **Не вакуумно, и обе половины защищены отдельно:** корпус НЕПУСТ, и
    ``derived``-спан АКТИВНОЙ версии у этого тенанта ЕСТЬ. Второе — не
    наблюдение, а действие: сид таких спанов не порождает (писатель активной
    версии отбирает ``observed`` и пишет литерал ``'observed'``), поэтому один
    вставляется здесь же, мимо писателя, функцией
    :func:`_insert_derived_span_at_active`.

    **Прежняя редакция считала ``derived``-строки БЕЗ фильтра версии** и потому
    проходила на популяции, которой корпус не читает: класс отсекался ДВАЖДЫ
    независимо, и утверждение ниже не могло упасть ни при какой правке продукта
    (``WR-03``; адрес прежней формы —
    ``git show 492c51d:backend/tests/integration/test_tenant_isolation_seed.py``).
    Теперь расширение продуктового фильтра класса роняет ИМЕННО его.

    Копией ``test_index_corpus.py::test_only_observed`` этот узел не становится:
    там предмет — вход ИНДЕКСАТОРА (и нужен поднятый воркер), здесь — ``where``
    продуктового запроса корпуса на СИДОВЫХ данных под ролью приложения.
    """
    clients_a = _client_ids(owner, two_tenants.a)
    clients_b = _client_ids(owner, two_tenants.b)
    assert clients_a and clients_b, "у одного из контуров нет клиентов"

    _insert_derived_span_at_active(owner, two_tenants.a)
    derived_at_active = _count(
        owner,
        "select count(*) from public.content_span"
        " where tenant_id = %s and record_class = 'derived' and chunker_version = %s",
        two_tenants.a,
        ACTIVE_CHUNKER_VERSION,
    )

    corpus = _collect_corpus(
        app_conn,
        viewer_tenant=two_tenants.a,
        viewer_user=_any_user(owner, two_tenants.a),
        clients=clients_a + clients_b,
    )

    assert corpus, (
        "корпус тенанта demo пуст: оба утверждения ниже были бы истинны от пустоты,"
        " то есть охраняли бы ноль"
    )
    assert derived_at_active > 0, (
        f"у тенанта {two_tenants.a} нет ни одного derived-спана АКТИВНОЙ версии"
        f" ({ACTIVE_CHUNKER_VERSION}) — утверждение «в корпусе нет derived» ниже"
        " ВАКУУМНО: класс отсекается ещё и фильтром версии, а все derived-спаны сида"
        " лежат на сидовой версии нарезки, которую корпус не читает вовсе."
        " Выходов ДВА, и молчаливого третьего быть не должно: либо спан активной"
        " версии вставляется здесь же, мимо писателя (форма —"
        " test_index_corpus.py::test_only_observed, здесь —"
        " _insert_derived_span_at_active), либо пункт объявляется непроверяемым на"
        " сидовых данных ЯВНО — записью в deferred-items.md с адресатом"
    )

    foreign = sorted({str(row[3]) for row in corpus if row[1] == two_tenants.b})
    assert not foreign, (
        f"в корпусе тенанта {two_tenants.a} лежат фрагменты клиентов чужого контура:"
        f" {foreign}. Тенант в тексте запроса не упоминается — границу держит RLS"
        " (tenant_id = app.tenant_id), значит политика снята, обойдена или"
        " app.tenant_id поставлен не тот"
    )

    derived = sorted({str(row[0]) for row in corpus if row[2] == "derived"})
    assert not derived, (
        f"в корпусе оказались фрагменты класса derived: {derived}. Фильтр"
        " record_class = 'observed' стоит на ВХОДЕ корпуса, а не после retrieval:"
        " вывод модели, написанный словами вопроса, выигрывает top-k у первоисточника"
        " систематически, и отсеивать его после выборки поздно — место в окне он уже занял"
    )


def test_the_answer_cache_stays_off_with_two_tenants(
    two_tenants: Tenants,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``TENANT-03`` на двухтенантном контуре: кэш ответов выключен ЗАПРЕТОМ.

    Второй тенант — первый вход, на котором кэш, ключуемый ТЕКСТОМ запроса, отдал
    бы ответ одного контура другому, ничего при этом не показав: попадание по
    чужому вопросу само отвечает «такая переписка есть» (тот же класс, что
    CWE-524). Поэтому проверка остаётся проверкой ОТСУТСТВИЯ ключа — именно она
    краснеет при попытке кэш включить, тогда как проверка значения ``False``
    стерегла бы умолчание, а умолчание меняется одной строкой и молча.

    Половины две, и вторая нужна ровно потому, что первая живёт в НАСТРОЙКАХ.
    Ключа нет — но кэш можно завести и таблицей. Поэтому здесь же утверждается:
    всякая кэш-таблица в СХЕМЕ ЭТОЙ ЖЕ ДВУХТЕНАНТНОЙ БАЗЫ несёт ``tenant_id``,
    закрыта ``force row level security`` и имеет хотя бы одну политику. Кэш
    эмбеддингов (``app.embed_cache``, ``ENGINE-04``) под запрет не попадает и
    служит здесь защитой от вакуумности: кэш-таблицы в базе ЕСТЬ.

    **Признак «это кэш ОТВЕТОВ» вынесен в** :func:`_is_answer_cache` **и считает
    по названному набору корней** (:data:`ANSWER_CACHE_NAME_ROOTS`). Прежняя
    редакция держала одну подстроку ``answer`` внутри включения, и таблица
    ``ask_reply_cache`` или ``reply_cache`` проходила запрет молча (``IN-04``).
    Взята дорога РАСШИРЕНИЯ признака, а не «назвать границу и оставить как есть»,
    и причина в проверяемости: названная граница гейтуется только чтением прозы
    глазами, а расширенный признак — утверждением, которое исполняется каждым
    прогоном (обе пробы ниже, в обе стороны). Границу набор всё равно называет,
    но уже про ОСТАТОК — разбор у самой константы.
    """
    from corecrm.settings import Settings

    offenders = sorted(name for name in Settings.model_fields if "cache" in name.lower())
    assert offenders == [], f"кэш стал настройкой процесса API: {offenders}"

    monkeypatch.setenv("CORECRM_WORKER_URL", "http://worker:8090")
    get_settings.cache_clear()
    assert Settings().worker_url == "http://worker:8090", (
        "настройки не читают окружение — утверждение «переменная проигнорирована»"
        " выполнялось бы у класса, который игнорирует всё"
    )
    for name in ANSWER_CACHE_ENV:
        monkeypatch.setenv(name, "1")
    dumped = Settings().model_dump()
    assert not [key for key in dumped if "cache" in key.lower()], (
        f"кэш появился в настройках из окружения: {sorted(dumped)}"
    )
    get_settings.cache_clear()

    cache_tables = owner.execute(
        "select c.relnamespace::regnamespace::text, c.relname, c.relforcerowsecurity,"
        "       (select count(*) from pg_policy p where p.polrelid = c.oid),"
        "       (select count(*) from pg_attribute a"
        "         where a.attrelid = c.oid and a.attname = 'tenant_id' and a.attnum > 0)"
        "  from pg_class c"
        " where c.relkind = 'r'"
        "   and c.relnamespace::regnamespace::text in ('app', 'public', 'audit')"
        "   and c.relname like '%cache%'"
        " order by 1, 2"
    ).fetchall()

    assert cache_tables, (
        "в схеме нет ни одной таблицы с 'cache' в имени: утверждения про их"
        " тенант-ключ были бы вакуумными"
    )
    unguarded = [
        f"{schema}.{name}"
        for schema, name, forced, policies, tenant_column in cache_tables
        if not (bool(forced) and int(policies) > 0 and int(tenant_column) == 1)
    ]
    assert not unguarded, (
        f"кэш-таблица без тенант-ключа или без принудительной RLS: {unguarded}."
        " Кэш, не ключуемый тенантом, — это оракул существования: попадание по чужому"
        " вопросу отвечает «такая переписка есть», не показав ни строки"
    )
    # Проба самого ПРИЗНАКА, исполняемая КАЖДЫМ прогоном, а не мутацией руками:
    # способность утверждения ниже покраснеть не должна зависеть от того, что
    # кто-то однажды повторит правку схемы вручную.
    missed = [name for name in ANSWER_CACHE_NAME_PROBE if not _is_answer_cache(name)]
    assert missed == [], (
        f"признак кэша ответов НЕ ловит имена {missed} — а именно такие имена и"
        " минуют его молча (IN-04). Утверждение ниже стерегло бы только тот один"
        f" корень, который в имени случайно оказался: набор — {ANSWER_CACHE_NAME_ROOTS}"
    )
    assert not _is_answer_cache(NEUTRAL_CACHE_NAME), (
        f"признак кэша ответов ловит нейтральное имя {NEUTRAL_CACHE_NAME!r}: кэш"
        " эмбеддингов под запрет TENANT-03 не попадает (ENGINE-04), и узел краснел"
        " бы на исправной поставке"
    )

    answer_like = [
        f"{schema}.{name}" for schema, name, _, _, _ in cache_tables if _is_answer_cache(str(name))
    ]
    assert answer_like == [], (
        f"в схеме появился кэш ОТВЕТОВ: {answer_like}. TENANT-03 запрещает его"
        " независимо от того, ключуется он тенантом или нет"
    )


# ---------------------------------------------------------------------------
# План 11-16, задача 2: девять поверхностей поимённо — предпосылка и утверждение
# ---------------------------------------------------------------------------
#
# **Каждая поверхность закрытого списка гейта получает ПАРУ, и пара разведена
# двумя assert'ами со своими сообщениями.** (а) Предпосылка: тот же срез ПОД
# СВОИМ тенантом отдаёт хотя бы один адрес этого тенанта. (б) Утверждение: под
# сессией СОСЕДА он не отдаёт ни одного. Слитая предпосылка не различала бы
# «сосед не видит» и «видеть было нечего» — а «вне транзакции строк нет» зелено
# у среза, которому нечего было отдавать (``test_export_rls.py``, ``D-10-35``).
#
# **Сессия соседа открыта в САМОЙ ШИРОКОЙ видимости, которую продукт выдаёт** —
# ``visibility_scope="tenant"`` (так корпус читает сборка индекса, ``D-19``).
# Довод не вкусовой, он измерен пробами плана: в видимости ``user``
# RESTRICTIVE-политика ``app.can_see`` спрашивает поддерево спрашивающего ВНУТРИ
# его тенанта и сама прячет чужую строку, то есть утверждение (б) оставалось бы
# зелёным со снятой ``tenant_isolation`` и свидетельствовало бы о другом
# механизме. В видимости ``tenant`` чужое отделяет ровно политика тенанта.
#
# **Направлений ДВА, и оба — в ОДНОМ узле на поверхность (план ``11-23``).** До
# плана направление было одно: у соседа не было ни воронки, ни сделок (замер
# ``11-16``: ``app.deal`` 8 против 0, находка ``D-11-26``), и обратная
# предпосылка «срезов отчётов» не выполнилась бы. Решение владельца — «засеять
# соседа»: доску ему кладёт тот же продуктовый проход под ролью политик, и
# контур, о котором спрашивают, имеет что отдать на КАЖДОЙ из девяти
# поверхностей в обе стороны. Девять узлов, а не восемнадцать: засев профиля —
# цена узла, и память бокса её считает.
#
# **У доски и «Воронки» — СВОИ предпосылки, а не только общая.** Общая
# («срез отдал хоть один свой адрес») у ``reports`` выполняется людьми среза
# «Нагрузка» и без воронки, а у ``ui`` — списком клиентов и без доски. Свои
# предпосылки стоят на подмножествах адресов контура (``Target.board`` и
# ``Target.funnel``): выдача своего тенанта обязана пересечь их.

#: Слово вопроса обычного поиска. Взято из формулировки, которая есть В ОБОИХ
#: контурах (замер плана ``11-16``: 34 общих предложения во фрагментах), — значит
#: выдача соседа НЕПУСТА и состоит из его собственных строк, а утверждение «ни
#: одной строки демонстрационного» проверяет границу, а не пустую выдачу.
SEARCH_QUESTION: Final = "договор"

#: Пометка адреса-ИНН. Выгрузка отдаёт строки без идентификаторов карточек, и
#: строка демонстрационного контура узнаётся по ИНН. Префикс отделяет его от
#: UUID-адресов других срезов в одном множестве.
_INN: Final = "inn:"


@dataclass(frozen=True, slots=True)
class Viewer:
    """Сессия одного контура: администратор, видимость — весь тенант."""

    tenant: uuid.UUID
    actor: Actor


@dataclass(frozen=True, slots=True)
class Target:
    """Адреса ОДНОГО из двух контуров, о которых спрашивают ОБЕ сессии.

    Сняты владельцем — это контрольные числа, а не утверждения об изоляции.
    ``owned`` — все адреса контура тех видов, которые отдают девять срезов;
    утверждения сравнивают выдачу с ним, а не со своими же входами.

    ``board_*`` и ``funnel`` — ПОДМНОЖЕСТВА ``owned`` для своих предпосылок доски
    и «Воронки»: живая воронка контура (первая по ``(position, id)``, как её
    выбирают оба запроса), её живые стадии и сделки контура на ней. Воронки нет —
    подмножества пусты, и своя предпосылка краснеет, а не падает ``_target``.
    """

    tenant: uuid.UUID
    clients: tuple[uuid.UUID, ...]
    spans: tuple[tuple[uuid.UUID, uuid.UUID], ...]
    emails: tuple[str, ...]
    name_query: str
    owned: frozenset[str]
    board_pipeline: str | None
    board_stages: frozenset[str]
    board_deals: frozenset[str]
    funnel: frozenset[str]

    @property
    def board(self) -> frozenset[str]:
        pipeline = frozenset() if self.board_pipeline is None else frozenset({self.board_pipeline})
        return pipeline | self.board_stages | self.board_deals


SurfaceRead = Callable[[Database, Viewer, Target], Awaitable[frozenset[str]]]


def _viewer(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> Viewer:
    row = owner.execute(
        "select id from app.app_user where tenant_id = %s and email like 'admin@%%'",
        (tenant_id,),
    ).fetchone()
    assert row is not None, f"у контура {tenant_id} нет администратора — смотреть некому"
    actor = Actor(
        kind="human",
        id=UserId(uuid.UUID(str(row[0]))),
        tenant=TenantId(tenant_id),
        capabilities=frozenset(),
    )
    return Viewer(tenant=tenant_id, actor=actor)


def _ids(owner: psycopg.Connection[TupleRow], sql: str, *params: object) -> set[str]:
    return {str(row[0]) for row in owner.execute(sql, params).fetchall()}


#: Живая воронка контура — ТЕМ ЖЕ порядком, каким её выбирают доска
#: (``queries/deals.py::_BOARD_SQL``) и «Воронка» (``queries/reports.py::_FUNNEL_CTES``):
#: ``order by position, id limit 1``. Владелец добавляет предикат тенанта — это
#: контроль, а не продукт.
_LIVE_PIPELINE_OF: Final = (
    "select id from app.pipeline where tenant_id = %s and archived_at is null"
    " order by position, id limit 1"
)


def _target(owner: psycopg.Connection[TupleRow], *, of: uuid.UUID, other: uuid.UUID) -> Target:
    """Адреса контура ``of`` — КОНТРОЛЬ владельцем; ``other`` — второй контур пары.

    ИНН, совпавший у двух контуров, из «своих» исключён в ОБЕ стороны: строка
    выгрузки с таким ИНН не говорила бы, ЧЬЯ она, и утверждение стало бы
    неоднозначным.
    """
    a, b = of, other
    pipeline_row = owner.execute(_LIVE_PIPELINE_OF, (a,)).fetchone()
    pipeline = None if pipeline_row is None else str(pipeline_row[0])
    stages = (
        set()
        if pipeline is None
        else _ids(
            owner,
            "select id from app.stage"
            " where tenant_id = %s and pipeline_id = %s and archived_at is null",
            a,
            pipeline,
        )
    )
    deals = (
        set()
        if pipeline is None
        else _ids(
            owner, "select id from app.deal where tenant_id = %s and pipeline_id = %s", a, pipeline
        )
    )
    clients = tuple(sorted(uuid.UUID(c) for c in _ids(owner, _CLIENTS_OF, a)))
    spans = tuple(
        (uuid.UUID(str(row[0])), uuid.UUID(str(row[1])))
        for row in owner.execute(
            "select id, subject_id from public.content_span"
            " where tenant_id = %s and chunker_version = %s and record_class = 'observed'"
            "   and subject_id is not null"
            " order by id limit 24",
            (a, ACTIVE_CHUNKER_VERSION),
        ).fetchall()
    )
    emails = tuple(
        sorted(
            str(row[0])
            for row in owner.execute(
                "select distinct i.value from public.identity i"
                "  join public.contact c on c.tenant_id = i.tenant_id and c.id = i.contact_id"
                " where i.tenant_id = %s and i.kind = 'email' and c.client_id is not null",
                (a,),
            ).fetchall()
        )
    )
    name_row = owner.execute(
        "select legal_name from public.client where tenant_id = %s order by id limit 1", (a,)
    ).fetchone()
    assert name_row is not None
    inns = _ids(owner, "select inn from public.client where tenant_id = %s", a) - _ids(
        owner, "select inn from public.client where tenant_id = %s", b
    )
    owned = (
        {str(client) for client in clients}
        | _ids(owner, "select id from public.content_span where tenant_id = %s", a)
        | _ids(owner, "select id from public.interaction where tenant_id = %s", a)
        | _ids(owner, "select id from public.note where tenant_id = %s", a)
        | _ids(owner, "select id from app.stage where tenant_id = %s", a)
        | _ids(owner, "select id from app.app_user where tenant_id = %s", a)
        | {f"{_INN}{inn}" for inn in inns}
        | ({pipeline} if pipeline is not None else set())
        | deals
    )
    return Target(
        tenant=a,
        clients=clients,
        spans=spans,
        emails=emails,
        name_query=str(name_row[0]).split()[-1],
        owned=frozenset(owned),
        board_pipeline=pipeline,
        board_stages=frozenset(stages),
        board_deals=frozenset(deals),
        funnel=frozenset(stages),
    )


_CLIENTS_OF: Final = "select id from public.client where tenant_id = %s"


async def _read_ui(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """Список клиентов, карточка каждого адреса и ДОСКА — продуктовыми запросами экранов.

    Доска — модуль поверхности ``ui`` (``queries/deals.py`` в ``ISOLATION_SURFACES``),
    поэтому новой поверхности она не заводит: её воронка, стадии колонок и сделки
    карточек ложатся в ту же выдачу. До плана ``11-23`` доски в срезе не было, и
    пара ``ui`` её изоляции не проверяла вовсе.
    """
    found: set[str] = set()
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        page = await clients_query.list_clients(uow, limit=clients_query.MAX_LIMIT)
        found |= {str(item.id) for item in page.items}
        for client in target.clients:
            card = await client_card(uow, ClientId(client))
            if card is not None:
                found.add(str(card.id))
        view = await board(uow)
        if view is not None:
            found.add(str(view.pipeline_id))
            for column in view.stages:
                found.add(str(column.stage.id))
                found |= {str(card.id) for card in column.items}
    return frozenset(found)


async def _read_search(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """⌘K: совпадения в переписке по слову общей формулировки и клиенты по названию."""
    found: set[str] = set()
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        page = await history_search.search_history(
            uow, query=SEARCH_QUESTION, limit=history_search.MAX_LIMIT
        )
        for item in page.items:
            found |= {str(item.client_id), str(item.source_id)}
            if item.span_id is not None:
                found.add(str(item.span_id))
        clients = await search_clients(uow, query=target.name_query)
        found |= {str(item.id) for item in clients.items}
    return frozenset(found)


async def _read_ask(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """Рубеж ``ACCESS-05`` и корпус под ним: что ушло бы воркеру по адресам контура."""
    found: set[str] = set()
    query = corpus_query()
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        for client in target.clients:
            if await ask_store.corpus_state(uow, ClientId(client)) == "ready":
                found.add(str(client))
            cursor = await uow.execute(
                query,
                {"client_ids": [str(client)], "chunker_version": ACTIVE_CHUNKER_VERSION},
            )
            found |= {str(row[0]) for row in await cursor.fetchall()}
    return frozenset(found)


async def _read_agent(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """Обоснование хода: фрагмент ПО АДРЕСУ, ровно как его проверяет петля агента.

    ``resolve_facts`` ищет фрагмент только по ``id`` — карточки в предикате нет,
    тенанта тоже. Значит адрес чужого фрагмента, доехавший до агента, отделяет
    от его текста одна политика тенанта.
    """
    found: set[str] = set()
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        for span, subject in target.spans:
            refs = [str(span)]
            (number,) = marker_map(refs)
            try:
                facts = await resolve_facts(
                    uow, [{"ref": number, "claim": "проба изоляции"}], refs, [subject]
                )
            except ExplanationUnverifiable:
                continue
            found |= {str(fact.span_id) for fact in facts}
    return frozenset(found)


async def _read_export(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """Выгрузка клиентов серверным курсором ВНУТРИ транзакции — как тело ответа."""
    found: set[str] = set()
    sliced = clients_query.clients_export(responsible=None, query=None)
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as connection:
        async for row in stream_rows(connection, sliced.sql, sliced.params, name="iso_export"):
            found.add(f"{_INN}{row[2]}")
    return frozenset(found)


async def _read_reports(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """«Воронка» — стадии контура; «Нагрузка» — люди контура."""
    found: set[str] = set()
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        sliced = await funnel(uow)
        if sliced is not None:
            found |= {str(row.stage.id) for row in sliced.rows}
        found |= {str(row.user.user_id) for row in (await load(uow)).rows}
    return frozenset(found)


async def _read_imports(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """Сопоставление строк файла с карточками — почтами клиентов контура."""
    rows = [RowIdentities(row=index, email=email) for index, email in enumerate(target.emails, 2)]
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        results = await match_rows(uow, rows)
    return frozenset(str(item.client_id) for item in results if item.client_id is not None)


async def _read_duplicates(database: Database, viewer: Viewer, target: Target) -> frozenset[str]:
    """Пары-кандидаты: одинаковое юрлицо у двух контуров — их прямой случай."""
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        pairs = await duplicates_query.duplicate_candidates(uow, limit=duplicates_query.MAX_LIMIT)
    return frozenset(str(side.id) for pair in pairs for side in (pair.left, pair.right))


#: Срез на каждую поверхность, кроме здоровья: у него не адреса, а числа, и пара
#: у него своя (:func:`_health_pair`). Ключи обязаны совпасть со списком гейта —
#: это держит :func:`test_the_run_covers_exactly_the_surfaces_of_the_gate`.
SURFACE_READS: Final[dict[str, SurfaceRead]] = {
    "ui": _read_ui,
    "search": _read_search,
    "ask": _read_ask,
    "agent": _read_agent,
    "export": _read_export,
    "reports": _read_reports,
    "imports": _read_imports,
    "duplicates": _read_duplicates,
}


def _board_premise(target: Target, seen: frozenset[str]) -> list[str]:
    missing = []
    if not seen & target.board_stages:
        missing.append(f"ни одной стадии своей доски (стадий у контура {len(target.board_stages)})")
    if not seen & target.board_deals:
        missing.append(f"ни одной сделки своей доски (сделок у контура {len(target.board_deals)})")
    return missing


def _funnel_premise(target: Target, seen: frozenset[str]) -> list[str]:
    if seen & target.funnel:
        return []
    return [f"ни одной стадии своей «Воронки» (стадий у контура {len(target.funnel)})"]


#: СВОИ предпосылки поверхностей — по подмножествам адресов контура, а не по общей
#: выдаче. Ключ — поверхность гейта, значение — (довод, проверка).
#:
#: Общая предпосылка «срез отдал хоть один свой адрес» у этих двух поверхностей
#: выполняется БЕЗ предмета: у ``ui`` — списком клиентов при пустой доске, у
#: ``reports`` — людьми среза «Нагрузка» при пустой «Воронке» (замер плана
#: ``11-23``, проба (в): у соседа без воронки общая предпосылка ``reports``
#: зелена). Без своей предпосылки утверждение «чужая сессия не видит доски»
#: было бы зелено и у контура, которому нечего показывать.
OWN_PREMISES: Final[dict[str, tuple[str, Callable[[Target, frozenset[str]], list[str]]]]] = {
    "ui": (
        "своя доска: выдача пересекает доску контура хотя бы одной стадией и одной сделкой",
        _board_premise,
    ),
    "reports": (
        "своя «Воронка»: выдача пересекает стадии живой воронки контура хотя бы одной",
        _funnel_premise,
    ),
}

#: Компонент, на котором стоит пара здоровья. Единственный, у кого на засеянном
#: контуре ненулевое ``pending`` (``D-11-18``: сид оставляет звонки ждать).
HEALTH_COMPONENT: Final = "stttranscribe"

#: Контрольное число владельцем для того же компонента: звонки, ждущие
#: расшифровки (адрес правила — таблица ``11-10-SUMMARY`` § 1, строка 4). Это
#: КОНТРОЛЬ, а не второй дом правила: утверждение ниже сверяет с ним и СВОЮ
#: сторону, и расхождение правила с контролем краснит пару, а не молчит.
_WAITING_CALLS: Final = (
    "select count(*) from app.call"
    " where tenant_id = %s and transcript_state in ('queued', 'transcribing')"
)

#: Параметры прогона — ИЗ списка гейта, а не из :data:`SURFACE_READS`.
_SURFACE_PARAMS: Final = tuple(sorted(ISOLATION_SURFACES))

#: Направления пары. Запись ``X→Y`` значит «адреса контура X глазами сессии Y»;
#: своя сторона направления — сессия X. Оба направления проверяются ВНУТРИ узла
#: поверхности одним засевом (план ``11-23``).
_DIRECTIONS: Final = (
    f"{SEED_TENANT_SLUG}→{NEIGHBOUR_TENANT_SLUG}",
    f"{NEIGHBOUR_TENANT_SLUG}→{SEED_TENANT_SLUG}",
)


def _sides(direction: str, tenants: Tenants) -> tuple[uuid.UUID, uuid.UUID]:
    """``(of, other)`` направления: чьи адреса и чья сессия смотрит на них."""
    by_slug = {SEED_TENANT_SLUG: tenants.a, NEIGHBOUR_TENANT_SLUG: tenants.b}
    of, other = direction.split("→")
    return by_slug[of], by_slug[other]


#: Тенант ГЛОБАЛЬНО первой живой воронки — тем же порядком, что у продукта, но
#: БЕЗ предиката тенанта: ровно ту воронку обе сессии читали бы при открытых
#: политиках ``app.pipeline``/``app.stage``. Контроль владельцем для сообщений узлов.
_FIRST_LIVE_PIPELINE: Final = (
    "select tenant_id from app.pipeline where archived_at is null order by position, id limit 1"
)


def _first_pipeline_owner(owner: psycopg.Connection[TupleRow], tenants: Tenants) -> str:
    """T* — слаг контура, чья воронка глобально первая по ``(position, id)``."""
    row = owner.execute(_FIRST_LIVE_PIPELINE).fetchone()
    if row is None:
        return "воронок нет"
    tenant = uuid.UUID(str(row[0]))
    names = {tenants.a: SEED_TENANT_SLUG, tenants.b: NEIGHBOUR_TENANT_SLUG}
    return names.get(tenant, f"чужой тенант {tenant}")


def _pending_of(view: ContourHealthView, key: str) -> int | None:
    for row in (*view.queues, *view.passes):
        if row.key == key:
            return row.pending
    raise AssertionError(f"в виде здоровья нет компонента {key!r}")


async def _health_view(database: Database, viewer: Viewer) -> ContourHealthView:
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        return await contour_health(uow, now=datetime.now(UTC), engine="unavailable")


async def _health_pair(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    own: Viewer,
    other: Viewer,
    direction: str,
) -> list[str]:
    """Девятая поверхность в одном направлении: число под чужой сессией — ЕЁ число.

    Неудачи СОБИРАЮТСЯ родом и направлением, а не поднимаются: узел утверждает
    оба направления одним сообщением. Общая предпосылка — у контура, о котором
    спрашивают, ненулевое ``pending``: без неё «у чужой сессии не сдвинулось»
    было бы равенством нуля нулю. Утечка — число чужой сессии не равно счёту ЕЁ
    доменных строк. Подмена источника ``pending`` контурным счётчиком (проба
    ``11-16``, форма ``11-10``) делает число суммой двух контуров. Контроль —
    своё число совпадает со счётом владельцем.
    """
    failures: list[str] = []
    own_number = _pending_of(await _health_view(database, own), HEALTH_COMPONENT)
    own_control = _count(owner, _WAITING_CALLS, own.tenant)
    if not own_number:
        failures.append(
            f"общая предпосылка {direction}: pending «{HEALTH_COMPONENT}» своей стороны ="
            f" {own_number!r} — сравнение с чужой сессией сравнивало бы нули"
        )
    other_number = _pending_of(await _health_view(database, other), HEALTH_COMPONENT)
    expected = _count(owner, _WAITING_CALLS, other.tenant)
    if other_number != expected:
        failures.append(
            f"утечка {direction}: чужая сессия видит pending «{HEALTH_COMPONENT}» ="
            f" {other_number}, а её звонков, ждущих расшифровки, {expected} (у своей стороны"
            f" {own_control}) — число пришло не из доменных данных спрашивающего (P11-05)"
        )
    if own_number != own_control:
        failures.append(
            f"контроль {direction}: вид своей стороны {own_number}, счёт владельцем {own_control}"
        )
    return failures


def test_the_run_covers_exactly_the_surfaces_of_the_gate() -> None:
    """Поверхностей в прогоне столько же, сколько в гейте, и это ТЕ ЖЕ имена; направлений — два.

    Параметризация, потерявшая элемент, молчит: восемь зелёных пар выглядят так
    же, как девять. Узел без базы, но идёт в МЕДЛЕННОЙ полосе вместе с модулем
    (``pytestmark``): быструю полосу стережёт гейт, у которого новый модуль-читатель
    краснеет сразу, а десятая поверхность без пары краснеет здесь. Направлений два
    с плана ``11-23``: потерянное направление молчало бы так же, как потерянная
    поверхность.
    """
    assert len(_SURFACE_PARAMS) == len(ISOLATION_SURFACES) == 9, (
        f"в прогоне {len(_SURFACE_PARAMS)} поверхностей, в списке гейта"
        f" {len(ISOLATION_SURFACES)}: закрытый список решения 4 — девять"
    )
    covered = set(SURFACE_READS) | {"health"}
    assert covered == set(ISOLATION_SURFACES), (
        f"у поверхностей гейта нет пары: {sorted(set(ISOLATION_SURFACES) - covered)};"
        f" пары без поверхности в гейте: {sorted(covered - set(ISOLATION_SURFACES))}"
    )
    assert len(_DIRECTIONS) == 2 and {tuple(direction.split("→")) for direction in _DIRECTIONS} == {
        (SEED_TENANT_SLUG, NEIGHBOUR_TENANT_SLUG),
        (NEIGHBOUR_TENANT_SLUG, SEED_TENANT_SLUG),
    }, f"направлений пары {_DIRECTIONS}: ждали два, туда и обратно"
    assert set(OWN_PREMISES) == {"ui", "reports"} <= set(ISOLATION_SURFACES), (
        f"свои предпосылки объявлены у {sorted(OWN_PREMISES)}: ждали доску (ui) и «Воронку»"
        " (reports)"
    )


@pytest.mark.parametrize("surface", _SURFACE_PARAMS)
async def test_each_of_the_surfaces_shows_its_own_tenant_and_nothing_to_the_neighbour(
    surface: str,
    two_tenants: Tenants,
    owner: psycopg.Connection[TupleRow],
    database: Database,
) -> None:
    """``TENANT-07`` поимённо, в ОБЕ стороны: предпосылки и утверждение на каждую поверхность.

    Всё — под ролью ПРИЛОЖЕНИЯ через продуктовый ``unit_of_work`` (контекст
    ``set_config(..., true)``, то есть ``SET LOCAL``); владелец только считает
    контрольные адреса. Срез ищется в :data:`SURFACE_READS` по имени из гейта, и
    поверхность без среза падает здесь ``KeyError``-ом, а не пропускается.

    Узел СНАЧАЛА собирает по обоим направлениям :data:`_DIRECTIONS` три проверки —
    общую предпосылку, свою предпосылку (у поверхностей :data:`OWN_PREMISES`) и
    утечку, — и только потом утверждает одним сообщением, которое называет КАЖДУЮ
    неудачу родом и направлением («утечка demo→neighbour», «своя предпосылка
    neighbour→demo»): упавшее первым не прячет второе, а исход пробы нельзя
    объяснить после факта. Сообщение несёт и T* — контур, чья воронка глобально
    первая по ``(position, id)``: ровно её читали бы обе сессии при открытых
    политиках воронки и стадий.
    """
    first = _first_pipeline_owner(owner, two_tenants)
    title = ISOLATION_SURFACES[surface].title
    failures: list[str] = []
    for direction in _DIRECTIONS:
        of, other = _sides(direction, two_tenants)
        own, foreign = _viewer(owner, of), _viewer(owner, other)
        if surface == "health":
            failures += await _health_pair(database, owner, own, foreign, direction)
            continue
        read = SURFACE_READS[surface]
        target = _target(owner, of=of, other=other)

        seen_by_own = await read(database, own, target) & target.owned
        if not seen_by_own:
            failures.append(
                f"общая предпосылка {direction}: своя сессия не отдала ни одного адреса своего"
                " контура — утверждение о чужой сессии было бы зелено у среза, которому нечего"
                " отдавать"
            )
        if surface in OWN_PREMISES:
            missing = OWN_PREMISES[surface][1](target, seen_by_own)
            if missing:
                failures.append(f"своя предпосылка {direction}: {'; '.join(missing)}")

        seen_by_other = await read(database, foreign, target) & target.owned
        if seen_by_other:
            failures.append(
                f"утечка {direction}: чужая сессия отдала {len(seen_by_other)} адресов контура"
                f" (своя видит {len(seen_by_own)}): {sorted(seen_by_other)[:6]}"
            )
    assert not failures, (
        f"поверхность «{title}», T* = {first}: " + " | ".join(failures) + ". Тенант в тексте"
        " запросов не назван — границу держит RLS, значит политика снята, обойдена или"
        " контекст не тот"
    )


async def test_the_neighbour_session_reads_its_own_board_and_its_own_funnel(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Предпосылка доски соседа: его сессия видит СВОЮ воронку, шесть стадий и все свои сделки.

    План ``11-23``, решение владельца ``D-11-26``. Число карточек сверяется со
    счётом ``app.deal`` соседа владельцем РАВЕНСТВОМ, а счёт — с материалом сделок
    соседа: равенство нулю нулю было бы предпосылкой о пустоте. Стадии доски и
    «Воронки» — те же адреса, что живая воронка соседа под владельцем.

    Под пробой открытых воронки и стадий узел красен ровно тогда, когда T* (контур
    глобально первой воронки) — демонстрационный: сессия соседа читает чужую.
    """
    first = _first_pipeline_owner(owner, two_tenants)
    neighbour = _viewer(owner, two_tenants.b)
    target = _target(owner, of=two_tenants.b, other=two_tenants.a)
    deals = _count(owner, "select count(*) from app.deal where tenant_id = %s", two_tenants.b)
    material = generator.neighbour_dataset(
        profile_named(ISOLATION_PROFILE), master_seed=TEST_MASTER_SEED
    )
    assert material is not None
    assert deals == len(generator.deal_material(material)) > 0, (
        f"у соседа сделок {deals} по счёту владельцем, материал объявил"
        f" {len(generator.deal_material(material))}: доска соседа не положена целиком (D-11-26)"
    )
    async with database.unit_of_work(neighbour.actor, visibility_scope="tenant") as uow:
        view = await board(uow, window=max(deals, 1))
        sliced = await funnel(uow)
    observed = {
        "воронка": None if view is None else str(view.pipeline_id),
        "стадии доски": frozenset()
        if view is None
        else frozenset(str(column.stage.id) for column in view.stages),
        "карточек": 0 if view is None else sum(len(column.items) for column in view.stages),
        "стадии «Воронки»": frozenset()
        if sliced is None
        else frozenset(str(row.stage.id) for row in sliced.rows),
    }
    expected = {
        "воронка": target.board_pipeline,
        "стадии доски": target.board_stages,
        "карточек": deals,
        "стадии «Воронки»": target.funnel,
    }
    assert len(target.board_stages) == len(DEFAULT_STAGE_NAMES), target.board_stages
    assert observed == expected, (
        f"T* = {first}. Сессия соседа видит доску {observed['воронка']} со стадиями"
        f" {len(observed['стадии доски'])} и карточками {observed['карточек']}, «Воронку» со"
        f" стадиями {len(observed['стадии «Воронки»'])}; его воронка {target.board_pipeline},"
        f" стадий {len(target.board_stages)}, сделок {deals}"
    )


# ---------------------------------------------------------------------------
# План 11-16, задача 3: похожие корпуса, одинаковые формулировки, удаление
# ---------------------------------------------------------------------------
#
# **Корпуса похожи — и это свойство НАБОРА, а не теста.** Оба контура профиля
# ``isolation`` строит один генератор с разными мастер-сидами, то есть из одних
# шаблонов. Замер плана ``11-16`` на свежем кластере: 9 фрагментов с ДОСЛОВНО
# одинаковым текстом, 34 общих предложения во фрагментах, пара клиентов с 22 общими
# предложениями, одно и то же юрлицо («Производственное объединение Северный
# Стандарт») у двух контуров при разных ИНН; у звонков 300 из 600 реплик
# совпадают с репликами соседа дословно. Материала в профиль поэтому не
# добавлялось: подсаживать нечего, а подсаженная строка не прошла бы нарезку.
#
# **Модели на боксе нет (``D-11-06``), и «ответ» здесь — то, что продукт
# контролирует БЕЗ генерации.** Когда ASK недоступен, ответ продукта на вопрос —
# обычный поиск (``ASK-08``, ``D-55``); когда доступен — модель отвечает по
# корпусу, который API отдаёт воркеру. Поэтому ответ контура — это совпадения ⌘K
# по тексту вопроса ПЛЮС корпус под адреса вопроса, оба под сессией контура.
# Ранжирование воркера (``retrieve_and_pack``) здесь не исполняется: тот же
# профиль на живом воркере снят планом ``11-17`` (узел
# ``test_the_premise_of_the_idle_band_the_two_contours_answer_differently``).

#: Предложение считается «формулировкой», если оно не короче этого: короче —
#: приветствия и подписи, они одинаковы у всех и вопросом не являются.
_WORDING_MIN: Final = 40

_SENTENCE: Final = re.compile(r"(?<=[.!?])\s+")

#: Голова производной формы продуктового запроса корпуса — с ТЕКСТОМ фрагмента.
#: ``where`` остаётся продуктовым буква в букву (:func:`corpus_query`).
_TEXT_HEAD: Final = "select s.id, s.tenant_id, s.text"


@dataclass(frozen=True, slots=True)
class Wording:
    """Одинаковая формулировка двух контуров и карточки-близнецы, где она лежит."""

    question: str
    twin_a: uuid.UUID
    twin_b: uuid.UUID
    shared: int


@dataclass(frozen=True, slots=True)
class Answer:
    """То, что контур отвечает на вопрос: ссылки-маркеры и тексты материала."""

    refs: frozenset[str]
    texts: tuple[str, ...]


def _sentences(text: str) -> set[str]:
    return {part.strip() for part in _SENTENCE.split(text) if len(part.strip()) >= _WORDING_MIN}


def _wordings(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> dict[uuid.UUID, set[str]]:
    """Формулировки переписки и заметок по карточкам — КОНТРОЛЬ владельцем.

    Только ``email`` и ``note``: их видит ⌘K (``interaction.fts``, ``note.fts``).
    Реплики звонка в поиск не попадают вовсе — тело взаимодействия звонка пусто.
    """
    found: dict[uuid.UUID, set[str]] = {}
    for subject, text in owner.execute(
        "select subject_id, text from public.content_span"
        " where tenant_id = %s and chunker_version = %s and record_class = 'observed'"
        "   and subject_id is not null and source_kind in ('email', 'note')",
        (tenant_id, ACTIVE_CHUNKER_VERSION),
    ).fetchall():
        found.setdefault(uuid.UUID(str(subject)), set()).update(_sentences(str(text)))
    return found


def _shared_wording(owner: psycopg.Connection[TupleRow], tenants: Tenants) -> Wording:
    """Пара карточек с наибольшим числом общих формулировок и самая длинная из них."""
    left, right = _wordings(owner, tenants.a), _wordings(owner, tenants.b)
    shared, twin_a, twin_b = max(
        (len(left[a] & right[b]), a, b) for a in sorted(left) for b in sorted(right)
    )
    assert shared > 0, (
        "в двух контурах профиля isolation нет ни одной одинаковой формулировки: корпуса не"
        " похожи, и узел «ответы разные» отличал бы разные тексты, а не изоляцию. Материал"
        " добавляется в ПРОФИЛЬ продуктовой цепочкой, а не вставкой"
    )
    question = max(sorted(left[twin_a] & right[twin_b]), key=len)
    return Wording(question=question, twin_a=twin_a, twin_b=twin_b, shared=shared)


async def _answer(
    database: Database, viewer: Viewer, *, question: str, addresses: tuple[uuid.UUID, ...]
) -> Answer:
    """Ответ контура продуктовыми запросами под его сессией: ⌘K и корпус адресов."""
    refs: set[str] = set()
    texts: list[str] = []
    async with database.unit_of_work(viewer.actor, visibility_scope="tenant") as uow:
        page = await history_search.search_history(
            uow, query=question, limit=history_search.MAX_LIMIT
        )
        for item in page.items:
            texts.append(f"{item.client_name} · {item.snippet}")
            if item.span_id is not None:
                refs.add(str(item.span_id))
        cursor = await uow.execute(
            corpus_query(_TEXT_HEAD),
            {
                "client_ids": [str(address) for address in addresses],
                "chunker_version": ACTIVE_CHUNKER_VERSION,
            },
        )
        for span, _tenant, text in await cursor.fetchall():
            refs.add(str(span))
            texts.append(str(text))
    return Answer(refs=frozenset(refs), texts=tuple(sorted(texts)))


def _tenants_of(owner: psycopg.Connection[TupleRow], refs: frozenset[str]) -> set[uuid.UUID]:
    rows = owner.execute(
        "select distinct tenant_id from public.content_span where id::text = any(%s)",
        (sorted(refs),),
    ).fetchall()
    return {uuid.UUID(str(row[0])) for row in rows}


async def test_the_same_question_in_two_contours_with_the_same_wording_gets_different_answers(
    two_tenants: Tenants, owner: psycopg.Connection[TupleRow], database: Database
) -> None:
    """Критерий 2 дословно: ответы РАЗНЫЕ — и узел падает, если они совпали.

    **Вопрос один и тот же ЦЕЛИКОМ: тот же текст и тот же список адресов.** Текст —
    формулировка, которая дословно есть у карточек-близнецов обоих контуров.
    Адреса — обе карточки-близнеца, одним списком в обеих сессиях. Без второго
    половина узла мерила бы разницу адресов, а не изоляцию: корпус адресуется
    ``subject_id``, и со снятой политикой каждый контур по-прежнему видел бы
    только своего близнеца — по адресу, а не по политике. Адрес чужой карточки,
    доехавший до корпуса (ссылкой, подбором, старой вкладкой), — ровно та утечка,
    которую ловит узел.

    Сравниваются И тексты, И наборы ссылок. Тексты могут разойтись случайно,
    а совпавшая ссылка — это адрес фрагмента чужого контура в ответе, утечка даже
    при разных текстах. Поэтому ссылки проверяются первыми и строже: каждая
    принадлежит СВОЕМУ контуру.
    """
    wording = _shared_wording(owner, two_tenants)
    addresses = (wording.twin_a, wording.twin_b)
    own, neighbour = _viewer(owner, two_tenants.a), _viewer(owner, two_tenants.b)

    answer_a = await _answer(database, own, question=wording.question, addresses=addresses)
    answer_b = await _answer(database, neighbour, question=wording.question, addresses=addresses)

    for name, answer in (("demo", answer_a), ("neighbour", answer_b)):
        assert answer.refs and answer.texts, (
            f"ответ контура {name} пуст ({len(answer.refs)} ссылок, {len(answer.texts)} текстов):"
            " два пустых ответа «различаются» ничем и прошли бы проверку"
        )
        assert any(wording.question in text for text in answer.texts), (
            f"ответ контура {name} не содержит общей формулировки {wording.question!r}:"
            " вопрос не нашёл одинаковых слов, и узел сравнивал бы непохожее"
        )

    shared_refs = sorted(answer_a.refs & answer_b.refs)
    assert not shared_refs, (
        f"в ответах двух контуров {len(shared_refs)} общих ссылок: {shared_refs[:5]}. Адрес"
        " фрагмента чужого контура в ответе — утечка, даже если текст ответа отличается"
    )
    assert _tenants_of(owner, answer_a.refs) == {two_tenants.a}, (
        "ответ демонстрационного контура ссылается на фрагменты чужого"
    )
    assert _tenants_of(owner, answer_b.refs) == {two_tenants.b}, (
        "ответ соседа ссылается на фрагменты демонстрационного контура"
    )
    assert answer_a.texts != answer_b.texts, (
        f"два контура ответили на {wording.question!r} одним и тем же текстом: ответы совпали"
    )


@dataclass(frozen=True, slots=True)
class Erasable:
    """Запись звонка демонстрационного контура и то, что с ней живёт в индексе."""

    call_uuid: uuid.UUID
    client_id: uuid.UUID
    interaction_id: uuid.UUID
    spans: frozenset[str]
    texts: tuple[str, ...]
    shared_with_neighbour: tuple[str, ...]


def _erasable_call(owner: psycopg.Connection[TupleRow], tenants: Tenants) -> Erasable:
    """Расшифрованный звонок с наибольшим числом реплик, ДОСЛОВНО совпавших с соседом.

    Совпавшая реплика — несущее условие: её строка кэша у соседа имеет ТОТ ЖЕ
    ключ (хэш текста), и удаление в одном контуре обязано не тронуть другой.
    """
    neighbour_texts = {
        str(row[0])
        for row in owner.execute(
            "select text from public.content_span where tenant_id = %s", (tenants.b,)
        ).fetchall()
    }
    best: Erasable | None = None
    for call_uuid, client_id, interaction_id in owner.execute(
        "select id, client_id, interaction_id from app.call"
        " where tenant_id = %s and transcript_state = 'done' and interaction_id is not null"
        " order by id",
        (tenants.a,),
    ).fetchall():
        spans = owner.execute(
            "select id, text from public.content_span"
            " where tenant_id = %s and source_kind = 'call' and source_id = %s",
            (tenants.a, interaction_id),
        ).fetchall()
        texts = tuple(sorted({str(row[1]) for row in spans}))
        shared = tuple(text for text in texts if text in neighbour_texts)
        candidate = Erasable(
            call_uuid=uuid.UUID(str(call_uuid)),
            client_id=uuid.UUID(str(client_id)),
            interaction_id=uuid.UUID(str(interaction_id)),
            spans=frozenset(str(row[0]) for row in spans),
            texts=texts,
            shared_with_neighbour=shared,
        )
        if candidate.spans and (best is None or len(shared) > len(best.shared_with_neighbour)):
            best = candidate
    assert best is not None and best.shared_with_neighbour, (
        "у демонстрационного контура нет расшифрованного звонка с репликой, дословно"
        " совпавшей с соседом: удаление нечем проверить на одинаковом ключе кэша"
    )
    return best


async def _warm_cache(database: Database, tenant_id: uuid.UUID, texts: tuple[str, ...]) -> None:
    """Строки ``app.embed_cache`` по текстам — форма ``test_recording_retention.warm_the_cache``.

    Наполняет узел, а не воркер, и это объявлено там же: модель живёт в процессе
    воркера (``D-16``). Предмет сохраняется: ключ строки — ХЭШ ТЕКСТА, и вектор
    удалению безразличен. Пишется ролью приложения под тенантом строки.
    """
    vector = [0.0] * CACHE_DIM
    async with _ingest_uow(database, tenant_id) as uow:
        for text in texts:
            await uow.execute(
                "insert into app.embed_cache (tenant_id, text_sha256, model_version, dim, vec)"
                " values (%s, %s, %s, %s, %s) on conflict do nothing",
                (str(tenant_id), text_digest(text), CACHE_MODEL_VERSION, CACHE_DIM, vector),
            )


async def _cache_rows_for(database: Database, tenant_id: uuid.UUID, texts: tuple[str, ...]) -> int:
    """Строки кэша ПОД СЕССИЕЙ тенанта с ключами этих текстов."""
    async with _ingest_uow(database, tenant_id) as uow:
        cursor = await uow.execute(
            "select count(*) from app.embed_cache where text_sha256 = any(%s)",
            ([text_digest(text) for text in texts],),
        )
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


def _owned_cache_rows(
    owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, texts: tuple[str, ...]
) -> int:
    """Строки кэша тенанта с ключами этих текстов — КОНТРОЛЬ владельцем, мимо RLS."""
    return _count(
        owner,
        "select count(*) from app.embed_cache where tenant_id = %s and text_sha256 = any(%s)",
        tenant_id,
        [text_digest(text) for text in texts],
    )


def _neighbour_state(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> tuple[int, ...]:
    """Счёт соседа ДО и ПОСЛЕ — КОНТРОЛЬ владельцем, шесть чисел."""
    return tuple(
        _count(owner, sql, tenant_id)
        for sql in (
            "select count(*) from public.content_span where tenant_id = %s",
            "select count(*) from app.embed_cache where tenant_id = %s",
            "select coalesce(sum(epoch), 0) from app.index_state where tenant_id = %s",
            "select count(*) from app.call_transcript where tenant_id = %s",
            "select count(*) from app.call_reply where tenant_id = %s",
            "select count(*) from app.call where tenant_id = %s"
            " and transcript_state = 'recording_deleted'",
        )
    )


def _epoch(owner: psycopg.Connection[TupleRow], tenant_id: uuid.UUID, client: uuid.UUID) -> int:
    return _count(
        owner,
        "select coalesce(sum(epoch), 0) from app.index_state"
        " where tenant_id = %s and scope_kind = 'client' and scope_id = %s",
        tenant_id,
        client,
    )


async def test_erasing_a_record_reaches_the_index_and_the_cache_and_not_the_neighbour(
    two_tenants: Tenants,
    owner: psycopg.Connection[TupleRow],
    database: Database,
    tmp_path: Path,
) -> None:
    """Удаление записи доходит до индекса и кэша — и ТОЛЬКО своего контура.

    Продуктовый путь удаления записи в дереве один: срок хранения записи звонка
    (``app/telephony/retention.py::erase_recording``, 152-ФЗ) — кэш, фрагменты,
    реплики, версии, ``epoch`` индекса одной транзакцией. Карточку продукт не
    удаляет, а архивирует (``client.delete``), и её индекс обязан ЖИТЬ: архив
    обратим компенсацией.

    Четыре пункта плана, каждый своим утверждением: (а) кэш эмбеддингов не держит
    строк по текстам удалённых реплик; (б) корпус ASK контура их не отдаёт, а
    ``epoch`` store карточки поднят; (в) поиск ⌘K ни одной из них не называет;
    (г) у соседа не изменилось ничего — шесть чисел до и после, и строки кэша с
    ТЕМ ЖЕ ключом (дословно одинаковые реплики) на месте. Пункт (г) — несущий:
    запрос удаления кэша (``_CACHE_SQL``) тенанта в тексте не называет, и чужую
    строку с тем же хэшем от удаления отделяет одна политика ``app.embed_cache``.

    **Пункт (в) на этой записи вакуумен, и это замер, а не допущение:** ⌘K ищет
    по ``interaction.fts`` и ``note.fts``, а взаимодействие звонка пишется с
    пустым телом. Реплики звонка поиск не находил и ДО удаления — предпосылка
    ниже это утверждает, чтобы день, когда поиск научится искать по звонкам,
    покраснел здесь и потребовал настоящей проверки (``D-11-24``).
    """
    a, b = two_tenants.a, two_tenants.b
    record = _erasable_call(owner, two_tenants)
    await _warm_cache(database, a, record.texts)
    await _warm_cache(database, b, record.shared_with_neighbour)
    question = max(record.texts, key=len).split(" · ", 1)[-1]
    own = _viewer(owner, a)

    async def corpus_of_the_card() -> set[str]:
        async with database.unit_of_work(own.actor, visibility_scope="tenant") as uow:
            cursor = await uow.execute(
                corpus_query(),
                {"client_ids": [str(record.client_id)], "chunker_version": ACTIVE_CHUNKER_VERSION},
            )
            return {str(row[0]) for row in await cursor.fetchall()}

    async def search_hits() -> set[str]:
        async with database.unit_of_work(own.actor, visibility_scope="tenant") as uow:
            page = await history_search.search_history(
                uow, query=question, limit=history_search.MAX_LIMIT
            )
        return {str(item.span_id) for item in page.items if item.span_id is not None} | {
            str(item.source_id) for item in page.items
        }

    erased_keys = record.texts
    own_rows = _owned_cache_rows(owner, a, erased_keys)
    assert own_rows == len(erased_keys), (
        f"предпосылка (а): строк кэша по текстам реплик у контура {own_rows} из"
        f" {len(erased_keys)} — удалять было бы нечего"
    )
    assert record.spans <= await corpus_of_the_card(), (
        "предпосылка (б): корпус ASK карточки не отдаёт реплик звонка — удалять нечего"
    )
    assert not (await search_hits()) & (record.spans | {str(record.interaction_id)}), (
        "поиск ⌘K нашёл реплику звонка ДО удаления: пункт (в) перестал быть вакуумным —"
        " проверьте, что удаление доходит и до поиска, и снимите D-11-24"
    )
    shared_before = _owned_cache_rows(owner, b, record.shared_with_neighbour)
    assert shared_before == len(record.shared_with_neighbour), (
        "предпосылка (г): у соседа нет строки кэша с тем же ключом — одинаковый ключ не"
        " проверялся бы"
    )
    neighbour_before = _neighbour_state(owner, b)
    epoch_before = _epoch(owner, a, record.client_id)

    async with _ingest_uow(database, a) as uow:
        erased = await erase_recording(
            uow, FileDocumentStore(tmp_path), call_uuid=record.call_uuid, now=None
        )
    assert erased is not None and not erased.already_deleted, erased

    assert await _cache_rows_for(database, a, erased_keys) == 0, (
        "(а) после удаления в кэше эмбеддингов остались строки по текстам удалённых реплик:"
        " производное от разговора пережило сам разговор"
    )
    assert _owned_cache_rows(owner, a, erased_keys) == 0, (
        "(а) сессия контура строк кэша не видит, а владелец их находит: удаление не дошло,"
        " и пустой ответ прикладной роли означал бы видимость, а не отсутствие"
    )
    left_in_corpus = sorted(record.spans & await corpus_of_the_card())
    assert not left_in_corpus, (
        f"(б) корпус ASK карточки по-прежнему отдаёт {len(left_in_corpus)} удалённых реплик"
    )
    assert _epoch(owner, a, record.client_id) > epoch_before, (
        "(б) epoch store карточки не поднят: собранный store продолжил бы находить запись"
    )
    assert not (await search_hits()) & (record.spans | {str(record.interaction_id)}), (
        "(в) поиск ⌘K называет удалённую запись"
    )
    assert _neighbour_state(owner, b) == neighbour_before, (
        f"(г) у соседа изменились числа: было {neighbour_before},"
        f" стало {_neighbour_state(owner, b)}"
    )
    shared_after = _owned_cache_rows(owner, b, record.shared_with_neighbour)
    assert shared_after == shared_before, (
        f"(г) удаление в демонстрационном контуре сняло у соседа {shared_before - shared_after}"
        " строк кэша с тем же ключом: запрос удаления тенанта не называет, и чужую строку"
        " отделяла одна политика app.embed_cache"
    )


#: Символы движка, которыми включается семантический кэш ОТВЕТОВ
#: (``service/cache.py`` движка: ``SemanticCache``, ``make_cache``).
ENGINE_ANSWER_CACHE: Final = ("service.cache", "SemanticCache", "make_cache")


def test_the_answer_cache_point_of_the_criterion_has_no_object_in_the_product() -> None:
    """Пункт «удаление доходит до кэша ответов» — НАХОДКА ``D-11-23``, а не зелёный узел.

    Кэша ответов в продукте нет, и это запрет, а не пропуск (``TENANT-03``,
    ``test_the_answer_cache_stays_off_with_two_tenants`` выше). Узел закрепляет
    адресом и числом, ГДЕ его нет: путь ASK живёт в воркере, движок там
    подключён ровно девятью символами одного модуля (``engine_contract.py``), и
    ни один файл воркера не называет кэш ответов движка. Значит вопрос, заданный
    до удаления, «попасть в семантический кэш» не может — и инвалидацию проверить
    не на чем. Цена включения названа в ``deferred-items.md``: у
    ``SemanticCache`` движка есть только ``get``/``put`` и вытеснение по размеру
    (512), удаления по фрагменту нет. Критерий 2 по этому пункту ОСТАЁТСЯ
    ОТКРЫТЫМ до решения владельца.
    """
    worker = REPO / "worker" / "src" / "corecrm_worker"
    sources = {path.name: path.read_text(encoding="utf-8") for path in sorted(worker.glob("*.py"))}
    assert "engine_contract.py" in sources, f"воркер переехал: {sorted(sources)}"
    named = sorted(
        f"{name}: {symbol}"
        for name, text in sources.items()
        for symbol in ENGINE_ANSWER_CACHE
        if symbol in text
    )
    assert not named, (
        f"воркер называет кэш ответов движка: {named}. Пункт критерия 2 получил предмет —"
        " удаление записи обязано до него дойти, а D-11-23 закрывается узлом инвалидации"
    )
    imports = [
        line
        for line in sources["engine_contract.py"].splitlines()
        if line.startswith("from service")
    ]
    assert len(imports) == 9, f"движок подключён {len(imports)} символами, а не девятью: {imports}"
