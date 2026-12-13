"""Сделки в засеянном контуре: продуктовый путь, неровная раскладка, детерминизм.

**Почему узлы ЗДЕСЬ, а не рядом с гейтом пути.** Гейт
(``tests/boundary/test_seed_deal_path.py``) доказывает, что путь ЕСТЬ и что он
ОДИН, и стоит миллисекунды. Эти узлы доказывают другое и стоят секунд на живой
базе: что путь РАБОТАЕТ и что контур после него годится приёмке плотности. Ни
одно из двух утверждений не следует из другого.

ЧИСЛА СНИМАЮТСЯ С ПРОДУКТА, А НЕ С ГЕНЕРАТОРА
----------------------------------------------

Правило введено планом ``09-21``, и цена у него названа там же: число, с
которого план начался, было НОЛЬ. Поэтому раскладку по стадиям, суммы и
переносы узлы читают ИЗ БАЗЫ после настоящего ``corecrm seed``, а не из
:func:`~corecrm.seed.generator.deal_material`.

**Одно исключение объявлено, и объявлено ИМЕНЕМ узла.** Числа профиля ``large``
(≥ 500 сделок, стадия сверх окна в 40) снимаются с МАТЕРИАЛА: настоящий прогон
большого профиля — это двести клиентов, двадцать четыре тысячи писем и минуты
времени, и держать его в сьюте значило бы не держать его вовсе. Узел
называется ``..._declares_...``, а не ``..._lays_...``, и прогон продукта с
числами лежит в ``10-26-SUMMARY.md``.

SHADOW СНИМАЕТСЯ ЯВНО, И ЭТО ПРЕДМЕТ, А НЕ ОБСТАНОВКА
------------------------------------------------------

Умолчание ``CORECRM_AGENT_SHADOW`` — «включено» (fail-closed, ``T-05-13-03``), и
при нём шина отклоняет любую доменную команду агента: агентских переносов в
контуре не будет ВОВСЕ, и это объявленная заглушка сида
(:data:`~corecrm.cli.DEAL_AGENT_MOVES_ARE_NOT_SEEDED`). Здесь режим снят —
иначе звено 9 цепочки критерия 3 проверять было бы не на чем. Обе половины
утверждаются: при снятом режиме переносы агента есть, при поднятом печатается
объявление.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import TupleRow

from corecrm.app.commands.deal_create import CreateDeal
from corecrm.app.commands.deal_move_stage import MoveDealStage
from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES
from corecrm.app.policy import DEFAULT_POLICY_RULES
from corecrm.cli import (
    DEAL_AGENT_MOVES_ARE_NOT_SEEDED,
    DEAL_AGENT_MOVES_HIT_THE_CEILING,
    main,
)
from corecrm.seed import loader
from corecrm.seed.generator import (
    DEAL_LONG_TITLE_CHARS,
    DEAL_SECOND_CURRENCY,
    deal_material,
)
from corecrm.seed.profiles import profile_named
from tests.seed.test_seed_cli import _wipe_seed_tenant, small_dataset
from tests.seed_identity_support import TEST_MASTER_SEED, small_test_dataset

#: Окно колонки доски. Число живёт в ``queries/deals.py``; здесь оно повторено
#: ЛИТЕРАЛОМ намеренно и с оговоркой: узел, который его читает, проверял бы
#: согласие числа с самим собой. Предмет пункта 1 приёмки — «БОЛЬШЕ сорока», и
#: сорок здесь есть требование документа, а не значение по умолчанию кода.
BOARD_WINDOW: int = 40

#: Сколько сделок требует пункт 1 § Density Acceptance на профиле ``large``.
DENSITY_MINIMUM: int = 500


def _free_the_agent_hour(dsn: str, tenant_id: uuid.UUID) -> int:
    """Вытолкнуть прошлые действия агента ЗА скользящий час. Возвращает число строк.

    **Узлу нужен потолок ПУСТЫМ, и добиться этого иначе нельзя.** Седьмой
    потолок политики (``MAX_ACTIONS_PER_HOUR`` = 40) считается запросом к
    ``app.action_log`` за ``now() - interval '1 hour'``, а журнал сид не убирает
    и убирать не может (``D-15``: он переживает запись, которую описывает).
    Значит три-четыре прогона сьюта подряд исчерпывают предел, и узел
    «переносы агента есть» краснел бы ПО ЧАСАМ моей машины, а не по данным.
    Такой узел не проверяет ничего: его первый же красный прогон объяснили бы
    «ну оно мигает».

    Двигается ``started_at``, а не удаляется строка: журнал остаётся полным, а
    окно освобождается. Делается ВЛАДЕЛЬЦЕМ и с погашенным append-only-триггером
    — тем же приёмом и теми же функциями, какими убирает контур
    :func:`~tests.seed.test_seed_cli._wipe_seed_tenant`.
    """
    with psycopg.connect(dsn, autocommit=True) as conn:
        triggers = loader.audit_triggers_of(conn, ("app.action_log",))
        loader.set_triggers(conn, triggers, enabled=False)
        try:
            return int(
                conn.execute(
                    "update app.action_log set started_at = started_at - interval '2 hours'"
                    " where tenant_id = %s and actor_kind = 'agent'"
                    "   and started_at >= now() - interval '1 hour'",
                    (tenant_id,),
                ).rowcount
            )
        finally:
            loader.set_triggers(conn, triggers, enabled=True)


@pytest.fixture(scope="module")
def seeded_with_deals(
    migrated_db: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[uuid.UUID]:
    """Малый профиль настоящей командой, со СНЯТЫМ shadow. Убирается за собой.

    Модульная, а не функциональная: полный сид малого профиля стоит секунд, а
    предмет у всех узлов один — контур после него. Снятие режима делается
    переменной окружения и сбросом кэша настроек, потому что
    ``settings.get_settings`` кэширован на процесс.
    """
    import os

    from corecrm.settings import get_settings

    out: Path = tmp_path_factory.mktemp("seed") / "anchors.small.json"
    previous = os.environ.get("CORECRM_AGENT_SHADOW")
    os.environ["CORECRM_AGENT_SHADOW"] = "0"
    get_settings.cache_clear()
    _free_the_agent_hour(migrated_db, small_test_dataset().tenant.id)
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
                str(out),
            ]
        )
        assert code == 0
        tenant_id = small_test_dataset().tenant.id
        yield tenant_id
    finally:
        if previous is None:
            os.environ.pop("CORECRM_AGENT_SHADOW", None)
        else:
            os.environ["CORECRM_AGENT_SHADOW"] = previous
        get_settings.cache_clear()
        _wipe_seed_tenant(migrated_db, small_test_dataset().tenant.id)


@pytest.fixture
def owner(migrated_db: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Соединение владельца — им тест СМОТРИТ, а не грузит."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        yield conn


def _by_stage(
    conn: psycopg.Connection[TupleRow], tenant_id: uuid.UUID
) -> list[tuple[int, str, int]]:
    rows = conn.execute(
        "select s.position, s.name, count(d.id)"
        "  from app.stage s"
        "  left join app.deal d on d.stage_id = s.id and d.tenant_id = s.tenant_id"
        " where s.tenant_id = %s and s.archived_at is null"
        " group by s.position, s.name order by s.position",
        (tenant_id,),
    ).fetchall()
    return [(int(row[0]), str(row[1]), int(row[2])) for row in rows]


def _scalar(conn: psycopg.Connection[TupleRow], sql: str, *params: object) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return int(row[0])


# ---------------------------------------------------------------------------
# Сделки в контуре ЕСТЬ, и положил их продукт
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_the_seed_lays_the_whole_funnel_and_every_declared_deal(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Воронка, шесть стадий и все объявленные сделки — в базе после сида.

    Первый и самый грубый узел, и он не лишний: до этого плана контур,
    поднятый ``bin/corecrm up && bin/corecrm seed``, содержал НОЛЬ сделок и
    пустую доску.
    """
    tenant = seeded_with_deals
    assert _scalar(owner, "select count(*) from app.pipeline where tenant_id = %s", tenant) == 1
    assert _scalar(
        owner, "select count(*) from app.stage where tenant_id = %s and archived_at is null", tenant
    ) == len(DEFAULT_STAGE_NAMES)
    declared = len(deal_material(small_test_dataset()))
    assert _scalar(owner, "select count(*) from app.deal where tenant_id = %s", tenant) == declared


