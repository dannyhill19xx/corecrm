"""Стоимость доски и объявленный порядок: число в докстроке, план на индексе, канарейка.

**Замер — часть докстроки, а не SUMMARY** (``queries/clients.py``, раздел про
``app.can_see``). Узел ниже снимает ``explain (analyze, buffers)`` трижды и
печатает медиану; ЧИСЛО живёт в докстроке ``queries/deals.py`` с составом
контура и датой, и узел утверждает, что раздел там есть. Сравнивать
сегодняшний прогон с записанным числом узел не берётся: машина другая, и
порог приёмки касается КАДРА в браузере (``10-UI-SPEC § Density
Acceptance``, план ``10-26``), а не запроса.

**Контур собран ПРОДУКТОВОЙ командой ``deal.create``, а не вставкой
владельца.** Сид на момент плана сделок не кладёт (план ``10-26``), и
подделывать его нельзя: замер на строках, посаженных SQL'ем руками, меряет
другую таблицу — без строк аудита и ленты, с другим планом. Раскладка по
стадиям — одним ``UPDATE`` владельца: ``deal.move_stage`` требует наблюдённого
фрагмента ленты на КАЖДУЮ сделку (``SPAN_NOT_OF_THIS_CLIENT``), а предмет
замера — чтение доски, не пятьсот переносов. Это записано, а не умолчано.

**Канарейка объявленного порядка СНЯТА планом ``10-12``, и снята С ЗАМЕНОЙ.**
Открытый вопрос 9: порядок колонки обязан быть одним на доске и в выгрузке.
Пока выгрузки не было, узел стоял на ЕДИНСТВЕННОСТИ потребителя
``BOARD_ORDER`` и покраснел ровно тогда, когда второй появился. Теперь
равенство доски и файла утверждается ПОВЕДЕНИЕМ
(``tests/integration/test_export_rls.py``), а здесь остаётся то, чего оно не
видит: порядок объявлен один раз и берётся константой всеми четырьмя местами.
"""

from __future__ import annotations

import ast
import re
import statistics
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest
from httpx import AsyncClient
from psycopg.rows import TupleRow

from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES
from corecrm.app.queries import deals as subject
from corecrm.app.queries.deals import DEFAULT_WINDOW
from tests.integration import (
    test_agent_metrics,
    test_auth,
    test_bus,
    test_history_search,
    test_stage_commands,
)

Contour = test_auth.Contour
Person = test_auth.Person
login = test_auth.login

app_role_url = test_auth.app_role_url
client = test_auth.client
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
send = test_bus.send

pipelines = test_stage_commands.pipelines
seed_pipeline = test_stage_commands.seed_pipeline
seed_stages = test_stage_commands.seed_stages
action_rows = test_stage_commands.action_rows
a_client_of = test_agent_metrics.a_client_of
app_conn = test_history_search.app_conn
as_person = test_history_search._as

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Не менее пятисот сделок на шести стадиях — порядок, названный планом.
DEALS: Final = 500

#: Двадцать карточек менеджера и пять администратора: менеджер видит 400 из
#: 500, то есть скоуп на замере РАБОТАЕТ, а не проходит насквозь.
MINE_CARDS: Final = 20
THEIRS_CARDS: Final = 5

#: Ключ индекса доски (ревизия ``0036``).
BOARD_INDEX: Final = "deal_board_idx"

SRC: Final = Path(__file__).resolve().parents[2] / "src" / "corecrm"

# ---------------------------------------------------------------------------
# Контур: 6 стадий, 500 сделок через deal.create, раскладка по стадиям
# ---------------------------------------------------------------------------


