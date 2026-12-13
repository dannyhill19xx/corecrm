"""``corecrm pipeline init``: дефолтная воронка ПРОДУКТОВОЙ цепочкой, ровно один раз.

Три предмета, и ни один не выводится из другого:

1. **Шесть generic-названий живут НА СЕРВЕРЕ** (``app/deals/stages.py``) и ни
   одно не является вокабуляром заказчика. Шесть — предпосылка приёмки
   плотности (``10-UI-SPEC § Density Acceptance``, п. 1: «не меньше 500 сделок
   на 6 стадий»). Литерал во фронтенде был бы ровно тем, на чём краснеет
   ``PLAT-05``.
2. **Воронку заводит ``pipeline.create``, стадии — ``stage.create``, обе через
   шину, а не ``INSERT``.** Гейт «не вставляет сам» зелен и у прохода, который
   не делает НИЧЕГО, поэтому обязательна вторая половина: «зовёт ОБЕ команды по
   имени», «отправляет КАЖДУЮ через ``execute``» и «у прохода есть вызывающий в
   продукте». Форма — ``tests/boundary/test_seed_call_path.py``; приборы взяты
   оттуда ИМПОРТОМ, а не копией. **Проба срывом:** подмена вызова команды на
   ``insert into app.stage`` красит узел цепочки именем отсутствующего вызова.
   До плана ``11-07`` строку воронки проход вставлял сам — объявленным
   исключением со сроком; срок наступил, исключение СНЯТО, и узел срока
   ИНВЕРТИРОВАН, а не удалён (прецедент ``10-25``).
3. **Идемпотентность:** второй прогон не заводит ни второй воронки, ни вторых
   стадий и выходит нулём. Узлы стоят на ТОЧНОМ числе — одна строка
   ``pipeline.create`` и шесть ``stage.create``: цепочка, зовущая команду один раз
   и дописывающая остальное сама, прошла бы проверку «больше нуля». Образ строки
   воронки принадлежит её действию (``D-10-37``, закрыт планом ``11-07``).

Живые узлы идут через ``cli.main`` ролью приложения — тем же путём, каким
подкоманду запустит сид (``10-26``) и онбординг (фаза 11).
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import re
import uuid
from typing import Final

import psycopg
import pytest
from psycopg.rows import TupleRow
from pydantic import ValidationError

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app.bus import CommandBus, CommandOutcome
from corecrm.app.commands import Reversibility, load_all
from corecrm.app.commands.action_revert import compensations
from corecrm.app.commands.pipeline_create import (
    PIPELINE_EXISTS,
    PIPELINE_NAME_CONTROL_CHARACTER,
    PIPELINE_NAME_EMPTY,
    PIPELINE_NAME_TOO_LONG,
    CreatePipeline,
)
from corecrm.app.deals.stages import (
    DEFAULT_PIPELINE_NAME,
    DEFAULT_STAGE_NAMES,
    STAGE_NAME_MAX,
    validate_name,
)
from corecrm.app.defaults import capabilities_of
from corecrm.domain.access import Role
from corecrm.domain.actor import Actor
from corecrm.domain.ids import TenantId, UserId
from corecrm.settings import get_settings
from tests.boundary.test_seed_call_path import _called_names, _product_callers, _strings_of
from tests.boundary.test_vocabulary import PATTERN as BANNED_VOCABULARY
from tests.integration import test_auth, test_bus, test_stage_commands

Contour = test_auth.Contour

app_role_url = test_auth.app_role_url
contour = test_auth.contour
domain = test_bus.domain
owner = test_bus.owner
pipelines = test_stage_commands.pipelines
action_rows = test_stage_commands.action_rows
order_of = test_stage_commands.order_of

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Имя прохода в ``cli.py``. Переименование обязано краснеть здесь, а не молча
#: выключать гейт: узел, не нашедший свой дом, ничего не проверяет.
PASS_NAME: Final = "init_pipeline"

#: Что проход обязан звать — конструкторы команд ``pipeline.create`` и
#: ``stage.create``. По имени класса, потому что через шину едет ОБЪЕКТ команды,
#: а не строка.
CHAIN_CALLS: Final[tuple[str, ...]] = ("CreatePipeline", "CreateStage")

#: Вставка стадии ИЛИ воронки мимо шины — то, чего в проходе быть не может.
#:
#: **Расширено до ``app.pipeline`` 2026-11-04 планом ``11-07``** — в день, когда
#: объявленное исключение для строки воронки (план ``10-05``, срок «онбординг
#: фазы 11») СНЯТО командой ``pipeline.create``. До этого дня вставка воронки
#: была законной, и запрет держал одну таблицу; после него обе таблицы — под
#: одним выражением, и возврат вставки воронки краснит этот же узел.
FORBIDDEN_INSERT: Final = re.compile(r"insert\s+into\s+app\.(?:stage|pipeline)\b", re.IGNORECASE)

#: Как докстрока прохода объявляет исключение СНЯТЫМ. Прежняя редакция («снимается
#: онбордингом») ему не отвечает: срок и исполнение — разные утверждения.
LIFTED: Final = re.compile(r"исключение[^.]*\bснято", re.IGNORECASE)

EXPECTED_STAGES: Final = 6


def _pass_node() -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(inspect.getsource(cli))
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == PASS_NAME
    ]
    assert len(found) == 1, (
        f"в cli.py ровно один проход `{PASS_NAME}` ожидался, найдено {len(found)}"
    )
    return found[0]


# ---------------------------------------------------------------------------
# 1. Шесть generic-названий на сервере
# ---------------------------------------------------------------------------


def test_six_generic_names_live_on_the_server_and_pass_the_name_rule() -> None:
    """Ровно шесть, все разные (и без учёта регистра), каждое проходит ``validate_name``."""
    assert len(DEFAULT_STAGE_NAMES) == EXPECTED_STAGES, DEFAULT_STAGE_NAMES
    assert len({name.lower() for name in DEFAULT_STAGE_NAMES}) == EXPECTED_STAGES
    for name in DEFAULT_STAGE_NAMES:
        assert validate_name(name) == name, name
    assert validate_name(DEFAULT_PIPELINE_NAME) == DEFAULT_PIPELINE_NAME


def test_no_default_name_is_customer_vocabulary() -> None:
    """PLAT-05 на самом списке, а не только на дереве: тем же шаблоном, что сканер."""
    offenders = [
        name
        for name in (*DEFAULT_STAGE_NAMES, DEFAULT_PIPELINE_NAME)
        if BANNED_VOCABULARY.search(name)
    ]
    assert offenders == [], offenders


def test_the_default_names_are_russian_words() -> None:
    """Ни одного англицизма латиницей: названия читает русскоязычный экран."""
    latin = [name for name in DEFAULT_STAGE_NAMES if re.search(r"[A-Za-z]", name)]
    assert latin == [], latin


# ---------------------------------------------------------------------------
# 2. Продуктовая цепочка — обе половины
# ---------------------------------------------------------------------------


def test_pipeline_create_is_registered_with_its_decisions() -> None:
    """``pipeline.create`` есть в реестре, и решения ``Meta`` — ровно те, что записаны.

    Компенсации нет — утверждается, а не умалчивается: обратное к заведению
    воронки — архивация, и архивировать ЕДИНСТВЕННУЮ воронку значит убрать доску.
    """
    registry = load_all()
    assert "pipeline.create" in registry, "команды pipeline.create нет: воронку кладёт вставка"
    meta = registry["pipeline.create"].Meta
    assert meta.surfaces == frozenset({"api"}), sorted(meta.surfaces)
    assert meta.capability == "pipeline:create", meta.capability
    assert meta.authorize is None
    assert meta.reversibility is Reversibility.COMPENSATABLE, meta.reversibility
    assert (meta.subject.kind, meta.subject.field) == ("pipeline", "pipeline_id"), meta.subject
    assert meta.idempotency == "required"
    assert "pipeline.create" not in compensations()


def test_the_pipeline_name_follows_the_stage_rule_in_words_about_the_pipeline() -> None:
    """Правило — функция стадии (тот же ``CHECK`` ``0035``); тексты отказа — о воронке."""
    pipeline_id = uuid.uuid4()
    assert CreatePipeline(pipeline_id=pipeline_id, name="  Продажи  ").name == "Продажи"
    exactly = "Я" * STAGE_NAME_MAX
    assert CreatePipeline(pipeline_id=pipeline_id, name=exactly).name == exactly
    for name, text in (
        ("   ", PIPELINE_NAME_EMPTY),
        (exactly + "Я", PIPELINE_NAME_TOO_LONG),
        ("Про\tдажи", PIPELINE_NAME_CONTROL_CHARACTER),
    ):
        with pytest.raises(ValidationError) as refused:
            CreatePipeline(pipeline_id=pipeline_id, name=name)
        assert text in str(refused.value), (name, str(refused.value))
        assert "стади" not in str(refused.value), f"отказ о воронке говорит о стадии: {refused}"


def test_a_second_live_pipeline_is_refused_by_the_declared_code(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """После прохода вторая воронка ДРУГИМ ключом — ``PIPELINE_EXISTS``, строк воронки одна.

    Без отказа вторая строка с позицией по умолчанию забирала бы доску себе в
    половине случаев (чтение доски берёт первую живую по ``(position, id)``).
    Узел синхронный: проход зовётся через ``cli.main``, а тот поднимает свой цикл.
    """
    assert _run_init(app_role_url, pipelines, monkeypatch) == 0
    admin = Actor(
        kind="human",
        id=UserId(pipelines.admin.user_id),
        tenant=TenantId(pipelines.tenant_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )

    async def _second() -> CommandOutcome | Exception:
        database = Database(min_size=1, max_size=1)
        await database.open()
        try:
            return await CommandBus(database).execute(
                CreatePipeline(pipeline_id=uuid.uuid4(), name="Вторая"),
                admin,
                idempotency_key=f"second-{uuid.uuid4()}",
            )
        except Exception as refusal:  # исход — значение узла, а не авария
            return refusal
        finally:
            await database.close()

    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    try:
        outcome = asyncio.run(_second(), loop_factory=asyncio.SelectorEventLoop)
    finally:
        get_settings.cache_clear()

    assert isinstance(outcome, Exception) and str(outcome) == PIPELINE_EXISTS, repr(outcome)
    assert _pipeline_rows(owner, pipelines) == [(DEFAULT_PIPELINE_NAME, True)]


def _sent_commands(node: ast.AST) -> set[str]:
    """Команды, которые проход ОТПРАВЛЯЕТ: первый аргумент вызова ``….execute(…)``.

    Аргумент — либо сам вызов конструктора (``execute(CreateStage(...), …)``),
    либо имя, которому в проходе присвоен вызов конструктора
    (``command = CreatePipeline(...)``). Нужен потому, что множество
    :func:`_called_names` ОБЩЕЕ на проход: ``execute`` в нём есть, пока шиной
    отправлена хотя бы одна команда, и сборка второй без отправки прошла бы молча.
    Признак не копия приборов ``test_seed_call_path`` — их там нет: это пара
    «собрана → отправлена» на каждую команду.
    """
    constructed: dict[str, str] = {}
    for item in ast.walk(node):
        if (
            isinstance(item, ast.Assign)
            and isinstance(item.value, ast.Call)
            and isinstance(item.value.func, ast.Name)
        ):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    constructed[target.id] = item.value.func.id
    sent: set[str] = set()
    for item in ast.walk(node):
        if not (
            isinstance(item, ast.Call)
            and isinstance(item.func, ast.Attribute)
            and item.func.attr == "execute"
            and item.args
        ):
            continue
        first = item.args[0]
        if isinstance(first, ast.Call) and isinstance(first.func, ast.Name):
            sent.add(first.func.id)
        elif isinstance(first, ast.Name) and first.id in constructed:
            sent.add(constructed[first.id])
    return sent


def test_the_pass_calls_both_commands_by_name_and_sends_each_through_the_bus() -> None:
    """Проход ЗОВЁТ ``CreatePipeline`` и ``CreateStage`` и отправляет КАЖДУЮ через ``execute``.

    Обе половины «цепочкой», и вторая обязательна: «команда собрана, но через
    шину не отправлена». Вторая половина — НА КАЖДУЮ команду: общее «``execute``
    вызывается» осталось бы зелёным у прохода, который собирает
    ``CreatePipeline``, не отправляет её и кладёт воронку как-то ещё.
    """
    node = _pass_node()
    called = _called_names(node)
    missing = [name for name in CHAIN_CALLS if name not in called]
    assert not missing, f"проход не зовёт {missing}: {sorted(called)}"
    assert "execute" in called, "команды собраны, но через шину не отправлена ни одна"
    unsent = sorted(set(CHAIN_CALLS) - _sent_commands(node))
    assert not unsent, (
        f"команда собрана, но через шину не отправлена: {unsent} — ни один вызов execute "
        f"не получает её первым аргументом"
    )


def test_the_pass_inserts_no_stage_and_no_pipeline_itself() -> None:
    """Ни в теле прохода, ни в константах, которыми он пользуется, нет вставки стадии и воронки."""
    node = _pass_node()
    tree = ast.parse(inspect.getsource(cli))
    used = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
    assigned = {
        target.id: item
        for item in tree.body
        if isinstance(item, ast.AnnAssign | ast.Assign)
        for target in ([item.target] if isinstance(item, ast.AnnAssign) else item.targets)
        if isinstance(target, ast.Name)
    }
    texts = _strings_of(node) + [
        text for name in used if name in assigned for text in _strings_of(assigned[name])
    ]
    offenders = [text for text in texts if FORBIDDEN_INSERT.search(text)]
    assert offenders == [], f"проход вставляет в домен сам, мимо шины: {offenders}"


def test_the_forbidden_insert_covers_both_tables() -> None:
    """Канарейка: выражение запрета ловит ОБЕ таблицы и не ловит соседние имена."""
    assert FORBIDDEN_INSERT.search("insert into app.stage (id) values (%s)")
    assert FORBIDDEN_INSERT.search("INSERT  INTO app.pipeline (id, tenant_id, name)")
    assert not FORBIDDEN_INSERT.search("insert into app.pipeline_view (id)")
    assert not FORBIDDEN_INSERT.search("select id from app.pipeline")


def test_the_pass_has_a_product_caller_and_a_subparser() -> None:
    """У прохода есть вызывающий в продукте, и подкоманда разбирается парсером."""
    callers = _product_callers(PASS_NAME)
    assert callers, f"у `{PASS_NAME}` нет ни одного вызывающего в продукте"

    parsed = cli.build_parser().parse_args(["pipeline", "init"])
    assert parsed.func is cli._cmd_pipeline_init
    assert "pipeline" in (cli.__doc__ or ""), "подкоманда не названа в докстроке точки входа"


def test_the_exception_for_the_pipeline_row_is_declared_lifted() -> None:
    """Исключение для строки-воронки СНЯТО и названо снятым — сторож срока сторожит исполнение.

    **Инвертирован планом ``11-07``, а не удалён.** Прежний предмет — «исключение
    объявлено со сроком (фаза 11)» — был формой, а не сутью; суть — «проход не
    пишет в домен мимо шины», и после снятия исключения она выражается СИЛЬНЕЕ:
    докстрока обязана назвать команду, фазу И факт снятия. Удалённый сторож
    оставил бы срок без надзора ровно в день, когда он перестал быть сроком, —
    прецедент ``10-25`` (сторож пункта «Отчёты» инвертирован, а не снят).
    Два утверждения прежней редакции стоят дословно, третье добавлено.
    """
    doc = inspect.getdoc(getattr(cli, PASS_NAME)) or ""
    assert "pipeline.create" in doc, "исключение для строки-воронки не объявлено"
    assert "11" in doc, "срок снятия исключения (фаза 11, онбординг) не назван"
    assert LIFTED.search(doc), (
        "докстрока прохода не объявляет исключение СНЯТЫМ: срок назван, исполнение — нет. "
        "Строку воронки с плана 11-07 кладёт команда pipeline.create"
    )


# ---------------------------------------------------------------------------
# 3. Живые узлы: первый прогон заводит, второй — нет
# ---------------------------------------------------------------------------


def _run_init(app_role_url: str, contour: Contour, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("CORECRM_DATABASE_URL", app_role_url)
    get_settings.cache_clear()
    try:
        return cli.main(
            ["--database-url", app_role_url, "pipeline", "init", "--tenant", str(contour.tenant_id)]
        )
    finally:
        get_settings.cache_clear()


def _ok_rows(conn: psycopg.Connection[TupleRow], contour: Contour, command: str) -> int:
    row = conn.execute(
        "select count(*) from app.action_log"
        " where tenant_id = %s and command = %s and outcome = 'ok'",
        (contour.tenant_id, command),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _stage_create_rows(conn: psycopg.Connection[TupleRow], contour: Contour) -> int:
    return _ok_rows(conn, contour, "stage.create")


def _pipeline_create_rows(conn: psycopg.Connection[TupleRow], contour: Contour) -> int:
    return _ok_rows(conn, contour, "pipeline.create")


def _pipeline_rows(conn: psycopg.Connection[TupleRow], contour: Contour) -> list[tuple[str, bool]]:
    return [
        (str(row[0]), row[1] is None)
        for row in conn.execute(
            "select name, archived_at from app.pipeline where tenant_id = %s order by position, id",
            (contour.tenant_id,),
        )
    ]


def test_the_first_run_creates_the_pipeline_and_six_stages_through_the_bus(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Одна воронка, шесть стадий по списку, одна ``pipeline.create`` и шесть ``stage.create``.

    Строку воронки с плана ``11-07`` кладёт команда — значит строк журнала за
    прогон ровно ``EXPECTED_STAGES + 1``, и ни одной сверх: проход, дописавший
    строку воронки ещё и вставкой, дал бы вторую воронку, а не седьмую строку.
    """
    before = action_rows(owner, pipelines)

    assert _run_init(app_role_url, pipelines, monkeypatch) == 0

    assert _pipeline_rows(owner, pipelines) == [(DEFAULT_PIPELINE_NAME, True)]
    pipeline_id = owner.execute(
        "select id from app.pipeline where tenant_id = %s", (pipelines.tenant_id,)
    ).fetchone()
    assert pipeline_id is not None
    assert order_of(owner, pipeline_id[0]) == [
        (name, position) for position, name in enumerate(DEFAULT_STAGE_NAMES, start=1)
    ]
    assert _stage_create_rows(owner, pipelines) == EXPECTED_STAGES
    assert _pipeline_create_rows(owner, pipelines) == 1
    assert action_rows(owner, pipelines) - before == EXPECTED_STAGES + 1

    printed = capsys.readouterr().out
    assert str(EXPECTED_STAGES) in printed
    for name in DEFAULT_STAGE_NAMES:
        assert name in printed, f"имя стадии не напечатано: {name}"


