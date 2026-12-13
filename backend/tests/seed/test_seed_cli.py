"""DATA-01: одна команда создаёт осмысленный контур, и делает это не в аудите.

Три свойства проверяются здесь, и ни одно из них не выводится из чтения кода:

1. **``corecrm seed --profile small`` создаёт клиентов, лица, переписку и
   документы** — на настоящем PostgreSQL, тем же путём, которым это делает
   администратор.
2. **В пакете ``corecrm.seed`` нет ни системных часов, ни ``uuid4``** — это
   AST-скан, а не договорённость: генератор, взявший ``datetime.now()``, ломает
   DATA-02 тише всего, потому что данные «те же на вид» (Pitfall 3).
3. **Загрузка не оставляет ни одной строки в ``audit.change_log``** — сид не
   является действием пользователя, у него нет актора, и его место в данных
   (Pitfall 4).

Плюс два свойства безопасности: триггеры возвращаются на место при аварии
(``T-01-10-03``) и прикладная роль загрузить сид не может (``T-01-10-02``).
"""

from __future__ import annotations

import ast
import os
import uuid
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Final

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.pool import psycopg_dsn
from corecrm.adapters.db.uow import Database
from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES
from corecrm.app.tenants import deletion
from corecrm.cli import main
from corecrm.domain.ru_identifiers import validate_inn, validate_kpp, validate_ogrn
from corecrm.seed import loader
from corecrm.seed.generator import (
    EMAIL_DOMAIN,
    Dataset,
    build,
    dataset_digest,
    deal_material,
    neighbour_dataset,
)
from corecrm.seed.profiles import (
    DEPTH_DAYS,
    NEIGHBOUR_EMAIL_DOMAIN,
    NEIGHBOUR_TENANT_SLUG,
    SEED_TENANT_SLUG,
    profile_named,
)
from corecrm.settings import get_settings

# Фикстура DSN прикладной роли живёт в тестах входа. Импортируется под другим
# именем, потому что параметр теста, совпадающий с импортом, — это переопределение
# имени, и ruff справедливо на него краснеет.
from tests.integration.test_auth import app_role_url as _app_role_url
from tests.seed_identity_support import (
    DEMO_TENANT_ID,
    NEIGHBOUR_DEMO_TENANT_ID,
    TEST_MASTER_SEED,
    TEST_NEIGHBOUR_TENANT_ID,
    TEST_TENANT_ID,
    small_test_dataset,
    wipe_seed_tenant,
)

app_role_url = _app_role_url

SEED_PACKAGE = Path(loader.__file__).parent


@cache
def small_dataset() -> Dataset:
    """Малый набор, построенный ОДИН раз на весь прогон.

    Три модуля тестов сида смотрят на один и тот же набор, и строить его каждому
    заново значило бы платить секундами быстрого прогона за данные, которые
    детерминированы по построению. Набор неизменяем (все строки — frozen
    dataclass), поэтому разделять его безопасно; тесты, которым нужен ИСПОРЧЕННЫЙ
    набор, строят свой явно.
    """
    return build(profile=profile_named("small"))


@cache
def small_digest() -> str:
    """Дайджест малого набора, посчитанный один раз.

    Сериализация двух с половиной тысяч строк стоит около двух десятых секунды,
    и три теста, считающие её заново, — это заметная доля бюджета быстрого
    прогона, отданная за одно и то же число.
    """
    return dataset_digest(small_dataset())


#: Точки во времени и в случайности, запрещённые в пакете сида поимённо.
#: Список закрытый: каждая запись — способ, которым воспроизводимость исчезает
#: молча, а не класс конструкций «на всякий случай».
BANNED_PATHS = frozenset(
    {
        "datetime.now",
        "datetime.utcnow",
        "date.today",
        "time.time",
        "time.monotonic",
        "time.perf_counter",
        "uuid.uuid1",
        "uuid.uuid3",
        "uuid.uuid4",
    }
)

#: Имена, ввезённые в модуль напрямую: ``from uuid import uuid4`` делает вызов
#: неотличимым от любого другого, и запрет по точечному пути его не поймал бы.
BANNED_FROM_IMPORTS = frozenset(
    {
        ("uuid", "uuid1"),
        ("uuid", "uuid3"),
        ("uuid", "uuid4"),
        ("time", "time"),
        ("time", "monotonic"),
        ("time", "perf_counter"),
    }
)

#: Единственное разрешённое обращение к ``random``: явно сидированный экземпляр.
#: Модульные функции ``random`` работают от общего состояния процесса — то есть
#: от порядка вызовов, ровно от того, от чего производный сид и уводит.
ALLOWED_RANDOM_ATTR = "Random"

#: Провайдеры времени Faker. **Все запрещены, и это найдено измерением, а не
#: осторожностью.** ``Faker.date()`` берёт верхнюю границу диапазона из
#: системных часов: два прогона с интервалом в минуту дают разные значения при
#: одном сиде, потому что меняется сам диапазон, из которого берётся число.
#: Pitfall 3 приезжает не только через наш ``datetime.now()``, но и через
#: библиотеку — а туда AST-скан заглянуть не может.
#:
#: Запрет наложен на ИМЯ метода при любом получателе, а не на «вызовы у
#: переменной ``fake``». Умное правило («это Faker, а это datetime») отличало бы
#: ``fake.date()`` от ``moment.date()`` — и перестало бы работать в первый же
#: день, когда экземпляр назовут иначе. Цена тупого правила — одна строка в
#: ``noise.py``, где ``.date().isoformat()`` заменён на ``strftime``.
FAKER_CLOCK_PROVIDERS = frozenset(
    {
        "date",
        "date_between",
        "date_between_dates",
        "date_object",
        "date_of_birth",
        "date_this_century",
        "date_this_decade",
        "date_this_month",
        "date_this_year",
        "date_time",
        "date_time_ad",
        "date_time_between",
        "date_time_between_dates",
        "date_time_this_century",
        "date_time_this_decade",
        "date_time_this_month",
        "date_time_this_year",
        "future_date",
        "future_datetime",
        "iso8601",
        "past_date",
        "past_datetime",
        "time_object",
        "time_series",
        "unix_time",
    }
)


def _dotted(node: ast.AST) -> str | None:
    """Точечный путь выражения ``a.b.c``. ``None``, если корень не имя."""
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name) or not parts:
        return None
    parts.append(current.id)
    return ".".join(reversed(parts))