@pytest.fixture
async def big_board(
    client: AsyncClient, pipelines: Contour, owner: psycopg.Connection[TupleRow]
) -> uuid.UUID:
    pipeline_id = seed_pipeline(owner, pipelines)
    stages = seed_stages(owner, pipelines, pipeline_id, DEFAULT_STAGE_NAMES)
    cards = [
        a_client_of(owner, pipelines, pipelines.manager.user_id, short_name=f"Моя {index}")
        for index in range(MINE_CARDS)
    ] + [
        a_client_of(owner, pipelines, pipelines.admin.user_id, short_name=f"Чужая {index}")
        for index in range(THEIRS_CARDS)
    ]
    await login(client, pipelines.admin)
    for index in range(DEALS):
        payload: dict[str, Any] = {
            "deal_id": str(uuid.uuid4()),
            "client_id": str(cards[index % len(cards)]),
            "title": f"Поставка {index}",
        }
        if index % 5:
            payload["amount"] = f"{1000 + index}.{index % 100:02d}"
            payload["currency"] = "USD" if index % 3 == 0 else "RUB"
        answer = await send(client, "deal.create", payload, key=f"board-cost-{index}")
        assert answer.status_code == 200, answer.text

    # Раскладка по шести стадиям и разнесение дат входа — владельцем (довод в
    # докстроке модуля). `stage_entered_at` разнесён по часам, чтобы порядок
    # окна был содержательным, а не тай-брейком по id.
    stage_ids = [stages[name] for name in DEFAULT_STAGE_NAMES]
    owner.execute(
        "update app.deal as d"
        "   set stage_entered_at = now() - (s.n * interval '1 hour')"
        "  from (select id, row_number() over (order by created_at, id) as n"
        "          from app.deal where tenant_id = %s) as s"
        " where d.id = s.id",
        (pipelines.tenant_id,),
    )
    for offset, stage_id in enumerate(stage_ids):
        owner.execute(
            "update app.deal as d set stage_id = %s"
            "  from (select id, row_number() over (order by created_at, id) as n"
            "          from app.deal where tenant_id = %s) as s"
            " where d.id = s.id and (s.n %% %s) = %s",
            (stage_id, pipelines.tenant_id, len(stage_ids), offset),
        )
    # Статистика — иначе планировщик судит о пятистах строках по пустой таблице.
    owner.execute("analyze app.deal")
    owner.execute("analyze public.client")
    return pipeline_id


#: Сколько строк добавляет укрупнение. С ними таблица — порядка семидесяти
#: страниц, и предикат окна СЕЛЕКТИВЕН: на пятистах (семь страниц)
#: планировщик честно выбирает ``Seq Scan`` + top-N сортировку, потому что
#: прочитать семь страниц дешевле, чем ходить по индексу, — тот же эффект,
#: что у ``test_history_search.bulk`` на трёх письмах.
BULK: Final = 5_000


@pytest.fixture
def bulk_board(pipelines: Contour, owner: psycopg.Connection[TupleRow]) -> uuid.UUID:
    """Пять тысяч строк владельцем — ТОЛЬКО для узла формы плана, как ``history_search.bulk``.

    Пять тысяч ``deal.create`` по HTTP стоили бы минут; узлу формы плана нужны
    не строки аудита, а страницы таблицы и селективный предикат. Замер
    стоимости на этот контур не смотрит — он снимается на продуктовых
    пятистах (``big_board``), и контуры НЕ складываются: каждый потребитель
    ``big_board`` заново кладёт пятьсот сделок по HTTP, и третий заход
    измеренно ронял пул приложения ``PoolTimeout`` на подъёме.
    """
    pipeline_id = seed_pipeline(owner, pipelines)
    seed_stages(owner, pipelines, pipeline_id, DEFAULT_STAGE_NAMES)
    for index in range(MINE_CARDS):
        a_client_of(owner, pipelines, pipelines.manager.user_id, short_name=f"Моя {index}")
    for index in range(THEIRS_CARDS):
        a_client_of(owner, pipelines, pipelines.admin.user_id, short_name=f"Чужая {index}")
    owner.execute(
        "insert into app.deal"
        " (id, tenant_id, client_id, pipeline_id, stage_id, title, amount, currency,"
        "  stage_entered_at)"
        " select gen_random_uuid(), %(tenant)s, cards[1 + g %% cardinality(cards)], %(pipeline)s,"
        "        stages[1 + g %% cardinality(stages)], 'Объём ' || g, (g %% 5) * 1000, 'RUB',"
        "        now() - (g * interval '1 minute')"
        "   from generate_series(1, %(bulk)s) as g,"
        "        (select array_agg(id order by id) as cards"
        "           from public.client where tenant_id = %(tenant)s) as c,"
        "        (select array_agg(id order by position) as stages"
        "           from app.stage where pipeline_id = %(pipeline)s) as s",
        {"tenant": pipelines.tenant_id, "pipeline": pipeline_id, "bulk": BULK},
    )
    owner.execute("analyze app.deal")
    owner.execute("analyze public.client")
    return pipeline_id