@pytest.mark.slow
@pytest.mark.db
def test_every_deal_row_carries_a_command_of_its_own_in_the_journal(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """У КАЖДОЙ сделки контура есть своя строка ``action_log``.

    **Это и есть «положено цепочкой», сказанное о данных, а не о коде.** Гейт
    пути утверждает то же самое о ТЕКСТЕ (проход зовёт команду и сам не
    вставляет); здесь то же утверждение снимается с базы, и оно сильнее: вставка
    мимо шины оставила бы строку ``app.deal`` без строки журнала, и кнопка
    «Откатить» у такой сделки не работала бы НИКОГДА.
    """
    tenant = seeded_with_deals
    orphans = owner.execute(
        "select d.id from app.deal d"
        " where d.tenant_id = %s"
        "   and not exists (select 1 from app.action_log a"
        "                    where a.tenant_id = d.tenant_id and a.command = %s"
        "                      and a.params ->> 'deal_id' = d.id::text)",
        (tenant, CreateDeal.Meta.name),
    ).fetchall()
    assert orphans == [], (
        f"у {len(orphans)} сделок нет строки журнала команды {CreateDeal.Meta.name!r}: "
        f"они появились мимо шины, и откатить их нечем"
    )


@pytest.mark.slow
@pytest.mark.db
def test_every_deal_row_carries_an_audit_image_to_revert_from(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """У каждой сделки есть образ в ``audit.change_log`` — то, из чего делается откат.

    **Узел, ради которого проход живёт ВНЕ** ``loader.load``. Внутри загрузки
    триггеры аудита погашены, и сделки, положенные там, не имели бы ни одного
    образа: откат сидового действия молча не работал бы, а откат такого же
    действия, сделанного руками, работал бы. Ровно та регрессия, которую
    опознают через полгода.
    """
    tenant = seeded_with_deals
    # **И колонки, и ЗНАЧЕНИЕ сняты с ЖИВОЙ БАЗЫ, и обе половины стоили
    # красного.** Первая редакция писала ``row_data``/``action`` по памяти и
    # покраснела ``UndefinedColumn`` — на схеме, а не на данных. Вторая взяла
    # верные колонки (``table_name``, ``row_id``, ``op``, ``tenant_id``) и
    # покраснела на ЗНАЧЕНИИ: ``table_name`` несёт имя СО СХЕМОЙ (``app.deal``),
    # а не ``deal``, — то есть узел отвечал бы «образов ноль» на контуре, где их
    # 577. Дословно тот же урок, что купил план ``09-21`` картой ``_READBACK``,
    # выписанной по номеру ревизии.
    #
    # Считаются СДЕЛКИ БЕЗ ОБРАЗА, а не образы: ``audit.change_log`` не
    # убирается и убираться не может (``D-15``), поэтому счёт образов несёт
    # историю прошлых прогонов, а «ноль сирот» — утверждение только про
    # сегодняшний контур.
    orphans = owner.execute(
        "select d.id from app.deal d"
        " where d.tenant_id = %s"
        "   and not exists (select 1 from audit.change_log c"
        "                    where c.tenant_id = d.tenant_id and c.table_name = 'app.deal'"
        "                      and c.op = 'I' and c.row_id = d.id)",
        (tenant,),
    ).fetchall()
    assert orphans == [], (
        f"у {len(orphans)} сделок нет before/after-образа — откатить их generic-механизмом нечем"
    )


# ---------------------------------------------------------------------------
# Раскладка НЕРОВНАЯ — иначе приёмка плотности мерит средний случай
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_exactly_one_stage_of_the_board_is_empty(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Ровно одна стадия пуста — состояние 2 Экрана 34.

    «Хотя бы одна» было бы слабее и зеленело бы на контуре, где пусты пять из
    шести: такой набор не отличал бы пустую колонку от пустой доски.
    """
    empty = [
        (position, name)
        for position, name, count in _by_stage(owner, seeded_with_deals)
        if count == 0
    ]
    assert len(empty) == 1, f"пустых стадий {len(empty)}, а объявлена одна: {empty}"


@pytest.mark.slow
@pytest.mark.db
def test_the_spread_across_stages_is_uneven(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Сделок на стадиях РАЗНОЕ число.

    Ровная раскладка прошла бы все узлы выше и сделала бы пункты 2–4 приёмки
    плотности замером среднего случая — того самого, против которого пункт 1 и
    написан.
    """
    counts = [count for _, _, count in _by_stage(owner, seeded_with_deals)]
    assert len(set(counts)) > 1, f"на каждой стадии по {counts[0]} сделок — раскладка ровная"


@pytest.mark.slow
@pytest.mark.db
def test_some_deals_have_no_amount_and_some_carry_a_second_currency(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Состояния 4 и 5 Экрана 34 имеют материал.

    Без сделок БЕЗ суммы третья строка шапки колонки («у {3} сумма не указана»)
    непроверяема; без второй валюты правило «сегментов столько, сколько валют»
    зелено у реализации, которая складывает всё подряд.
    """
    tenant = seeded_with_deals
    rows = owner.execute(
        "select currency, count(*) from app.deal where tenant_id = %s group by currency",
        (tenant,),
    ).fetchall()
    by_currency = {None if row[0] is None else str(row[0]): int(row[1]) for row in rows}
    assert by_currency.get(None, 0) > 0, f"сделок без суммы нет: {by_currency}"
    assert len([code for code in by_currency if code is not None]) >= 2, (
        f"валюта в контуре одна: {by_currency}"
    )


@pytest.mark.slow
@pytest.mark.db
def test_the_second_currency_is_not_trapped_on_a_single_stage(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Вторая валюта встречается БОЛЕЕ ЧЕМ НА ОДНОЙ стадии.

    **Узел написан ПОСЛЕ прогона продукта, который нашёл то, чего не нашёл
    соседний узел выше.** Тот считает валюты ПО ТЕНАНТУ и был зелен на контуре,
    где все 96 сделок во второй валюте лежали в ОДНОЙ колонке из пяти: признак
    «каждая пятая — во второй валюте» тождественно совпал с «стадия нулевая»,
    потому что целевых стадий тоже пять. Состояние 5 Экрана 34 («сегментов
    столько, сколько валют») наблюдалось бы ровно на одной колонке, а приёмка
    плотности мерит ДОСКУ.

    Считается по стадиям, а не по тенанту, — ровно то различие, которое соседний
    узел не видел и увидеть не мог.
    """
    tenant = seeded_with_deals
    rows = owner.execute(
        "select s.name, count(*) filter (where d.currency = %s)"
        "  from app.deal d join app.stage s on s.id = d.stage_id and s.tenant_id = d.tenant_id"
        " where d.tenant_id = %s group by s.position, s.name order by s.position",
        (DEAL_SECOND_CURRENCY, tenant),
    ).fetchall()
    carrying = [str(row[0]) for row in rows if int(row[1]) > 0]
    assert len(carrying) > 1, (
        f"вторая валюта лежит только на стадиях {carrying}: шапка колонки с двумя "
        f"сегментами наблюдаема на одной колонке из {len(rows)}"
    )


def test_the_currency_rule_stays_coprime_with_the_number_of_target_stages() -> None:
    """Модуль второй валюты ВЗАИМНО ПРОСТ с числом целевых стадий.

    Это и есть причина, по которой предыдущий узел может быть зелёным, — и
    единственное, что мешает ей сломаться снова: список целевых стадий изменится
    раньше, чем о ней вспомнят. Узел дешёвый и краснеет на арифметике, а не на
    контуре, поэтому ловит правку в тот же прогон, а не в браузере.
    """
    from math import gcd

    from corecrm.seed.generator import _DEAL_SECOND_CURRENCY_EVERY, _deal_target_stages

    targets = len(_deal_target_stages())
    assert gcd(_DEAL_SECOND_CURRENCY_EVERY, targets) == 1, (
        f"модуль второй валюты {_DEAL_SECOND_CURRENCY_EVERY} и число целевых стадий "
        f"{targets} имеют общий делитель: признак валюты совпадёт с признаком стадии, и "
        f"вся вторая валюта соберётся в одной колонке — замер прогона `large` 2026-09-28"
    )


@pytest.mark.slow
@pytest.mark.db
def test_the_days_on_stage_span_from_today_to_longer_than_eighty_seven(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Срок стояния РАЗНЫЙ: от нуля до 87+ дней ОТ ОПОРНОГО «СЕЙЧАС».

    Считается от ``reference_now`` набора, а не от ``now()`` базы, и это
    названное отличие от доски. Доска печатает ``now()::date -
    stage_entered_at::date``, поэтому на контуре, засеянном с умолчанием
    ``DEFAULT_REFERENCE_NOW``, «сегодня» превращается в возраст этого
    умолчания. Узел, написанный от ``now()``, краснел бы каждый день по-новому
    и проверял бы календарь, а не сид.
    """
    tenant = seeded_with_deals
    reference_now = small_test_dataset().reference_now
    rows = owner.execute(
        "select (%s::timestamptz::date - stage_entered_at::date) from app.deal"
        " where tenant_id = %s",
        (reference_now, tenant),
    ).fetchall()
    days = sorted({int(row[0]) for row in rows})
    assert days[0] == 0, f"ни одной сделки «на стадии с сегодня»: {days}"
    assert days[-1] >= 87, (
        f"самая старая сделка стоит {days[-1]} дней — строке «дольше всех» нечего показать"
    )


# ---------------------------------------------------------------------------
# Перенос АГЕНТА со ссылкой на наблюдённый факт
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_some_moves_are_made_by_the_agent_with_a_span_that_really_resolves(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Переносы агента есть, и каждый ссылается на НАБЛЮДЁННЫЙ фрагмент ТОГО ЖЕ клиента.

    Две половины, и вторая не следует из первой: ``span_id``, выдуманный сидом,
    прошёл бы через ``payload`` и умер бы на экране — цитатой, которая никуда не
    ведёт. Здесь ссылка разрешается тем же условием, каким её разрешает команда
    (``deal_move_stage._SPAN_SQL``): фрагмент, субъект, класс записи.
    """
    tenant = seeded_with_deals
    moves = owner.execute(
        "select e.client_id, (e.payload ->> 'span_id')::uuid from public.history_event e"
        " where e.tenant_id = %s and e.tool = %s and e.actor_kind = 'agent'",
        (tenant, MoveDealStage.Meta.name),
    ).fetchall()
    assert moves, (
        "переносов агента в ленте нет: состояние 2 Экрана 35 (`AgentFactRow`) и звено 9 "
        "цепочки критерия 3 смотреть не на чем"
    )
    unresolved = [
        (str(client_id), str(span_id))
        for client_id, span_id in moves
        if span_id is None
        or owner.execute(
            "select 1 from public.content_span"
            " where id = %s and subject_id = %s and record_class = 'observed'",
            (span_id, client_id),
        ).fetchone()
        is None
    ]
    assert unresolved == [], (
        f"ссылки на факт {unresolved} не ведут в наблюдённую историю своего клиента: "
        f"на карточке это цитата, которой нет"
    )


@pytest.mark.slow
@pytest.mark.db
def test_no_human_move_of_the_seed_claims_a_fact(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Человеческий перенос ссылки НЕ несёт — ``D-10-12``, вторая сторона.

    Без этого узла «ссылка обязательна агенту» зелено и у сида, который подаёт
    ссылку всем подряд: расхождение поверхностей перестало бы наблюдаться.
    """
    tenant = seeded_with_deals
    claimed = _scalar(
        owner,
        "select count(*) from public.history_event"
        " where tenant_id = %s and tool = %s and actor_kind = 'human'"
        "   and payload ->> 'span_id' is not null",
        tenant,
        MoveDealStage.Meta.name,
    )
    assert claimed == 0, f"{claimed} человеческих переносов подали ссылку на факт"


@pytest.mark.slow
@pytest.mark.db
def test_the_policy_of_the_contour_is_back_to_the_shipped_default(
    seeded_with_deals: uuid.UUID, owner: psycopg.Connection[TupleRow]
) -> None:
    """Последняя ревизия политики — ДЕФОЛТНАЯ, хотя агент в контуре двигал сделки.

    Проход открывает порог ``deal.move_stage`` продуктовой командой и ЗАКРЫВАЕТ
    обратно. Контур, уехавший заказчику с ``auto`` на переносе сделок, был бы
    молча ослабленным рубежом — то есть ровно тем, против чего названное
    правило ``deny`` и заведено (план ``10-10``).
    """
    tenant = seeded_with_deals
    row = owner.execute(
        "select revision, rules from app.agent_policy where tenant_id = %s"
        " order by revision desc limit 1",
        (tenant,),
    ).fetchone()
    assert row is not None
    revision, rules = int(row[0]), dict(row[1])
    assert revision > 1, "политику никто не двигал — значит агент сделок не переносил"
    assert rules == dict(DEFAULT_POLICY_RULES), (
        f"контур остался с политикой {rules}, а поставка объявляет {dict(DEFAULT_POLICY_RULES)}"
    )


# ---------------------------------------------------------------------------
# Повторный сев
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.db
def test_a_second_seed_lays_the_board_again_instead_of_replaying_the_first(
    migrated_db: str, tmp_path: Path
) -> None:
    """Второй прогон сида кладёт доску ЗАНОВО, а не возвращает исход первого.

    **Узел куплен рассуждением, которое стоило отдельного решения.**
    Идемпотентность шины живёт в ``app.action_log``, а журнал НЕ убирается
    (``D-15``). Ключ, производный только от сделки, на втором прогоне нашёл бы
    строку первого и вернул её исход — не положив ни одной сделки, потому что
    саму строку уборка уже снесла. Контур получился бы с шестью стадиями и
    ПУСТОЙ доской, а прогон был бы зелен. Ключ поэтому производен от ВОРОНКИ,
    которая заводится каждым прогоном заново.
    """
    tenant_id = small_test_dataset().tenant.id
    declared = len(deal_material(small_test_dataset()))
    try:
        for run in (1, 2):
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
                        str(tmp_path / f"anchors.run{run}.json"),
                    ]
                )
                == 0
            )
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                assert (
                    _scalar(conn, "select count(*) from app.deal where tenant_id = %s", tenant_id)
                    == declared
                ), f"после прогона {run} сделок в контуре не {declared}"
                assert (
                    _scalar(
                        conn,
                        "select count(*) from app.pipeline where tenant_id = %s",
                        tenant_id,
                    )
                    == 1
                ), f"после прогона {run} воронок в контуре не одна"
    finally:
        _wipe_seed_tenant(migrated_db, tenant_id)


@pytest.mark.slow
@pytest.mark.db
def test_the_determinism_of_the_board_survives_two_runs(migrated_db: str, tmp_path: Path) -> None:
    """Два прогона кладут КАЖДУЮ сделку на ту же стадию, с той же суммой и той же датой.

    **Узел смотрит на СДЕЛКИ ПОИМЁННО, а не на дайджест целиком**, и это не
    дублирование ``test_two_runs_identical_digest``. Тот сверяет всю карту
    ``_READBACK`` одним числом и краснеет сообщением «содержимое таблиц после
    двух прогонов разное» — верным и бесполезным. Этот называет предмет: какая
    сделка переехала, на какую стадию и с какой датой. Оба нужны: первый ловит
    то, о чём здесь не подумали, второй объясняет то, что первый нашёл.

    Стадия сверяется ПО ИМЕНИ, а не по идентификатору: ``cli.init_pipeline``
    заводит воронку и стадии с ``uuid.uuid4()``, то есть адреса у двух прогонов
    РАЗНЫЕ по построению продукта, а раскладка — та же. Сверка по адресу
    краснела бы всегда и проверяла бы не то.
    """
    tenant_id = small_test_dataset().tenant.id
    snapshots: list[list[tuple[str, ...]]] = []
    try:
        for run in (1, 2):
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
                        str(tmp_path / f"anchors.determinism{run}.json"),
                    ]
                )
                == 0
            )
            with psycopg.connect(migrated_db, autocommit=True) as conn:
                rows = conn.execute(
                    "select d.id::text, s.name, d.title, coalesce(d.amount::text, '-'),"
                    "       coalesce(d.currency, '-'), d.stage_entered_at::text,"
                    "       d.created_at::text"
                    "  from app.deal d join app.stage s"
                    "    on s.id = d.stage_id and s.tenant_id = d.tenant_id"
                    " where d.tenant_id = %s order by d.id",
                    (tenant_id,),
                ).fetchall()
            snapshots.append([tuple(str(value) for value in row) for row in rows])
    finally:
        _wipe_seed_tenant(migrated_db, tenant_id)

    assert snapshots[0], "после прогона сделок нет — сверять нечего"
    moved = [
        (first, second)
        for first, second in zip(snapshots[0], snapshots[1], strict=True)
        if first != second
    ]
    assert moved == [], f"между двумя прогонами разъехались {len(moved)} сделок: {moved[:3]}"


# ---------------------------------------------------------------------------
# Объявления материала: числа, которые снимаются с ПРОГОНА, а не отсюда
# ---------------------------------------------------------------------------


def test_the_large_profile_declares_the_density_minimum_and_a_column_past_the_window() -> None:
    """Профиль ``large`` ОБЪЯВЛЯЕТ ≥ 500 сделок и стадию сверх окна.

    **Узел про ОБЪЯВЛЕНИЕ, и имя у него такое намеренно.** Настоящий прогон
    большого профиля — двести клиентов, двадцать четыре тысячи писем и минуты
    времени; держать его в сьюте значило бы не держать его вовсе. Числа прогона
    продукта лежат в ``10-26-SUMMARY.md``, а здесь стоит то, что можно
    проверить дёшево и что ломается первым при правке профиля.
    """
    from collections import Counter

    from corecrm.seed.generator import build
    from corecrm.seed.profiles import DEFAULT_MASTER_SEED, DEFAULT_REFERENCE_NOW

    material = deal_material(
        build(
            profile=profile_named("large"),
            master_seed=DEFAULT_MASTER_SEED,
            reference_now=DEFAULT_REFERENCE_NOW,
        )
    )
    assert len(material) >= DENSITY_MINIMUM, (
        f"профиль large объявляет {len(material)} сделок, а пункт 1 § Density Acceptance "
        f"требует не меньше {DENSITY_MINIMUM}: пункты 2–4 мерили бы лучший случай"
    )
    biggest = max(Counter(item.stage_index for item in material).values())
    assert biggest > BOARD_WINDOW, (
        f"самая полная стадия несёт {biggest} сделок при окне {BOARD_WINDOW}: колонка "
        f"умещается в окно целиком, и «есть ли за окном ещё» мерить не на чем"
    )


def test_the_etalon_long_titles_are_exactly_the_declared_length() -> None:
    """Эталонные длинные имена — ровно :data:`DEAL_LONG_TITLE_CHARS` знаков.

    Строка, подправленная на одну букву, перестала бы быть эталонной МОЛЧА, и
    медиана карточки (пункт 2 приёмки, 132 ± 20) поехала бы без единого
    красного узла.
    """
    material = deal_material(small_dataset())
    long_titles = {item.title for item in material if len(item.title) > 60}
    assert long_titles, "длинных имён в материале нет — медиану мерить не на чем"
    wrong = {title: len(title) for title in long_titles if len(title) != DEAL_LONG_TITLE_CHARS}
    assert wrong == {}, f"длина эталонных имён разъехалась с объявленной: {wrong}"


def test_the_stub_of_the_missing_agent_moves_names_both_the_cause_and_the_recipe() -> None:
    """Объявление заглушки называет И переменную, И команду починки.

    «Тихих» заглушек нет — правило проекта. Текст без имени переменной не
    называет ПРИЧИНЫ, текст без команды — не называет, что делать; администратор
    свежего контура прочитал бы про отсутствие переносов агента и не узнал бы ни
    того, ни другого.
    """
    assert "CORECRM_AGENT_SHADOW" in DEAL_AGENT_MOVES_ARE_NOT_SEEDED
    assert "CORECRM_AGENT_SHADOW=0 corecrm seed" in DEAL_AGENT_MOVES_ARE_NOT_SEEDED


def test_the_ceiling_notice_names_both_the_cause_and_what_to_do() -> None:
    """Вторая заглушка того же рода — недобор переносов из-за седьмого потолка.

    Причина у неё ДРУГАЯ (история контура, а не конфигурация), и починка другая
    («подождать час либо чистая база»), поэтому текст свой, а не общий с
    shadow-заглушкой: два разных отказа под одной подписью читались бы как один.
    """
    assert "потолок" in DEAL_AGENT_MOVES_HIT_THE_CEILING
    assert "app.action_log" in DEAL_AGENT_MOVES_HIT_THE_CEILING
    assert "час" in DEAL_AGENT_MOVES_HIT_THE_CEILING
    assert DEAL_AGENT_MOVES_HIT_THE_CEILING != DEAL_AGENT_MOVES_ARE_NOT_SEEDED


def test_the_material_never_plans_more_agent_moves_than_the_product_allows() -> None:
    """Материал объявляет агентских переносов НЕ БОЛЬШЕ половины седьмого потолка.

    Число берётся из продукта (``budget.MAX_ACTIONS_PER_HOUR``), а не из
    литерала здесь: два числа в двух местах разъезжаются молча, и разъехались бы
    в сторону падающего сида. Половина, а не весь потолок, — чтобы ДВА прогона
    подряд уложились в скользящий час: узел детерминизма иначе краснел бы по
    часам, а не по данным.
    """
    from corecrm.app.agent.budget import MAX_ACTIONS_PER_HOUR
    from corecrm.seed.generator import DEAL_AGENT_MOVES_MAX, build
    from corecrm.seed.profiles import DEFAULT_MASTER_SEED, DEFAULT_REFERENCE_NOW

    assert DEAL_AGENT_MOVES_MAX * 2 <= MAX_ACTIONS_PER_HOUR
    for name in ("small", "large", "isolation"):
        material = deal_material(
            build(
                profile=profile_named(name),
                master_seed=DEFAULT_MASTER_SEED,
                reference_now=DEFAULT_REFERENCE_NOW,
            )
        )
        planned = sum(1 for item in material if item.by_agent)
        assert planned <= DEAL_AGENT_MOVES_MAX, (
            f"профиль {name} объявляет {planned} агентских переносов при потолке "
            f"{DEAL_AGENT_MOVES_MAX}: сид упёрся бы в `PolicyDenied` на первом же прогоне"
        )