def scan_for_nondeterminism(root: Path) -> list[str]:
    """Найти в дереве обращения к часам, ``uuid4`` и несидированному ``random``."""
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                dotted = _dotted(node)
                if dotted is None:
                    continue
                if dotted in BANNED_PATHS:
                    offenders.append(f"{path.name}:{node.lineno}: {dotted}")
                elif dotted.startswith("random.") and node.attr != ALLOWED_RANDOM_ATTR:
                    offenders.append(f"{path.name}:{node.lineno}: {dotted}")
                elif node.attr in FAKER_CLOCK_PROVIDERS:
                    offenders.append(f"{path.name}:{node.lineno}: {dotted} (часы Faker)")
            elif isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if (node.module, alias.name) in BANNED_FROM_IMPORTS:
                        offenders.append(
                            f"{path.name}:{node.lineno}: from {node.module} import {alias.name}"
                        )
                    if node.module == "random" and alias.name != ALLOWED_RANDOM_ATTR:
                        offenders.append(
                            f"{path.name}:{node.lineno}: from random import {alias.name}"
                        )
    return offenders


# ---------------------------------------------------------------------------
# Свойства генератора: часов нет, идентификаторы производны, реквизиты валидны
# ---------------------------------------------------------------------------


def test_no_wallclock_or_uuid4_in_generator() -> None:
    """AST-скан пакета ``corecrm.seed``: часов и ``uuid4`` в нём нет.

    Строка карты валидации DATA-02 держится на том, что «год назад» отсчитывается
    от записанного в манифест ``reference_now``, а не от системных часов. Правило,
    проверяемое глазами, доживает до первого удобного случая.
    """
    offenders = scan_for_nondeterminism(SEED_PACKAGE)
    assert offenders == [], "недетерминизм в пакете сида:\n  " + "\n  ".join(offenders)


def test_the_wallclock_scanner_actually_catches(tmp_path: Path) -> None:
    """Канарейка. Без неё «чисто» неотличимо от «сканер ничего не смотрит»."""
    (tmp_path / "probe.py").write_text(
        "import uuid\nfrom datetime import datetime\nfrom uuid import uuid4\nimport random\n"
        "A = datetime.now()\nB = uuid.uuid4()\nC = uuid4()\nD = random.choice([1])\n"
        "E = fake.date(pattern='%d.%m.%Y')\nF = generator.past_datetime()\n",
        encoding="utf-8",
    )
    offenders = scan_for_nondeterminism(tmp_path)
    joined = " ".join(offenders)
    assert "datetime.now" in joined, offenders
    assert "uuid.uuid4" in joined, offenders
    assert "from uuid import uuid4" in joined, offenders
    assert "random.choice" in joined, offenders
    # Половина канарейки, ради которой правило и появилось: провайдер времени
    # Faker выглядит безобидно и не содержит ни одного запрещённого имени модуля.
    assert "часы Faker" in joined, offenders


def test_seed_for_does_not_depend_on_call_order() -> None:
    """Производный сид: то же значение независимо от того, что считали до."""
    from corecrm.seed.rng import id_for, seed_for

    direct = seed_for("client", "client-0007")
    for filler in range(50):
        seed_for("client", f"client-{filler:04d}")
        seed_for("contact", f"contact-{filler}")
    assert seed_for("client", "client-0007") == direct
    assert id_for("client", "client-0007") == id_for("client", "client-0007")
    assert seed_for("client", "client-0007") != seed_for("contact", "client-0007")


def test_every_generated_tax_id_passes_domain_validation() -> None:
    """Все ИНН, КПП и ОГРН набора проходят проверки ``domain.ru_identifiers``.

    Утверждение по ВСЕМУ набору, а не по выборке: сид, часть значений которого не
    проходит собственную валидацию, загрузится и покажет карточку, у которой
    реквизиты «не подходят», — и это выяснится в фазе 15.
    """
    dataset = small_dataset()
    bad = [
        (client.short_name, client.inn, client.kpp, client.ogrn)
        for client in dataset.clients
        if not (
            validate_inn(client.inn) and validate_kpp(client.kpp) and validate_ogrn(client.ogrn)
        )
    ]
    assert bad == [], f"реквизиты не проходят валидацию: {bad}"
    assert len({client.inn for client in dataset.clients}) == len(dataset.clients)


def test_history_spans_three_years_and_both_record_classes_exist() -> None:
    """Глубина D-03 и оба класса записи CLIENT-04 — свойства набора, не загрузки."""
    dataset = small_dataset()
    ages = [(dataset.reference_now - event.occurred_at).days for event in dataset.history_events]
    assert max(ages) >= DEPTH_DAYS - 60, f"глубина набора всего {max(ages)} дней"
    assert min(ages) >= 0, "в наборе есть события из будущего"
    assert {event.record_class for event in dataset.history_events} == {"observed", "derived"}


def test_the_test_identity_is_not_the_demo_contour() -> None:
    """Критерий 17 (``D-11-49``): набор, который узлы кладут в БАЗУ, — не демо-контур.

    Узел в памяти, без базы, поэтому стоит в быстрой полосе. Четыре утверждения,
    и ни одно не следует из другого:

    * ``DEMO_TENANT_ID`` модуля поддержки — тот же тенант, что строит генератор
      по умолчанию. Выражение там продуктовое, и узел держит его тождество с
      генератором: разойдись они — сторож ``12-03`` стерёг бы не тот контур;
    * тенант тестового набора — НЕ демо;
    * ни один идентификатор клиента и учётки не совпал с демо-шным: смена
      мастер-сида меняет ВСЕ идентификаторы, а не только тенант (смена слага
      оставила бы ``client.id`` прежними — довод выбора, ``12-RESEARCH.md``);
    * слаг остался ``demo`` — на базе, где демо уже лежит, загрузка тестового
      набора упирается в глобальную уникальность ``app.tenant.slug`` и
      откатывается целиком. Это и есть «отказ закрытый», и узел держит, что на
      нём стоят.
    """
    test_set = small_test_dataset()
    demo = small_dataset()
    assert demo.tenant.id == DEMO_TENANT_ID, (
        f"генератор по умолчанию кладёт тенант {demo.tenant.id}, а модуль поддержки"
        f" считает демо {DEMO_TENANT_ID}: выражения разошлись"
    )
    assert test_set.tenant.id != DEMO_TENANT_ID, (
        f"тестовый набор лёг бы под идентификатором демо-контура {DEMO_TENANT_ID} —"
        " уборка узла сняла бы демо (D-11-49)"
    )
    shared_clients = {row.id for row in test_set.clients} & {row.id for row in demo.clients}
    shared_users = {row.id for row in test_set.users} & {row.id for row in demo.users}
    assert not shared_clients and not shared_users, (
        f"общие с демо идентификаторы: клиентов {len(shared_clients)}, учёток"
        f" {len(shared_users)} — тестовый мастер-сид сменил не всё"
    )
    assert test_set.tenant.slug == SEED_TENANT_SLUG, test_set.tenant.slug