def _params(window: int = DEFAULT_WINDOW) -> dict[str, Any]:
    return {
        "responsible": None,
        "stage": None,
        "cursor_at": None,
        "cursor_id": None,
        "limit": window + 1,
    }


def _explain(conn: psycopg.Connection[TupleRow], contour: Contour, person: Person, sql: str) -> str:
    """План доски под ролью приложения, со всеми политиками, глазами ``person``."""
    as_person(conn, contour, person)
    rows = conn.execute("explain (analyze, buffers) " + sql, _params()).fetchall()  # type: ignore[arg-type]
    conn.rollback()
    return "\n".join(str(row[0]) for row in rows)


def _execution_ms(plan: str) -> float:
    found = re.search(r"Execution Time: ([\d.]+) ms", plan)
    assert found, plan
    return float(found.group(1))


def _median_ms(
    conn: psycopg.Connection[TupleRow], contour: Contour, person: Person, sql: str
) -> float:
    return statistics.median(_execution_ms(_explain(conn, contour, person, sql)) for _ in range(3))


#: Второй вариант — с ПОВТОРОМ ``app.can_see`` в тексте запроса, дословно
#: предикатом политики ``visibility`` ревизии ``0005``. Подмена обязана
#: состояться ровно один раз: иначе сравнивается не то.
_WITH_CAN_SEE_SQL: Final = subject._BOARD_SQL.replace(
    "     and (%(responsible)s::uuid is null or c.responsible_user_id = %(responsible)s::uuid)",
    "     and app.can_see('client', c.id, c.responsible_user_id)"
    "\n     and (%(responsible)s::uuid is null or c.responsible_user_id = %(responsible)s::uuid)",
)


# ---------------------------------------------------------------------------
# Узлы
# ---------------------------------------------------------------------------


def test_the_can_see_variant_is_a_real_variant() -> None:
    """Прибор: подмена состоялась, и ровно одна."""
    assert _WITH_CAN_SEE_SQL != subject._BOARD_SQL
    assert _WITH_CAN_SEE_SQL.count("app.can_see(") == 1


async def test_the_window_reads_the_board_index_and_does_not_seq_scan_the_deals(
    bulk_board: uuid.UUID,
    pipelines: Contour,
    app_conn: psycopg.Connection[TupleRow],
) -> None:
    """Индекс, заведённый и не используемый, — это порядок, который база сортирует заново.

    Узел краснеет, если план перешёл на ``Seq Scan`` по таблице сделок или
    если окно собирается сортировкой ``top-N heapsort`` под ``Limit`` вместо
    упорядоченного чтения индекса. Измерено: ``Bitmap Index Scan`` по
    ``(tenant_id, stage_id)`` БЕЗ ``pipeline_id`` в условии давал ровно это —
    поэтому воронка в ``visible`` задана скалярным подзапросом (InitPlan), а не
    соединением с CTE: InitPlan планировщик кладёт в ``Index Cond``, соединение
    — нет. Повторная сортировка ``jsonb_agg`` над уже отобранными ``window +
    1`` строками — quicksort в десятки килобайт — законна и остаётся.
    """
    plan = _explain(app_conn, pipelines, pipelines.manager, subject._BOARD_SQL)
    assert re.search(rf"Index Scan (Backward )?using {BOARD_INDEX}", plan), plan
    assert "Seq Scan on deal" not in plan, plan
    assert "top-N heapsort" not in plan, plan