def test_the_pipeline_row_image_belongs_to_the_pipeline_create_action(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``D-10-37`` закрыт для ``app.pipeline``: образ строки воронки принадлежит её действию.

    Образ вставки ``audit.change_log`` строки ``app.pipeline`` — ОДИН, и его
    ``action_id`` РАВЕН ``id`` единственной строки ``action_log`` команды
    ``pipeline.create`` этого контура. Равенством, а не «не пусто»: образ,
    привязанный к чужому действию (например, к первой ``stage.create``), тоже не
    пуст. До плана ``11-07`` проход вставлял строку сам, и образ ложился с
    ПУСТЫМ ``action_id`` — событие, которого никто не совершал.
    """
    assert _run_init(app_role_url, pipelines, monkeypatch) == 0

    pipeline = owner.execute(
        "select id from app.pipeline where tenant_id = %s", (pipelines.tenant_id,)
    ).fetchone()
    assert pipeline is not None
    journal = [
        int(row[0])
        for row in owner.execute(
            "select id from app.action_log"
            " where tenant_id = %s and command = 'pipeline.create' and subject_id = %s",
            (pipelines.tenant_id, pipeline[0]),
        ).fetchall()
    ]
    images = [
        (str(row[0]), None if row[1] is None else int(row[1]))
        for row in owner.execute(
            "select op, action_id from audit.change_log"
            " where table_name = 'app.pipeline' and row_id = %s order by id",
            (pipeline[0],),
        ).fetchall()
    ]
    assert len(journal) == 1 and images == [("I", journal[0])], (
        f"образы строки воронки: {images}; строки журнала pipeline.create: {journal}. "
        f"Ожидался ровно один образ вставки, принадлежащий ровно этому действию: пустой "
        f"action_id — событие, которого никто не совершал (D-10-37)"
    )


def test_a_contour_wiped_and_laid_again_gets_a_new_pipeline_and_not_a_spent_key(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Журнал переживает стирание контура — ключ воронки обязан это переживать тоже.

    Сид стирает контур (``loader.wipe_tenant``) и заводит тот же тенант заново, а
    ``action_log`` бессрочен и стиранием не трогается. Ключ «контур + имя»
    отвечал бы второму прогону исходом доставки, чьей воронки больше нет, —
    замер плана ``11-07``: сид падал на втором прогоне. Поколение в ключе
    (число успешных ``pipeline.create`` контура) делает второй прогон новой
    доставкой: одна живая воронка, две строки ``pipeline.create`` в журнале.
    """
    assert _run_init(app_role_url, pipelines, monkeypatch) == 0
    for table in ("app.stage", "app.pipeline"):
        owner.execute(f"delete from {table} where tenant_id = %s", (pipelines.tenant_id,))

    assert _run_init(app_role_url, pipelines, monkeypatch) == 0

    assert _pipeline_rows(owner, pipelines) == [(DEFAULT_PIPELINE_NAME, True)]
    assert _pipeline_create_rows(owner, pipelines) == 2
    assert _stage_create_rows(owner, pipelines) == 2 * EXPECTED_STAGES


def test_the_second_run_creates_nothing_and_exits_zero(
    app_role_url: str,
    pipelines: Contour,
    owner: psycopg.Connection[TupleRow],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Идемпотентность: второй прогон — ноль новых строк во всех трёх таблицах и код 0."""
    assert _run_init(app_role_url, pipelines, monkeypatch) == 0
    capsys.readouterr()
    pipelines_after_first = _pipeline_rows(owner, pipelines)
    journal_after_first = action_rows(owner, pipelines)

    assert _run_init(app_role_url, pipelines, monkeypatch) == 0

    assert _pipeline_rows(owner, pipelines) == pipelines_after_first
    assert len(_pipeline_rows(owner, pipelines)) == 1
    assert _stage_create_rows(owner, pipelines) == EXPECTED_STAGES
    assert _pipeline_create_rows(owner, pipelines) == 1
    assert action_rows(owner, pipelines) == journal_after_first
    assert "уже заведена" in capsys.readouterr().out