def test_the_derived_tenants_are_the_ones_the_generator_lays() -> None:
    """Выведенные идентификаторы модуля поддержки — те, что кладёт генератор.

    Уборка узлов, у которых загрузка стоит ВНУТРИ ``try``
    (``test_tenant_provisioning``, ``test_tenant_isolation_seed``), снимает
    контуры по ``TEST_TENANT_ID``/``TEST_NEIGHBOUR_TENANT_ID``, а не по слагу:
    слаг у тестового набора тот же, что у демо, и на базе с демо уборка по слагу
    сняла бы настоящий контур (проба плана ``12-02``: 20 клиентов демо → 0).
    Разойдись выведенное с генератором — уборка тихо ничего бы не находила.
    Сосед демо сверяется тем же узлом: его идентификатор стережёт ``12-03``.
    """
    isolation = profile_named("isolation")
    test_neighbour = neighbour_dataset(isolation, master_seed=TEST_MASTER_SEED)
    demo_neighbour = neighbour_dataset(isolation)
    assert test_neighbour is not None and demo_neighbour is not None
    assert (small_test_dataset().tenant.id, test_neighbour.tenant.id) == (
        TEST_TENANT_ID,
        TEST_NEIGHBOUR_TENANT_ID,
    )
    assert demo_neighbour.tenant.id == NEIGHBOUR_DEMO_TENANT_ID
    assert NEIGHBOUR_DEMO_TENANT_ID not in {TEST_TENANT_ID, TEST_NEIGHBOUR_TENANT_ID}


# ---------------------------------------------------------------------------
# Живая БД
# ---------------------------------------------------------------------------


#: Уборка контура сида — ПСЕВДОНИМ. Тело переехало в
#: ``tests/seed_identity_support.py::wipe_seed_tenant`` (план ``12-02``, критерий 17):
#: потребителей полтора десятка модулей, и дом у уборки один. Имя здесь оставлено,
#: чтобы импортёры ``from tests.seed.test_seed_cli import _wipe_seed_tenant`` не
#: ломались.
_wipe_seed_tenant = wipe_seed_tenant


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им тест СМОТРИТ, а не грузит."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def seeded(migrated_db: str, tmp_path: Path) -> Iterator[uuid.UUID]:
    """Малый профиль, загруженный настоящей командой. Убирается за собой."""
    code = main(
        [
            "--database-url",
            migrated_db,
            "seed",
            "--profile",
            "small",
            "--master-seed",
            str(TEST_MASTER_SEED),
            "--out-manifest",
            str(tmp_path / "anchors.small.json"),
        ]
    )
    assert code == 0
    tenant_id = small_test_dataset().tenant.id
    yield tenant_id
    _wipe_seed_tenant(migrated_db, tenant_id)