async def test_the_cost_is_measured_and_written_into_the_docstring(
    big_board: uuid.UUID,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    app_conn: psycopg.Connection[TupleRow],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Медиана трёх прогонов обоих вариантов — печатается; число живёт в докстроке модуля.

    Предусловие — часть узла: пятьсот сделок дали пятьсот строк журнала
    (контур продуктовый, не SQL руками) и лежат на шести стадиях. Раздел
    докстроки обязан нести состав контура (сделок, стадий, видимых), дату,
    медиану в миллисекундах и отношение «JOIN против повтора ``app.can_see``».
    Если отношение окажется иным, чем 2,4–4,8 у списка клиентов, это ФАКТ, а
    не расхождение: у доски другой план.
    """
    assert action_rows(owner, pipelines) >= DEALS, "контур собран не продуктовой командой"
    laid = owner.execute(
        "select count(distinct stage_id) from app.deal where tenant_id = %s",
        (pipelines.tenant_id,),
    ).fetchone()
    assert laid is not None and int(laid[0]) == len(DEFAULT_STAGE_NAMES)

    joined = _median_ms(app_conn, pipelines, pipelines.manager, subject._BOARD_SQL)
    repeated = _median_ms(app_conn, pipelines, pipelines.manager, _WITH_CAN_SEE_SQL)
    with capsys.disabled():
        # Печать мимо перехвата pytest — ТОЛЬКО ASCII (D-10-24, гейт
        # `tests/boundary/test_console_encoding.py`). Довод замером: `×` (U+00D7)
        # ронял ПОЛНЫЙ прогон на консоли cp1251 (`UnicodeEncodeError: 'charmap'
        # codec can't encode character '×'`), а изолированно тот же узел был
        # зелен; кириллица подписей так же уронила бы прогон на консоли, где её
        # нет (cp437, ascii). Узел, падающий от того, КУДА он печатает, перестаёт
        # быть прибором. Смысл строки прежний: сделок, стадий, видимых карточек;
        # медианы в мс; отношение «повтор app.can_see / JOIN». В докстроках
        # не-ASCII допустим: их никто не выводит.
        print(
            f"\n[board cost] {DEALS} deals, {len(DEFAULT_STAGE_NAMES)} stages, "
            f"visible {DEALS * MINE_CARDS // (MINE_CARDS + THEIRS_CARDS)}: "
            f"join {joined:.2f} ms, repeated app.can_see {repeated:.2f} ms, "
            f"ratio {repeated / joined:.2f}x ({datetime.now(UTC).date()})"
        )

    doc = subject.__doc__ or ""
    section = doc.split("**Замер")
    assert len(section) == 2, "раздела «Замер» в докстроке модуля нет"
    text = section[1]
    for word in ("сделок", "стадий", "видим", "мс", "app.can_see", "раз", "202"):
        assert word in text, f"в разделе замера нет «{word}»"
    assert re.search(r"\d+[.,]\d+ мс", text), "медиана не записана числом с долями миллисекунды"
    assert BOARD_INDEX in text, "раздел не называет индекс, по которому идёт окно"


def test_the_declared_order_is_read_by_the_export_and_not_rewritten_by_it() -> None:
    """КАНАРЕЙКА ``10-09`` СНЯТА ЗДЕСЬ, и на её месте — утверждение о ЧЕТЫРЁХ.

    Канарейка требовала, чтобы у ``BOARD_ORDER`` был ровно один
    ФАЙЛ-потребитель, и текст её называл план-владельца — ``10-12``. Выгрузка
    доски приехала, потребителей стало два файла (``app/queries/deals.py`` и
    упоминание в докстроке ``api/deals.py``), и канарейка выполнила ровно то,
    ради чего стояла: покраснела на появлении второго.

    **Снимается она ВМЕСТЕ С ЗАМЕНОЙ, а не вместо неё.** Замена —
    ``tests/integration/test_export_rls.py::
    test_the_order_of_the_export_equals_the_order_of_the_board``: доска и файл
    сравниваются ПОСЛЕДОВАТЕЛЬНОСТЯМИ на сорока сделках, перемешанных
    намеренно. Канарейка, снятая без замены, снимает и правило.

    Здесь остаётся то, чего поведенческий узел не видит: порядок ОБЪЯВЛЕН
    ОДИН РАЗ и берётся константой всеми четырьмя местами — окно доски, её
    агрегат, агрегат блока Экрана 35 и ``order by`` выгрузки. Выгрузка,
    написавшая свой ``order by`` теми же словами, дала бы зелёный
    поведенческий узел и второе место жительства правила.
    """
    tree = ast.parse((SRC / "app/queries/deals.py").read_text(encoding="utf-8"))
    uses = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and node.id == "BOARD_ORDER"
        and isinstance(node.ctx, ast.Load)
    ]
    assert len(uses) == 4, (
        "порядок обязан стоять в окне доски, в её агрегате, в агрегате блока "
        "Экрана 35 и в выгрузке — ровно четырежды"
    )
    export = (SRC / "app/queries/deals.py").read_text(encoding="utf-8")
    export = export.split("_DEAL_EXPORT_SQL", 1)[1]
    assert "{BOARD_ORDER}" in export, "выгрузка написала свой порядок словами"