def _count(conn: psycopg.Connection[TupleRow], sql: str, *params: object) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.slow
@pytest.mark.db
def test_small_profile_creates_expected_shape(
    seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Строка DATA-01: клиенты, лица, переписка и документы созданы, код возврата 0."""
    tenant = seeded
    clients = _count(owner, "select count(*) from public.client where tenant_id = %s", tenant)
    contacts = _count(owner, "select count(*) from public.contact where tenant_id = %s", tenant)
    letters = _count(
        owner,
        "select count(*) from public.interaction where tenant_id = %s and channel = 'email'",
        tenant,
    )
    docs = _count(
        owner,
        "select count(*) from public.interaction where tenant_id = %s and channel = 'document'",
        tenant,
    )
    spans_with_page = _count(
        owner,
        "select count(*) from public.content_span where tenant_id = %s and page is not null",
        tenant,
    )
    identities = _count(owner, "select count(*) from public.identity where tenant_id = %s", tenant)
    people = _count(owner, "select count(*) from app.app_user where tenant_id = %s", tenant)

    assert clients == profile_named("small").clients
    assert contacts >= clients * profile_named("small").contacts_min
    assert letters > 0 and docs > 0
    assert spans_with_page > 0, "у документов нет фрагментов с номером страницы"
    assert identities >= contacts
    # админ + руководитель + менеджеры + служебная учётка агента
    assert people == profile_named("small").managers + 3


@pytest.mark.slow
@pytest.mark.db
def test_the_feed_carries_both_record_classes(
    seeded: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """CLIENT-04: в ленте сида присутствуют и ``observed``, и ``derived``."""
    distinct = _count(
        owner,
        "select count(distinct record_class) from public.history_event where tenant_id = %s",
        seeded,
    )
    assert distinct == 2
    derived_author = owner.execute(
        "select u.email from public.history_event h"
        "  join app.app_user u on u.id = h.actor_id"
        " where h.tenant_id = %s and h.record_class = 'derived' limit 1",
        (seeded,),
    ).fetchone()
    assert derived_author is not None
    # Вывод модели не приписывается человеку: у заметки класса derived автор —
    # служебная учётка агента. Иначе класс записи перестал бы что-либо значить.
    assert derived_author[0].startswith("agent@")


#: Команды, которые сид заводит в журнал действий, — ОДНО закрытое множество на оба
#: контура профиля. ``agent.policy_set`` появляется только при СНЯТОМ shadow: при
#: поднятом агентских переносов нет, и открывать порог незачем (объявленная
#: заглушка ``cli.DEAL_AGENT_MOVES_ARE_NOT_SEEDED``). ``pipeline.create`` — с плана
#: ``11-07``: строку воронки проход ``pipeline init`` кладёт командой, а не вставкой.
SEED_COMMANDS: Final = frozenset(
    {
        "pipeline.create",
        "stage.create",
        "deal.create",
        "deal.move_stage",
        "agent.policy_set",
    }
)


@pytest.mark.slow
@pytest.mark.db
def test_seed_load_writes_no_audit_row_that_nobody_performed(
    migrated_db: str, owner: psycopg.Connection[TupleRow], tmp_path: Path
) -> None:
    """Pitfall 4 ПЕРЕФОРМУЛИРОВАН планом ``10-26``, а не ослаблен.

    **Прежняя редакция требовала НУЛЯ строк**, и требовала верно: загрузчик
    работает ролью владельца с погашенными триггерами, актора у него нет, и
    строка аудита за ним была бы событием, которого никто не совершал.

    **План ``10-26`` завёл третий такт сида — сделки.** Их кладут КОМАНДЫ через
    шину, с триггерами НА МЕСТЕ и от имени администратора контура, и у каждой
    строки ``audit.change_log`` за ними есть ``action_id``, ведущий в
    ``app.action_log``. Это не нарушение Pitfall 4, а ровно то, ради чего проход
    вынесен из ``loader.load``: без образов кнопка «Откатить» у сидовой сделки
    не работала бы никогда, тогда как у сделки, заведённой руками, работала бы.

    Поэтому утверждение стало СИЛЬНЕЕ, а не слабее: строк аудита может стать
    больше, но **ни одна не смеет быть безымянной**, и появиться они смеют
    только на таблицах доски. «Ноль строк» ловило бы и законный образ команды;
    «есть ``action_id``» ловит ровно то, чего Pitfall 4 и боялся.
    """
    row = owner.execute("select coalesce(max(id), 0) from audit.change_log").fetchone()
    assert row is not None
    watermark = int(row[0])
    # Второй водораздел — по ЖУРНАЛУ ДЕЙСТВИЙ, и он нужен по той же причине, по
    # которой нужен первый: ни `app.action_log`, ни `audit.change_log` сид не
    # убирает и убирать не может (D-15), поэтому «что лежит у тенанта» несёт
    # историю прошлых сессий контура, а предмет узла — ЭТОТ прогон.
    row = owner.execute("select coalesce(max(id), 0) from app.action_log").fetchone()
    assert row is not None
    action_watermark = int(row[0])

    code = main(
        [
            "--database-url",
            migrated_db,
            "seed",
            "--profile",
            "small",
            "--master-seed",
            str(TEST_MASTER_SEED),
            "--out-manifest",
            str(tmp_path / "anchors.json"),
        ]
    )
    tenant_id = small_test_dataset().tenant.id
    try:
        assert code == 0

        # Образы — ЭТОГО контура (WR-71 ревью фазы 11): по ``tenant_id`` и по
        # ``row_id`` (строка реестра с ``0043`` несёт тенант и в том, и в
        # другом). Журнал общий на кластер, и фикстура второго процесса pytest,
        # кладущая или убирающая контур владельцем, пишет безымянный образ
        # ``app.tenant`` СВОЕГО контура — узел краснел бы «событием, которого
        # никто не совершал» при исправном сиде.
        nameless = [
            (str(item[0]), str(item[1]))
            for item in owner.execute(
                "select table_name, op from audit.change_log"
                " where id > %s and action_id is null and (tenant_id = %s or row_id = %s)"
                " order by id",
                (watermark, tenant_id, tenant_id),
            ).fetchall()
        ]
        # **Безымянных строк НОЛЬ.** С плана 10-26 по план 11-07 здесь стояло
        # РОВНО ОДНО объявленное исключение — образ вставки строки воронки:
        # `cli.init_pipeline` вставлял её САМ, `app.action_id` в той транзакции
        # никто не ставил, и образ ложился без действия (D-10-37, найден
        # прогоном 10-26, латентен с 10-05). План 11-07 привёз команду
        # `pipeline.create`, проход зовёт её через шину, и исключение
        # схлопнулось до пустого — правка узла есть вычёркивание, а не
        # переписывание (форма закрытия, записанная в D-10-37).
        #
        # Число, а не «допустим список»: ЛЮБОЙ безымянный писатель покраснит
        # узел, и покраснит по существу.
        assert nameless == [], (
            f"безымянные строки аудита после сида: {nameless}. Исключений НЕТ — "
            f"строку воронки с плана 11-07 кладёт команда pipeline.create (D-10-37 "
            f"закрыт); безымянный образ есть событие, которого никто не совершал "
            f"(Pitfall 4)"
        )

        tables = {
            str(item[0])
            for item in owner.execute(
                "select distinct table_name from audit.change_log"
                " where id > %s and (tenant_id = %s or row_id = %s)",
                (watermark, tenant_id, tenant_id),
            ).fetchall()
        }
        board = {"app.pipeline", "app.stage", "app.deal"}
        assert tables <= board, (
            f"аудит пополнился таблицами {sorted(tables - board)}: загрузчик обязан "
            f"идти с ПОГАШЕННЫМИ триггерами, и образ за ним — дефект"
        )

        commands = {
            str(item[0])
            for item in owner.execute(
                "select distinct command from app.action_log where tenant_id = %s and id > %s",
                (tenant_id, action_watermark),
            ).fetchall()
        }
        assert commands <= SEED_COMMANDS, (
            f"сид завёл действия {sorted(commands - SEED_COMMANDS)}: у загрузчика актора нет, а "
            f"проходы воронки и сделок зовут ровно пять команд"
        )
    finally:
        _wipe_seed_tenant(migrated_db, tenant_id)


@pytest.mark.slow
@pytest.mark.db
def test_the_owner_can_disable_audit_triggers(owner: psycopg.Connection[TupleRow]) -> None:
    """Допущение A7 на живой БД: роли-владельцу гашение триггеров доступно.

    Ответ записан в SUMMARY плана. Если бы он оказался отрицательным, сид пришлось
    бы грузить соединением с ещё большими правами — то есть решение уровня
    поставки, а не деталь реализации.
    """
    triggers = loader.audit_triggers_of(owner)
    assert triggers, "триггеры аудита не найдены — скан ищет не то"
    loader.set_triggers(owner, triggers, enabled=False)
    try:
        disabled = owner.execute(
            "select count(*) from pg_trigger where tgname = any(%s) and tgenabled = 'D'",
            ([name for _, name in triggers],),
        ).fetchone()
        assert disabled is not None and int(disabled[0]) == len(triggers)
    finally:
        loader.set_triggers(owner, triggers, enabled=True)
    assert _all_triggers_enabled(owner, triggers)


def _all_triggers_enabled(
    conn: psycopg.Connection[TupleRow], triggers: tuple[tuple[str, str], ...]
) -> bool:
    rows = conn.execute(
        "select tgenabled from pg_trigger where tgname = any(%s)",
        ([name for _, name in triggers],),
    ).fetchall()
    return bool(rows) and all(str(row[0]) == "O" for row in rows)


@pytest.mark.slow
@pytest.mark.db
def test_the_wipe_covers_every_table_that_points_at_the_tenant(
    owner: psycopg.Connection[TupleRow],
) -> None:
    """Список уборки сверяется с системным каталогом, а не помнится.

    Найдено прогоном большого профиля: после 2000 команд через шину в
    ``app.outbox`` остались строки со ссылкой на тенант, и повторный
    ``corecrm seed`` упал на удалении тенанта. То есть команда, обязанная быть
    повторяемой, переставала быть повторяемой ровно после того, как контуром
    попользовались, — и обнаруживалось это позже всего.

    **Для плана, который заведёт новую таблицу со ссылкой на тенант:** её надо
    дописать в ``WIPE_ORDER``, в правильное по зависимостям место.
    Красный этот тест означает не «тест устарел», а «сид перестал быть
    повторяемым» — и с плана ``12.1-10`` ещё «удаление контура оставит его строки».

    **Сверяется ДОМ порядка** — ``corecrm.app.tenants.deletion`` (план ``12.1-10``): его
    читают и уборка сида, и удаление контура. Имя ``loader.WIPE_ORDER`` обязано быть тем же
    объектом: копия в загрузчике разошлась бы с домом молча.
    """
    referencing = set(loader.tables_referencing_tenant(owner))
    missing = referencing - set(deletion.WIPE_ORDER)
    assert not missing, (
        "таблицы ссылаются на app.tenant, но уборка их не снимает — повторный сид "
        f"упрётся во внешний ключ, удаление контура оставит строки: {sorted(missing)}"
    )
    assert loader.WIPE_ORDER is deletion.WIPE_ORDER, "загрузчик держит свою копию порядка"


@pytest.mark.slow
@pytest.mark.db
def test_a_reseed_works_after_the_contour_has_been_used(
    seeded: uuid.UUID,
    owner: psycopg.Connection[TupleRow],
    migrated_db: str,
    tmp_path: Path,
) -> None:
    """Повторный сид поверх контура, в котором уже что-то происходило.

    Строки ``app.outbox`` и ``app.index_state`` подставляются напрямую — они
    ровно те, что появляются от работы шины и от сборки индекса фазы 2, и
    именно они ломали повторный прогон.

    **Утверждение про ``app.index_state`` изменилось вместе с фазой 2, и это не
    послабление.** Раньше требовалось «после пересида строк нет»: писателя у
    таблицы не существовало, и любая строка была мусором. Теперь загрузчик сам
    заводит по строке на клиента — это явный бамп ``epoch`` (``D-30``), без
    которого воркер, державший store, считал бы его свежим после пересида и
    отвечал бы по истории, которой уже нет. Поэтому проверяется то же по сути,
    но точнее: подставленная СТОРОННЯЯ строка исчезла, а остались ровно
    клиентские строки бампа — по одной на клиента, ни одной с чужим скоупом.
    """
    owner.execute(
        "insert into app.outbox (tenant_id, subject, payload) values (%s, %s, %s::jsonb)",
        (seeded, "client.update_fields", '{"probe": true}'),
    )
    owner.execute(
        "insert into app.index_state (tenant_id, scope_kind, audience) values (%s, %s, %s)",
        (seeded, "tenant", "agent"),
    )

    assert (
        main(
            [
                "--database-url",
                migrated_db,
                "seed",
                "--profile",
                "small",
                "--master-seed",
                str(TEST_MASTER_SEED),
                "--out-manifest",
                str(tmp_path / "again.json"),
            ]
        )
        == 0
    )
    assert _count(owner, "select count(*) from app.outbox where tenant_id = %s", seeded) == 0
    clients = profile_named("small").clients
    assert _count(owner, "select count(*) from public.client where tenant_id = %s", seeded) == (
        clients
    )
    assert (
        _count(
            owner,
            "select count(*) from app.index_state where tenant_id = %s and scope_kind = 'tenant'",
            seeded,
        )
        == 0
    ), "сторонняя строка состояния пережила уборку"
    assert (
        _count(
            owner,
            "select count(*) from app.index_state"
            " where tenant_id = %s and scope_kind = 'client' and audience = 'user'",
            seeded,
        )
        == clients
    ), "явный бамп epoch не тронул клиентов — воркер не узнает о пересиде"


@pytest.mark.slow
@pytest.mark.db
def test_triggers_are_restored_after_a_failed_load(
    migrated_db: str, owner: psycopg.Connection[TupleRow]
) -> None:
    """T-01-10-03: аварийная загрузка не оставляет аудит выключенным.

    Проверяются обе половины: авария в коде (хешер бросил) и авария в БД
    (нарушение уникальности). Вторая существенна отдельно: в аварийной транзакции
    ``ALTER TABLE`` уже невозможен, и наивный ``finally`` подменил бы настоящую
    причину отказа своей собственной.
    """
    dataset = small_test_dataset()
    triggers = loader.audit_triggers_of(owner)

    def explode(_: str) -> str:
        raise RuntimeError("сбой на середине загрузки")

    with pytest.raises(RuntimeError, match="сбой на середине"):
        loader.load(dataset, database_url=migrated_db, hasher=explode, announce=lambda _: None)
    assert _all_triggers_enabled(owner, triggers)

    broken = build(profile=profile_named("small"), master_seed=TEST_MASTER_SEED)
    object.__setattr__(broken.roles[1], "id", broken.roles[0].id)
    with pytest.raises(psycopg.Error):
        loader.load(broken, database_url=migrated_db, announce=lambda _: None)
    assert _all_triggers_enabled(owner, triggers)
    assert _count(owner, "select count(*) from app.tenant where id = %s", dataset.tenant.id) == 0


@pytest.mark.slow
@pytest.mark.db
def test_the_application_role_cannot_load_the_seed(app_role_url: str) -> None:
    """T-01-10-02: прикладная роль сид не грузит, и отказ называет, чем грузить.

    Прав гасить триггеры у неё нет по построению, а INSERT на ``app.role`` ей не
    выдан вовсе. Молчаливая половина загруженного контура была бы хуже отказа.
    """
    dataset = small_test_dataset()
    with pytest.raises(loader.SeedPrivilegeError, match="bin/corecrm seed"):
        loader.load(dataset, database_url=app_role_url, announce=lambda _: None)


@pytest.mark.slow
@pytest.mark.db
def test_the_seed_prints_the_accounts_of_both_tenants(
    migrated_db: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Печать команды на профиле с соседом даёт учётки ОБОИХ контуров.

    Довод прямой: человек, пришедший проверять изоляцию, берёт учётки из печати
    сида — процедура, отсылающая к паролям, которых команда не показывает,
    процедурой не является (§ Density Acceptance, п. 10 в ``02-UI-SPEC.md``).

    Утверждений ТРИ, и ни одно не следует из другого: заголовок соседа мог бы
    появиться, вытеснив печать основного контура (второй проход печатает свой
    список тем же способом). «Учётки соседа есть» и «учётки основного не
    пропали» — разные дефекты, и первый читатель идёт в блок соседа, а второй в
    блок выше него. Третье — «напечатанная пара совпала с паролем набора»: блок
    соседа может стоять на месте целиком и при этом не давать входа, и тогда
    читатель идёт не в печать, а в саму строку печати.
    """
    profile = profile_named("isolation")
    main_dataset = build(profile=profile, master_seed=TEST_MASTER_SEED)
    neighbour = neighbour_dataset(profile, master_seed=TEST_MASTER_SEED)
    assert neighbour is not None, "профиль isolation обязан объявлять соседа"

    try:
        assert (
            main(
                [
                    "--database-url",
                    migrated_db,
                    "seed",
                    "--profile",
                    "isolation",
                    "--master-seed",
                    str(TEST_MASTER_SEED),
                    "--out-manifest",
                    str(tmp_path / "anchors.isolation.json"),
                ]
            )
            == 0
        )
        printed = capsys.readouterr().out
    finally:
        _wipe_seed_tenant(migrated_db, neighbour.tenant.id)
        _wipe_seed_tenant(migrated_db, main_dataset.tenant.id)

    assert str(neighbour.tenant.id) in printed, (
        f"в печати нет идентификатора соседнего тенанта {neighbour.tenant.id}:"
        " человеку неоткуда узнать, какой из двух контуров он смотрит"
    )
    assert NEIGHBOUR_TENANT_SLUG in printed, f"в печати нет слуга соседа {NEIGHBOUR_TENANT_SLUG}"

    neighbour_logins = [
        line for line in printed.splitlines() if f"@{NEIGHBOUR_EMAIL_DOMAIN}" in line
    ]
    main_logins = [line for line in printed.splitlines() if f"@{EMAIL_DOMAIN}" in line]

    assert neighbour_logins, (
        f"в печати нет ни одной учётки соседа на домене {NEIGHBOUR_EMAIL_DOMAIN}:"
        " войти во второй контур человеку нечем, и проверка изоляции глазами"
        " становится невыполнимой"
    )
    assert main_logins, (
        f"учётки основного контура ({EMAIL_DOMAIN}) из печати ПРОПАЛИ: второй проход"
        " вытеснил список первого, и человек потерял вход в контур, который смотрел"
        " в прошлый раз"
    )
    # Третье утверждение — про ПАРОЛЬ, и довод докстроки распространяется на него
    # той же фразой: первый читатель здесь тот, у кого пара «почта пароль» на руках
    # не сложилась, а два утверждения выше про наличие блоков о ней не говорят.
    #
    # Сверяется НАПЕЧАТАННАЯ ПАРА со значениями самого набора. Прежняя редакция
    # (`git show 4d2e7e1:backend/tests/seed/test_seed_cli.py`, узел этого же имени)
    # судила только последнее поле после разреза строки по прогонам пробелов, а оно
    # непусто у любой строки, прошедшей фильтр домена: при отсутствии пароля им
    # становится сама почта. Списки сравнивались по длине — то есть список сверялся
    # с самим собой, и охранялся ноль.
    #
    # Фильтр `is not None` повторяет фильтр загрузчика (`loader.load`: учётка
    # попадает в отчёт при `user.password is not None`), поэтому сверяется ровно то
    # множество, которое команда и печатает. Пустой пароль при этом даёт красный, и
    # правильно даёт: войти им нельзя.
    expected_pairs = {
        f"{user.email} {user.password}" for user in neighbour.users if user.password is not None
    }
    assert expected_pairs, (
        "у набора соседа не оказалось ни одной учётки с паролем, и сверять"
        " напечатанное стало не с чем: вложение пустого множества истинно на любом"
        " выводе, включая печать вовсе без пар. Без этой строки утверждение ниже"
        " охраняло бы ноль — ровно тот класс дефекта, который оно и правит"
    )
    printed_pairs = {" ".join(line.split()[1:]) for line in neighbour_logins}
    assert expected_pairs <= printed_pairs, (
        f"напечатанные пары «почта пароль» соседа: {sorted(printed_pairs)}, а набор"
        f" несёт {sorted(expected_pairs)}. Пароли синтетические и печатаются намеренно"
        " (решение фазы 1): пара, напечатанная без пароля или с другим паролем,"
        " означает, что войти во второй контур по печати нельзя"
    )
    # Четвёртое — про ДОСКУ соседа (план `11-23`, D-11-26): её печать стоит ПОД
    # заголовком соседа, а не перед ним. Читатель вывода сначала узнаёт, в какой
    # контур попал, и только потом — что в нём за доска; строка сделок над
    # заголовком соседа читалась бы как доска демонстрационного контура.
    lines = printed.splitlines()
    header = next(
        (index for index, line in enumerate(lines) if line.startswith("seed: СОСЕДНИЙ тенант")),
        None,
    )
    boards = [index for index, line in enumerate(lines) if line.startswith("seed: сделок ")]
    assert header is not None and [index > header for index in boards] == [False, True], (
        f"строки доски в печати: {[lines[index] for index in boards]} на позициях {boards},"
        f" заголовок соседа на {header}. Ждали ровно две доски — демонстрационную выше"
        " заголовка соседа и доску соседа под ним"
    )


def _board_of(conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID) -> dict[str, int]:
    """Доска контура и его очередь публикации — счёт ВЛАДЕЛЬЦА, это контроль."""
    return {
        "воронок": _count(
            conn,
            "select count(*) from app.pipeline where tenant_id = %s and archived_at is null",
            tenant_id,
        ),
        "стадий": _count(
            conn,
            "select count(*) from app.stage where tenant_id = %s and archived_at is null",
            tenant_id,
        ),
        "сделок": _count(conn, "select count(*) from app.deal where tenant_id = %s", tenant_id),
        "outbox": _count(conn, "select count(*) from app.outbox where tenant_id = %s", tenant_id),
    }


@pytest.mark.slow
@pytest.mark.db
def test_the_isolation_seed_lays_a_board_for_both_tenants_through_the_product_pass(
    migrated_db: str, owner: psycopg.Connection[TupleRow], tmp_path: Path
) -> None:
    """D-11-26, решение владельца «засеять соседа»: доска есть у ОБОИХ контуров профиля.

    Замер плана ``11-16`` на свежем кластере: у демонстрационного контура
    воронка 1, стадий 6, сделок 8; у соседа 0 / 0 / 0. Комментарий профиля при
    этом обещал соседу НЕПУСТУЮ доску. Причину назвала ещё фаза 10
    (``D-10-36``): сид ходил владельцем, а запрос воронки команды держит RLS.

    Числа соседа — ТОЧНЫЕ, из материала (``deal_material``), а не «больше нуля»:
    доска, положенная наполовину, выглядела бы так же, как целая. Очередь
    публикации пуста у ОБОИХ, безымянных образов аудита ноль у ОБОИХ, команды
    обоих — из одного закрытого множества :data:`SEED_COMMANDS`. Демонстрационный
    контур — те же числа, что до плана.
    """
    profile = profile_named("isolation")
    main_dataset = build(profile=profile, master_seed=TEST_MASTER_SEED)
    neighbour = neighbour_dataset(profile, master_seed=TEST_MASTER_SEED)
    assert neighbour is not None, "профиль isolation обязан объявлять соседа"
    tenants = {SEED_TENANT_SLUG: main_dataset.tenant.id, NEIGHBOUR_TENANT_SLUG: neighbour.tenant.id}

    row = owner.execute("select coalesce(max(id), 0) from audit.change_log").fetchone()
    assert row is not None
    watermark = int(row[0])
    row = owner.execute("select coalesce(max(id), 0) from app.action_log").fetchone()
    assert row is not None
    action_watermark = int(row[0])

    code = main(
        [
            "--database-url",
            migrated_db,
            "seed",
            "--profile",
            "isolation",
            "--master-seed",
            str(TEST_MASTER_SEED),
            "--out-manifest",
            str(tmp_path / "anchors.isolation.json"),
        ]
    )
    try:
        assert code == 0
        boards = {slug: _board_of(owner, tenant) for slug, tenant in tenants.items()}
        # Образы ДВУХ засеянных контуров, а не всего журнала (WR-71).
        seeded = list(tenants.values())
        nameless = owner.execute(
            "select table_name, op from audit.change_log"
            " where id > %s and action_id is null"
            "   and (tenant_id = any(%s) or row_id = any(%s)) order by id",
            (watermark, seeded, seeded),
        ).fetchall()
        commands = {
            slug: {
                str(item[0])
                for item in owner.execute(
                    "select distinct command from app.action_log where tenant_id = %s and id > %s",
                    (tenant, action_watermark),
                ).fetchall()
            }
            for slug, tenant in tenants.items()
        }
    finally:
        _wipe_seed_tenant(migrated_db, neighbour.tenant.id)
        _wipe_seed_tenant(migrated_db, main_dataset.tenant.id)

    stages = len(DEFAULT_STAGE_NAMES)
    expected = {
        SEED_TENANT_SLUG: {
            "воронок": 1,
            "стадий": stages,
            "сделок": len(deal_material(main_dataset)),
            "outbox": 0,
        },
        NEIGHBOUR_TENANT_SLUG: {
            "воронок": 1,
            "стадий": stages,
            "сделок": len(deal_material(neighbour)),
            "outbox": 0,
        },
    }
    assert boards == expected, (
        f"доски контуров после `seed --profile isolation`: {boards}, ожидалось {expected}."
        " Сосед без воронки и сделок — изоляция доски проверена на пустоте (D-11-26)"
    )
    assert nameless == [], f"безымянные образы аудита после сида двух контуров: {nameless}"
    stray = {slug: sorted(found - SEED_COMMANDS) for slug, found in commands.items()}
    assert all(not extra for extra in stray.values()), (
        f"сид завёл действия вне закрытого множества: {stray}"
    )
    assert commands[NEIGHBOUR_TENANT_SLUG] >= {"deal.create", "deal.move_stage"}, (
        f"доску соседа положил не продуктовый проход команд: {commands[NEIGHBOUR_TENANT_SLUG]}"
    )


#: Значение-метка окружения для узла D-11-30: настоящий DSN того же кластера с
#: лишним параметром, — чтобы любой, кто прочтёт его по ошибке, всё равно
#: подключился, а сравнение говорило о ВОЗВРАТЕ окружения, а не о сбое.
_SENTINEL_PARAM: Final = "application_name=d-11-30-sentinel"


@pytest.mark.slow
@pytest.mark.db
@pytest.mark.parametrize("before", ["задан", "не задан"])
def test_the_seed_leaves_the_process_environment_as_it_found_it(
    before: str, migrated_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-11-30: после ``main([... "seed" ...])`` окружение процесса и настройки — прежние.

    Замер плана ``11-19``: проход сделок писал DSN ВЛАДЕЛЬЦА в
    ``CORECRM_DATABASE_URL`` процесса и сбрасывал кэш настроек, и узел, открывший
    ``Database()`` после сида, получал пул суперпользователя мимо RLS. После
    плана ``11-23`` в окружении не остаётся ни владельческий, ни суженный DSN:
    прежнее значение (или его отсутствие) возвращается, кэш сбрасывается. Кэш
    узел НЕ сбрасывает сам перед сверкой — иначе он не увидел бы кэша,
    оставленного проходом.
    """
    if before == "задан":
        joiner = "&" if "?" in migrated_db else "?"
        monkeypatch.setenv("CORECRM_DATABASE_URL", f"{migrated_db}{joiner}{_SENTINEL_PARAM}")
    else:
        monkeypatch.delenv("CORECRM_DATABASE_URL", raising=False)
    get_settings.cache_clear()
    env_before = os.environ.get("CORECRM_DATABASE_URL")
    settings_before = get_settings().database_url
    tenant_id = small_test_dataset().tenant.id
    try:
        code = main(
            [
                "--database-url",
                migrated_db,
                "seed",
                "--profile",
                "small",
                "--master-seed",
                str(TEST_MASTER_SEED),
                "--out-manifest",
                str(tmp_path / "anchors.small.json"),
            ]
        )
        observed = {
            "код": code,
            "окружение": os.environ.get("CORECRM_DATABASE_URL"),
            "настройки": get_settings().database_url,
        }
    finally:
        _wipe_seed_tenant(migrated_db, tenant_id)
        get_settings.cache_clear()
    assert observed == {"код": 0, "окружение": env_before, "настройки": settings_before}, (
        f"окружение до сида {before}: было {env_before!r}, после {observed}. Сид оставил в"
        " процессе DSN, которого у процесса не было, — следующий пул получил бы его права"
    )


#: Имя оператора уборки очереди публикации прохода сделок.
_OUTBOX_NAME: Final = "_DEAL_OUTBOX_SQL"


def test_the_outbox_cleanup_of_the_deal_pass_has_one_home_on_the_owner_leg() -> None:
    """Уборка очереди публикации — ОДНО присваивание, ОДИН вызов, и вызов вне ``seed_deals``.

    План ``11-23``: проход сделок идёт под ролью политик, а прикладной роли на
    ``app.outbox`` выданы только ``select, insert`` (ревизия ``0004``) — уборка
    под суженным проходом упала бы ``InsufficientPrivilege``, и это не повод
    выдавать ``delete``. Поэтому оператор переехал на ногу владельца рядом с
    ``loader.stamp_deals`` — ПЕРЕНЕСЁН, а не скопирован: дом один.

    Узел по AST, а не ``grep -c``: докстроки и комментарии AST не видит, а
    подсчёт строк их посчитал бы.
    """
    sources = {"cli.py": Path(cli.__file__), "seed/loader.py": Path(loader.__file__)}
    assigned: list[str] = []
    passed: list[str] = []
    inside_pass: list[int] = []
    for label, path in sources.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign | ast.AnnAssign):
                targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
                if any(isinstance(item, ast.Name) and item.id == _OUTBOX_NAME for item in targets):
                    assigned.append(f"{label}:{node.lineno}")
            if isinstance(node, ast.Call) and any(
                isinstance(item, ast.Name) and item.id == _OUTBOX_NAME for item in node.args
            ):
                passed.append(f"{label}:{node.lineno}")
        if label == "cli.py":
            the_pass = next(
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.AsyncFunctionDef) and node.name == "seed_deals"
            )
            inside_pass = [
                node.lineno
                for node in ast.walk(the_pass)
                if isinstance(node, ast.Name) and node.id == _OUTBOX_NAME
            ]
    assert (len(assigned), len(passed), inside_pass) == (1, 1, []), (
        f"{_OUTBOX_NAME}: присвоен {assigned}, передан вызовом {passed}, внутри seed_deals"
        f" {inside_pass}. Ждали одно присваивание, один вызов и ни одного упоминания внутри"
        " суженного прохода: под ролью политик уборка очереди упала бы InsufficientPrivilege"
    )


@pytest.mark.parametrize(
    ("dsn", "options"),
    [
        ("postgresql://owner:secret@db:5432/corecrm", "-c role=corecrm_app"),
        (
            "postgresql+psycopg://owner:secret@db:5432/corecrm?sslmode=disable&application_name=s",
            "-c role=corecrm_app",
        ),
        (
            "postgresql://owner:secret@db/corecrm?options=-c%20statement_timeout%3D5s",
            "-c statement_timeout=5s -c role=corecrm_app",
        ),
    ],
)
def test_the_narrowed_dsn_adds_the_role_and_keeps_everything_else(dsn: str, options: str) -> None:
    """Суженный DSN — тот же DSN владельца плюс ``options=-c role=<роль>``, и ничего больше.

    Чистая функция: схема (в том числе диалект ``+psycopg``), хост, учётка и
    остальные параметры запроса сохраняются, а уже заданные ``options``
    дополняются, а не затираются (libpq взял бы второй ключ и потерял первый).
    """
    narrowed = loader.narrowed_dsn(dsn, "corecrm_app")
    assert narrowed.split("://", 1)[0] == dsn.split("://", 1)[0], narrowed
    before = conninfo_to_dict(psycopg_dsn(dsn))
    after = conninfo_to_dict(psycopg_dsn(narrowed))
    assert after == {**before, "options": options}, after


def test_the_narrowed_dsn_refuses_a_dsn_it_cannot_narrow() -> None:
    """Строку libpq ``ключ=значение`` проход не сужает — громко, а не тихим DSN владельца."""
    with pytest.raises(ValueError, match="сузить"):
        loader.narrowed_dsn("host=db dbname=corecrm user=owner", "corecrm_app")


@pytest.mark.slow
@pytest.mark.db
async def test_the_deal_pass_refuses_a_session_that_bypasses_the_policies(
    migrated_db: str, owner: psycopg.Connection[TupleRow], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Рубеж сужения — ПЕРВОЕ чтение ``seed_deals``: роль, обходящая RLS, отвергается до команд.

    Форма ``onboarding._refuse_bypass``. Без рубежа несуженный проход упёрся бы в
    рубеж воронки при чужой живой воронке в кластере (``D-10-36``) — либо, если
    чужой воронки нет, прошёл бы мимо политик, для которых написан запрос команды.
    """
    # Водяной знак — ТЕНАНТА прохода, а не кластера (WR-71): живой агент контура
    # разработки или соседний процесс pytest сдвигают ``max(id)`` журнала, и узел
    # краснел бы «рубеж пропустил команду» при исправном рубеже.
    tenant = small_test_dataset().tenant.id
    action_watermark_sql = "select coalesce(max(id), 0) from app.action_log where tenant_id = %s"
    row = owner.execute(action_watermark_sql, (tenant,)).fetchone()
    assert row is not None
    watermark = int(row[0])
    monkeypatch.setenv("CORECRM_DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    db = Database(min_size=1, max_size=1)
    await db.open()
    try:
        with pytest.raises(RuntimeError) as refused:
            await cli.seed_deals(db, dataset=small_test_dataset(), tenant_id=tenant)
    finally:
        await db.close()
        get_settings.cache_clear()
    assert str(refused.value) == cli.SEED_DEALS_NOT_NARROWED, refused.value
    row = owner.execute(action_watermark_sql, (tenant,)).fetchone()
    assert row is not None and int(row[0]) == watermark, "рубеж пропустил команду до отказа"


# ---------------------------------------------------------------------------
# D-12.1-12: манифест якорей — туда, где запись разрешена (план 12.1-23)
# ---------------------------------------------------------------------------


def _seed_without_manifest_flag(migrated_db: str, *extra: str) -> int:
    return main(
        [
            "--database-url",
            migrated_db,
            "seed",
            "--profile",
            "small",
            "--master-seed",
            str(TEST_MASTER_SEED),
            *extra,
        ]
    )


@pytest.mark.slow
@pytest.mark.db
def test_the_seed_puts_the_manifest_where_writing_is_allowed_when_the_working_directory_is_not(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``docker compose run --rm migrate corecrm seed`` без ``-w``: рабочий каталог — код за root.

    ``D-12.1-12``: сид писал манифест в ``artifacts/anchors.<профиль>.json`` ОТНОСИТЕЛЬНО
    рабочего каталога и ПОСЛЕ загрузки набора; в образе (``/app/backend`` за root, план
    ``12.1-05``) это ``PermissionError`` трассировкой после того, как контур уже лёг. Здесь
    рабочий каталог узла не даёт завести ``artifacts`` (на его месте файл) — тот же отказ
    файловой системы, переносимо на Windows. Ожидание: код 0, манифест — в ``HOME``, строка
    вывода называет путь и причину.
    """
    work = tmp_path / "work"
    work.mkdir()
    (work / "artifacts").write_text("не каталог", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    tenant_id = small_test_dataset().tenant.id
    try:
        code = _seed_without_manifest_flag(migrated_db)
        out = capsys.readouterr().out
    finally:
        _wipe_seed_tenant(migrated_db, tenant_id)
        get_settings.cache_clear()

    assert code == 0, out[-600:]
    placed = home / "artifacts" / "anchors.small.json"
    assert placed.is_file(), f"манифеста нет в {placed}: {out[-600:]}"
    assert f"seed: манифест якорей → {placed}" in out, out[-600:]
    assert "рабочий каталог" in out, "вывод не называет, почему манифест лёг не в artifacts/"


@pytest.mark.slow
@pytest.mark.db
def test_an_explicit_manifest_path_that_cannot_be_written_refuses_before_the_load(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--out-manifest`` в место, где писать нельзя: отказ ДО загрузки, код 78, контура нет."""
    blocker = tmp_path / "blocker"
    blocker.write_text("не каталог", encoding="utf-8")
    tenant_id = small_test_dataset().tenant.id
    try:
        code = _seed_without_manifest_flag(
            migrated_db, "--out-manifest", str(blocker / "anchors.small.json")
        )
        err = capsys.readouterr().err
        laid = _count(owner, "select count(*) from app.tenant where id = %s", tenant_id)
    finally:
        _wipe_seed_tenant(migrated_db, tenant_id)
        get_settings.cache_clear()

    assert code == 78, err[-600:]
    assert "манифест якорей не записать" in err, err[-600:]
    assert laid == 0, "набор загружен, хотя манифест положить некуда: отказ пришёл после загрузки"
