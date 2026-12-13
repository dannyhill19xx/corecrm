"""``corecrm tenant configure --slug <имя> --from <файл>`` — критерий 2 целиком (план ``12-15``).

Решения владельца B1 (файл слоя применяется ЧЕРЕЗ ШИНУ, идемпотентно и в аудит), B2, B5; UI-SPEC
фазы 12 § «Поверхность без пикселя», § Copywriting «CLI — ``tenant configure``», P12-20…P12-28.
Уровень файла критерия 19 — ``test_legal_class.py``; строки оператора в любой консоли —
``tests/boundary/test_operator_strings.py``.

Узлы — по форме ``test_tenant_create.py``: контур кладёт ПРОХОД ``create_tenant`` (слаг →
идентификатор, первый администратор), подкоманда идёт через ``cli.main`` прикладной ролью,
числа снимает владелец по адресам контура — ТОЧНЫМИ числами, а не «больше нуля».

* **A1** — свежий контур, полный файл образца: семь частей «применено этим прогоном»,
  напоминание о логотипе под темой, итог «применено частей: 7», новых строк журнала ровно
  столько, сколько напечатано исполненных команд; состояние контура = файл. Шестая часть —
  «Телефония» (план ``12.1-12``): АТС контура, срок хранения, политика копии записи на АТС.
  Седьмая — «Этапы задач» (план ``12.2-05``, решение B3): ``[tasks] stages``, последний —
  финальный.
* **A2** — второй прогон: «уже было так» у всех частей, ноль строк журнала, напоминания нет.
* **A3** — A → B → A: состояние после третьего прогона равно A, у темы три РАЗНЫХ ключа.
* **A4** — любая ошибка (в том числе «контура нет»): код 78, все строки и итог, ни одной
  изменённой строки в семи таблицах.
* **T1** — файл пароля АТС не этого контура (путь формы верен, слаг чужой): отказ проверки по
  базе со строкой, называющей законный путь, — до первой команды, ни одной строки.
* **A5** — живая стадия со сделкой, которой нет в файле: отказ со ссылкой на «Воронку».
* **A6** — база недоступна до первой части (подпроцесс): строка поставки, текста драйвера в
  строках оператора нет, в журнале процесса — есть.
* **A7** — прерванный прогон и его повтор: (а) повтор после остановки достраивает только
  недостающее; (б) повтор, прошедший целиком, пока прерванный стоял, не удваивает ни одной
  строки — ключи поколения общие у двух прогонов, прочитавших одно состояние.
* **A8** — стадии заказчика на свежем контуре: шесть стадий по умолчанию — в архив без
  приёмника, порядок = файл; второй прогон «уже было так». A8б — оставленные стадии плюс
  новая: порядок ставят шаги ``stage.reorder``.
* **A9** — свежий процесс с образцом ``.dist-info`` включает ``sample.check_limit``; без образца —
  код 78 «слой заказчика не установлен».
* **D-12-23** — повтор того же файла после НАСТОЯЩЕГО отката ``0046`` и ``upgrade``: часть слоя
  «применено этим прогоном», ключи пересчитаны, ключ идемпотентности новый.
* **A10** — этапы задач заказчика на свежем контуре: финальный ПЕРЕИМЕНОВАН (тот же
  идентификатор), недостающий рабочий заведён перед финальным, лишний без задач убран, порядок —
  шагами ``task_stage.reorder``; второй прогон «уже было так», ноль строк журнала.
* **A11** — отказы проверки по базе, ни одной строки: рабочий этап с задачами, которого нет в
  файле (с числом задач), имя финального, занятое живым рабочим, регистр, разошедшийся с живым.
* **A12** — контур без этапов: часть кладёт их одной ``task_stage.init``.
* **A13** — повтор того же файла после НАСТОЯЩЕГО отката ``0055`` и ``upgrade``: этапы снова по
  умолчанию, часть «применено этим прогоном», этапы = файл, ключи части новые (форма
  ``D-12-23``).

**Реестры слоя наполняются ТОЛЬКО формой снимка** (``layer_snapshot``: ``reset_layer_registry()``
на входе и выходе — замечание проверки планов фазы 12, п. 1). **Только testcontainers**
(``TEST_DATABASE_URL`` не задан): узлы кладут контуры, откатывают ``0046`` и убирают за собой
продуктовой уборкой ``loader.wipe_tenant``.
"""

from __future__ import annotations

import importlib
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType
from typing import Any, Final

import psycopg
import pytest
from alembic import command as alembic
from psycopg.rows import TupleRow

from corecrm import cli
from corecrm.adapters.db.uow import Database
from corecrm.app import layer
from corecrm.app.deals.stages import DEFAULT_STAGE_NAMES
from corecrm.app.tenants.onboarding import contour_id_for
from corecrm.app.theme import rules
from corecrm.app.theme.rules import validate_accent
from corecrm.settings import get_settings
from tests.integration import test_auth, test_tenant_create
from tests.one_shot_screen_support import (
    DRIVER_WORDS,
    SHOWN_DIR,
    UNREACHABLE_DSN,
    child_cli,
    journal_events,
    journal_files,
    screen_lines,
)
from tests.unit import test_image_header as logos
from tests.unit.test_consumer_layer_start import clean_env
from tests.unit.test_layer_loader import Layer, install, layer_snapshot, sample_files

app_role_url = test_auth.app_role_url
database = test_tenant_create.database
laid = test_tenant_create.laid
owner = test_tenant_create.owner
_pass = test_tenant_create._pass

pytestmark = [pytest.mark.slow, pytest.mark.db]

#: Модули прохода — импортом во время узла: до них узлы краснеют своим отказом, а не ошибкой
#: сборки модуля.
PASS_MODULE: Final = "corecrm.app.tenants.configure"
FILE_MODULE: Final = "corecrm.app.tenants.configure_file"

PREFIX: Final = "tenant configure: "
SAMPLE_TOOL: Final = "sample.check_limit"
SAMPLE_CANONICALIZER: Final = "sample.phone_ru"
TOOLS_POINT: Final = EntryPoint(
    name="sample", value="tests.fixtures.sample_layer.tools", group=layer.TOOLS_GROUP
)
CANONICALIZE_POINT: Final = EntryPoint(
    name=SAMPLE_CANONICALIZER,
    value="tests.fixtures.sample_layer.canonicalize:phone_ru",
    group=layer.CANONICALIZE_GROUP,
)

#: Ревизия ДО ключа сравнения — откат ``0046`` (``D-12-19``/``D-12-23``).
BEFORE_KEY: Final = "0045_tenant_config"

#: Темы A и B — обе проходят правила (сверено узлом ниже).
THEME_A: Final = (("#2d5bd1", "#ffffff"), ("#7aa5ff", "#111111"))
THEME_B: Final = (("#174ea6", "#ffffff"), ("#8ab4f8", "#111111"))
#: Стадии заказчика — ни одна не совпадает со стадиями по умолчанию: все шесть уходят в
#: архив, заводятся три, перестановок ноль (узел перестановок — A8б).
STAGES: Final = ("Заявка", "Счёт", "Отгрузка")

#: Этапы задач образца. Свежий контур несёт четыре по умолчанию (онбординг, план ``12.2-05``):
#: «Новая» и «В работе» остаются, «На проверке» (ноль задач) убирается, финальный «Готово»
#: переименовывается в «Сделано» — две команды, перестановок ноль (узел шагов — A10).
TASK_STAGES: Final = ("Новая", "В работе", "Сделано")
TASK_STAGE_STEPS: Final = 2

#: Восемь таблиц, где файл мог бы оставить след, — сверка «до и после» (A4, A5, T1, A11).
TOUCHED: Final[tuple[str, ...]] = (
    "app.action_log",
    "app.tenant_config",
    "app.tenant_logo",
    "app.messenger_channel",
    "app.stage",
    "app.agent_policy",
    "app.telephony_config",
    "app.task_stage",
)

#: Телефония образца: АТС контура и срок хранения; политика копии — умолчание владельца.
NOTICE: Final = "Разговор записывается для контроля качества"
PBX_HOST: Final = "pbx.contour.invalid"

TIMEOUT_SECONDS: Final = 120


def _pass_module() -> ModuleType:
    return importlib.import_module(PASS_MODULE)


@contextmanager
def _sample_in_process() -> Iterator[None]:
    """Образец слоя в реестре процесса — формой снимка (``12-11``)."""
    with layer_snapshot():
        layer.load_layer([TOOLS_POINT, CANONICALIZE_POINT])
        yield


# ---------------------------------------------------------------------------
# Файл
# ---------------------------------------------------------------------------


def _theme(theme: tuple[tuple[str, str], tuple[str, str]], *, logo: bool) -> str:
    (light, light_text), (dark, dark_text) = theme
    head = '[theme]\nlogo = "brand/logo.png"\n\n' if logo else ""
    return (
        f'{head}[theme.light]\naccent = "{light}"\naccent_foreground = "{light_text}"\n\n'
        f'[theme.dark]\naccent = "{dark}"\naccent_foreground = "{dark_text}"\n\n'
    )


def _stages(names: tuple[str, ...]) -> str:
    return "[pipeline]\nstages = [" + ", ".join(f'"{name}"' for name in names) + "]\n\n"


def _tasks(names: tuple[str, ...]) -> str:
    return "[tasks]\nstages = [" + ", ".join(f'"{name}"' for name in names) + "]\n\n"


def _policy(task_mode: str) -> str:
    return (
        '[agent_policy]\ndefault_mode = "deny"\npaused = false\n'
        f'[agent_policy.rules]\n"task.create" = "{task_mode}"\n\n'
    )


def _layer(*tools: str, canonicalize: str | None = None) -> str:
    listed = ", ".join(f'"{tool}"' for tool in tools)
    named = "" if canonicalize is None else f'identity_canonicalize = "{canonicalize}"\n'
    return f"[layer]\ntools = [{listed}]\n{named}\n"


def _telephony(slug: str) -> str:
    """Раздел телефонии с АТС; файл пароля — по слагу контура (``/run/secrets/ari/<слаг>``)."""
    return (
        f'[telephony]\nnotice_text = "{NOTICE}"\nretention_days = 90\n'
        f'pbx_host = "{PBX_HOST}"\npbx_port = 8088\npbx_app = "corecrm"\n'
        f'pbx_username = "corecrm-ari"\npbx_password_file = "/run/secrets/ari/{slug}"\n\n'
    )


def _telephony_row(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> tuple[Any, ...]:
    row = conn.execute(
        "select notice_text, retention_days, pbx_host, pbx_port, pbx_app, pbx_username,"
        " pbx_password_file, keep_copy_on_pbx from app.telephony_config where tenant_id = %s",
        (contour_id,),
    ).fetchone()
    assert row is not None, "строки телефонии у контура нет"
    return tuple(row)


def _file(directory: Path, text: str, name: str = "tenant.toml") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "brand").mkdir(exist_ok=True)
    (directory / "brand" / "logo.png").write_bytes(logos.png(112, 24))
    path = directory / name
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _sample_file(directory: Path, slug: str) -> Path:
    """Полный файл образца: класс, тема с логотипом, стадии, политика, слой, телефония, этапы."""
    return _file(
        directory,
        "regulated_41fz = true\n\n"
        + _theme(THEME_A, logo=True)
        + _stages(STAGES)
        + _policy("auto")
        + _layer(SAMPLE_TOOL, canonicalize=SAMPLE_CANONICALIZER)
        + _telephony(slug)
        + _tasks(TASK_STAGES),
    )


# ---------------------------------------------------------------------------
# Прогон и счёт
# ---------------------------------------------------------------------------


def _run(url: str, monkeypatch: pytest.MonkeyPatch, slug: str, path: Path) -> int:
    monkeypatch.setenv("CORECRM_DATABASE_URL", url)
    monkeypatch.delenv("CORECRM_CONFIGURE_SHOWN_PATH", raising=False)
    get_settings.cache_clear()
    try:
        return cli.main(
            ["--database-url", url, "tenant", "configure", "--slug", slug, "--from", str(path)]
        )
    finally:
        get_settings.cache_clear()


def _lines(text: str) -> list[str]:
    """Строки оператора — с префиксом прохода; строки журнала процесса не в счёт."""
    return [line[len(PREFIX) :] for line in text.splitlines() if line.startswith(PREFIX)]


def _rows(conn: psycopg.Connection[TupleRow], table: str, contour_id: uuid.UUID) -> int:
    schema, name = table.split(".")
    row = conn.execute(
        f'select count(*) from "{schema}"."{name}" where tenant_id = %s',
        (contour_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _counts(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> dict[str, int]:
    return {table: _rows(conn, table, contour_id) for table in TOUCHED}


def _journal(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> int:
    return _rows(conn, "app.action_log", contour_id)


def _live_stages(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            "select name from app.stage where tenant_id = %s and archived_at is null"
            " order by position, id",
            (contour_id,),
        )
    ]


def _live_task_stages(
    conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID
) -> list[tuple[uuid.UUID, str, bool]]:
    """Живые этапы задач контура в порядке доски: идентификатор, имя, финальный ли."""
    return [
        (uuid.UUID(str(row[0])), str(row[1]), bool(row[2]))
        for row in conn.execute(
            "select id, name, is_final from app.task_stage where tenant_id = %s"
            " and archived_at is null order by position, id",
            (contour_id,),
        )
    ]


def _task_stage_names(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> list[str]:
    """Имена живых этапов задач по порядку; финальный обязан быть ровно последним."""
    stages = _live_task_stages(conn, contour_id)
    assert [final for _, _, final in stages] == [False] * (len(stages) - 1) + [True], stages
    return [name for _, name, _ in stages]


def _commands_of(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> dict[str, int]:
    """Строки ``ok`` команд этапов задач контура — по имени команды."""
    return {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "select command, count(*) from app.action_log where tenant_id = %s and outcome = 'ok'"
            " and command like 'task_stage.%%' group by command",
            (contour_id,),
        )
    }


def _config(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> tuple[Any, ...] | None:
    row = conn.execute(
        "select regulated_41fz, accent_light, accent_foreground_light, accent_dark,"
        " accent_foreground_dark, logo_sha256, layer_tools, identity_canonicalize"
        " from app.tenant_config where tenant_id = %s",
        (contour_id,),
    ).fetchone()
    return None if row is None else tuple(row)


def _policy_now(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> tuple[Any, ...]:
    row = conn.execute(
        "select paused, default_mode, rules from app.agent_policy where tenant_id = %s"
        " order by revision desc limit 1",
        (contour_id,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def _law_flags(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> dict[str, bool]:
    return {
        str(row[0]): bool(row[1])
        for row in conn.execute(
            "select channel, forbidden_by_law from app.messenger_channel where tenant_id = %s",
            (contour_id,),
        )
    }


def _keys(conn: psycopg.Connection[TupleRow], contour_id: uuid.UUID, part: str) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            "select idempotency_key from app.action_log where tenant_id = %s and outcome = 'ok'"
            " and idempotency_key like %s order by id",
            (contour_id, f"tenant-configure:%:{part}:%"),
        )
    ]


def _lay(url: str, monkeypatch: pytest.MonkeyPatch, laid: list[uuid.UUID]) -> tuple[str, uuid.UUID]:
    """Свежий контур — подкомандой ``tenant create``, тем путём, каким его кладёт поставка."""
    slug = f"c-{uuid.uuid4().hex[:12]}"
    contour_id = contour_id_for(slug)
    laid.append(contour_id)
    created = test_tenant_create._run_cli(url, monkeypatch, *test_tenant_create._cli_args(slug))
    assert created == 0, "контур не лёг"
    return slug, contour_id


async def _contour(database: Database, laid: list[uuid.UUID]) -> tuple[str, uuid.UUID]:
    """Свежий контур — проходом напрямую: для узлов, которые сами идут в цикле событий."""
    slug = f"c-{uuid.uuid4().hex[:12]}"
    contour_id = contour_id_for(slug)
    laid.append(contour_id)
    await _pass(database, slug)
    return slug, contour_id


def test_the_themes_of_the_nodes_pass_the_rules() -> None:
    """Предпосылка A3: обе темы годны — иначе A → B → A проверял бы отказ, а не смену."""
    for theme in (THEME_A, THEME_B):
        (light, light_text), (dark, dark_text) = theme
        section = {
            "light": {"accent": light, "accent_foreground": light_text},
            "dark": {"accent": dark, "accent_foreground": dark_text},
        }
        assert validate_accent(section) == [], theme


# ---------------------------------------------------------------------------
# A1, A2 — полный файл, второй прогон
# ---------------------------------------------------------------------------


def test_a1_a_full_file_lands_in_five_parts_through_the_bus_and_a2_twice_writes_nothing(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """A1 + A2. Семь частей шиной, точное число строк журнала; второй прогон — ноль строк."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    path = _sample_file(tmp_path / "layer", slug)
    before = _journal(owner, contour_id)
    capsys.readouterr()

    with _sample_in_process():
        first_code = _run(app_role_url, monkeypatch, slug, path)
        first = capsys.readouterr()
        after_first = _journal(owner, contour_id)
        second_code = _run(app_role_url, monkeypatch, slug, path)
        second = capsys.readouterr()

    print("A1 stdout:", first.out, "A1 stderr:", first.err, sep="\n")
    print("A2 stdout:", second.out, sep="\n")
    assert first_code == 0, first.err
    lines = _lines(first.out)
    assert lines[0] == f"контур «{slug}», файл {path}", lines
    parts = _pass_module().CONFIGURE_PARTS
    numbered = [line for line in lines if line.startswith("  ")]
    assert [line.strip().split(".", 1)[0] for line in numbered] == [
        str(position) for position in range(1, len(parts) + 1)
    ], numbered
    for line, part in zip(numbered, parts, strict=True):
        assert line.strip().startswith(f"{parts.index(part) + 1}. {part.title} — "), line
        assert line.endswith("— применено этим прогоном"), line
    theme_at = lines.index(numbered[1])
    assert lines[theme_at + 1] == (
        "логотип стоит на панели как есть — проверьте его на тёмном и светлом фоне"
    ), lines
    assert "готово — применено частей: 7, уже было так: 0, не тронуто: 0" in lines, lines
    executed = [line for line in lines if line.startswith("команд шины исполнено: ")]
    assert len(executed) == 1, lines
    count = int(executed[0].split(": ", 1)[1].split(" ", 1)[0])
    expected = 1 + 1 + (len(STAGES) + len(DEFAULT_STAGE_NAMES)) + 1 + 1 + 1 + TASK_STAGE_STEPS
    assert count == expected, f"исполнено {count}, ждали {expected}: {lines}"
    assert after_first - before == count, (
        f"новых строк журнала {after_first - before}, напечатано исполненных {count}"
    )
    assert numbered[0].strip() == (
        "1. Класс по 41-ФЗ — регулируемая организация: Telegram и WhatsApp запрещены правом —"
        " применено этим прогоном"
    ), numbered[0]
    assert numbered[1].strip() == (
        "2. Тема — акцент светлой и тёмной темы, логотип: ширина 112, высота 24 —"
        " применено этим прогоном"
    ), numbered[1]
    assert numbered[4].strip() == (
        "5. Слой заказчика — инструментов включено: 1, канонизация идентичности:"
        " sample.phone_ru — применено этим прогоном"
    ), numbered[4]
    assert numbered[5].strip() == (
        f"6. Телефония — АТС {PBX_HOST}:8088, приложение corecrm, пользователь corecrm-ari;"
        " срок хранения записей, дней: 90; копия записи на АТС: удалять после проверенного"
        " присоединения — применено этим прогоном"
    ), numbered[5]
    assert numbered[6].strip() == (
        "7. Этапы задач — этапов: 3 в порядке файла, финальный: «Сделано», заведено: 0,"
        " убрано: «На проверке» — применено этим прогоном"
    ), numbered[6]
    assert _task_stage_names(owner, contour_id) == list(TASK_STAGES)
    assert _telephony_row(owner, contour_id) == (
        NOTICE,
        90,
        PBX_HOST,
        8088,
        "corecrm",
        "corecrm-ari",
        f"/run/secrets/ari/{slug}",
        False,
    )

    config = _config(owner, contour_id)
    assert config is not None
    assert config[0] is True
    assert config[1:5] == ("#2d5bd1", "#ffffff", "#7aa5ff", "#111111"), config
    assert config[5] is not None and list(config[6]) == [SAMPLE_TOOL]
    assert config[7] == SAMPLE_CANONICALIZER
    assert _law_flags(owner, contour_id) == {"telegram": True, "whatsapp": True}
    assert _live_stages(owner, contour_id) == list(STAGES)
    assert _policy_now(owner, contour_id) == (False, "deny", {"task.create": "auto"})

    assert second_code == 0
    again = _lines(second.out)
    for line in [line for line in again if line.startswith("  ")]:
        assert line.endswith("— уже было так"), line
    assert "готово — применено частей: 0, уже было так: 7, не тронуто: 0" in again, again
    assert "команд шины исполнено: 0 — по строке журнала действий на каждую" in again, again
    assert not any(line.startswith("логотип стоит") for line in again), again
    assert _journal(owner, contour_id) == after_first, "второй прогон написал строки журнала"


# ---------------------------------------------------------------------------
# A3 — A → B → A
# ---------------------------------------------------------------------------


def test_a3_a_then_b_then_a_ends_on_a_with_a_new_key_each_time(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A3. Ключ «по содержимому» ответил бы третьему прогону исходом ПЕРВОЙ доставки — и контур
    остался бы на B. Поколение даёт третий ключ, и третий прогон применяется."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    file_a = _file(
        tmp_path / "a", "regulated_41fz = true\n\n" + _theme(THEME_A, logo=False) + _policy("auto")
    )
    file_b = _file(
        tmp_path / "b", "regulated_41fz = false\n\n" + _theme(THEME_B, logo=False) + _policy("gate")
    )
    a_state = (True, ("#2d5bd1", "#ffffff", "#7aa5ff", "#111111"), "auto")
    b_state = (False, ("#174ea6", "#ffffff", "#8ab4f8", "#111111"), "gate")
    for path, wanted in ((file_a, a_state), (file_b, b_state), (file_a, a_state)):
        assert _run(app_role_url, monkeypatch, slug, path) == 0
        config = _config(owner, contour_id)
        assert config is not None
        policy = _policy_now(owner, contour_id)
        seen = (config[0], config[1:5], policy[2]["task.create"])
        assert seen == wanted, f"после прогона {path.parent.name}: {seen}, ждали {wanted}"
        flags = _law_flags(owner, contour_id)
        assert flags == {"telegram": wanted[0], "whatsapp": wanted[0]}, flags

    for part in ("legal_class", "theme", "agent_policy"):
        keys = _keys(owner, contour_id, part)
        assert len(keys) == 3 and len(set(keys)) == 3, f"{part}: {keys}"


# ---------------------------------------------------------------------------
# A4, A5 — отказ: всё или ничего
# ---------------------------------------------------------------------------


def test_a4_any_error_refuses_with_all_lines_and_changes_no_row(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """A4. Ошибки файла и «контура нет» — разом, итог, код 78; шесть таблиц не тронуты."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    bad = _file(
        tmp_path / "bad",
        "regulated_41fz = true\ncolour = 1\n\n"
        '[theme.light]\naccent = "#ff×000"\naccent_foreground = "#ffffff"\n'
        '[theme.dark]\naccent = "#7aa5ff"\naccent_foreground = "#111111"\n\n' + _stages(STAGES),
    )
    before = _counts(owner, contour_id)
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, bad) == 78
    refused = capsys.readouterr()
    lines = _lines(refused.err)
    print("A4 stderr:", refused.err, sep="\n")
    assert lines == [
        f"контур «{slug}», файл {bad}",
        "colour: такого ключа в файле конфигурации нет — опечатка или ключ другой версии скелета",
        "theme.light.accent: цвет пишется решёткой и шестью шестнадцатеричными знаками, "
        "например #2d5bd1 — в файле «#ff\\xd7000»",
        "ничего не применено — ошибок в файле: 2",
    ], lines
    assert refused.out == ""
    assert _counts(owner, contour_id) == before

    missing = f"n-{uuid.uuid4().hex[:12]}"
    good = _file(tmp_path / "good", "regulated_41fz = false\n")
    assert _run(app_role_url, monkeypatch, missing, bad) == 78
    both = _lines(capsys.readouterr().err)
    assert both[1] == f"контура «{missing}» нет — проверьте машинное имя", both
    assert both[-1] == "ничего не применено — ошибок в файле: 3", both
    assert _run(app_role_url, monkeypatch, missing, good) == 78
    alone = _lines(capsys.readouterr().err)
    assert alone[1:] == [
        f"контура «{missing}» нет — проверьте машинное имя",
        "ничего не применено — ошибок в файле: 1",
    ], alone
    assert _counts(owner, contour_id_for(missing)) == dict.fromkeys(TOUCHED, 0)


def test_a5_a_live_stage_with_a_deal_missing_from_the_file_is_refused_to_the_pipeline_tab(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """A5. Куда девать сделки, решает человек: строка ведёт на вкладку «Воронка», ноль строк."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    stage = owner.execute(
        "select id, pipeline_id from app.stage where tenant_id = %s and name = %s",
        (contour_id, "Предложение"),
    ).fetchone()
    assert stage is not None
    admin = owner.execute(
        "select u.id from app.app_user u join app.role r on r.id = u.role_id"
        " where u.tenant_id = %s and r.code = 'admin'",
        (contour_id,),
    ).fetchone()
    assert admin is not None
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
        " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
        (client_id, contour_id, "ООО «Пример»", "Пример", "7707083893", admin[0]),
    )
    owner.execute(
        "insert into app.deal (id, tenant_id, client_id, pipeline_id, stage_id, title,"
        " stage_entered_at) values (%s, %s, %s, %s, %s, %s, now())",
        (uuid.uuid4(), contour_id, client_id, stage[1], stage[0], "Поставка"),
    )
    path = _file(
        tmp_path / "layer",
        "regulated_41fz = false\n\n" + _stages(("Первый контакт", "Новая стадия")),
    )
    before = _counts(owner, contour_id)
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, path) == 78
    lines = _lines(capsys.readouterr().err)
    assert lines[1:] == [
        "pipeline.stages: стадии «Предложение» в файле нет, а сделок на ней: 1 — куда их "
        "перенести, решает человек: перенесите сделки на вкладке «Воронка» или назовите "
        "стадию в файле",
        "ничего не применено — ошибок в файле: 1",
    ], lines
    assert _counts(owner, contour_id) == before


def test_t1_a_password_file_of_another_contour_is_refused_before_the_first_command(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """T1. Форма пути верна, слаг — чужой: проход отказывает ДО первой команды (P12-20).

    Файл слоя один на установку, и раздел, переписанный с соседнего контура, назвал бы его
    файл пароля. Процесс ``ari`` шлёт содержимое файла по адресу из той же строки — значит
    пароль АТС соседа уехал бы на адрес этого контура. Команда отказала бы тоже, но посреди
    применения, после класса и темы; проход называет законный путь раньше всех команд.
    """
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    other = f"n-{uuid.uuid4().hex[:12]}"
    path = _file(
        tmp_path / "layer",
        "regulated_41fz = false\n\n" + _theme(THEME_A, logo=False) + _telephony(other),
    )
    before = _counts(owner, contour_id)
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, path) == 78
    lines = _lines(capsys.readouterr().err)
    assert lines[1:] == [
        _pass_module().TELEPHONY_FILE_NOT_OWN.format(
            slug=slug, expected=f"/run/secrets/ari/{slug}"
        ),
        "ничего не применено — ошибок в файле: 1",
    ], lines
    assert _counts(owner, contour_id) == before


# ---------------------------------------------------------------------------
# A6 — база недоступна (подпроцесс: журнал процесса отдельно от строк оператора)
# ---------------------------------------------------------------------------


def _child_cli(
    root: Path, argv: list[str], *, layer_path: str = ""
) -> subprocess.CompletedProcess[str]:
    """``python -m corecrm.cli …`` — свежий процесс, окружение без ``CORECRM_*`` (``D-12-01``)."""
    env = clean_env(layer_path)
    return subprocess.run(
        [sys.executable, "-m", "corecrm.cli", *argv],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        env=env,
        check=False,
    )


def _operator_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Всё, что видит оператор, КРОМЕ строк журнала процесса (JSON ``structlog``)."""
    text = result.stdout + result.stderr
    return [line for line in text.splitlines() if line and not line.startswith("{")]


def test_a6_a_database_down_before_the_first_part_says_so_and_keeps_the_driver_text_in_the_log(
    tmp_path: Path,
) -> None:
    """A6. Неверный DSN: строка поставки, ни слова драйвера на экране, причина — в журнале.

    С плана ``12.1-01`` (критерий 23 § Phase 12.1) журнал одноразового глагола — ФАЙЛ каталога
    журнала установки, а экран — ВСЕ строки stdout и stderr (обвязка
    ``tests/one_shot_screen_support.py``): JSON на экране не допускается вовсе, последней
    строкой отказа — «подробности: <путь>». Ожидания строк экрана — прежние.
    """
    path = _file(tmp_path / "layer", "regulated_41fz = false\n")
    journal = tmp_path / "journal"
    result = child_cli(
        [
            "--database-url",
            UNREACHABLE_DSN,
            "tenant",
            "configure",
            "--slug",
            "nobody",
            "--from",
            str(path),
        ],
        journal_dir=journal,
    )
    shown = screen_lines(result)
    print("A6 screen:", *shown, sep="\n")
    assert result.returncode == 78, shown
    files = journal_files(journal)
    assert len(files) == 1, files
    assert shown == [
        f"{PREFIX}контур «nobody», файл {path}",
        f"{PREFIX}база контура недоступна — ничего не применено, подробности в журнале процесса",
        f"подробности: {SHOWN_DIR}/{files[0].name}",
    ], shown
    for word in DRIVER_WORDS:
        assert not any(word in line for line in shown), (word, shown)
    events = journal_events(journal)
    refused = [event for event in events if event.get("event") == "tenant.configure.refused"]
    assert len(refused) == 1, events
    assert str(refused[0].get("reason")).startswith(("PoolTimeout", "OperationalError")), refused
    driver = [event for event in events if event.get("event") == "driver.log"]
    assert any("connect" in str(event.get("message")) for event in driver), (
        f"строк драйвера в журнале запуска нет: {events}"
    )


# ---------------------------------------------------------------------------
# A7 — прерванный прогон и повтор
# ---------------------------------------------------------------------------


class _Stopped(Exception):
    """Остановка прохода на границе частей — настоящая: сообщение о части бросает исключение."""


def _checked(path: Path) -> Any:
    files = importlib.import_module(FILE_MODULE)
    parsed = files.read_config_file(path, str(path))
    assert isinstance(parsed, files.ParsedConfig), parsed
    checked = files.check_file(parsed.raw, parsed.base_dir, installed=files.installed_now())
    assert checked.plan is not None, checked.errors
    return checked


async def _configure(database: Database, slug: str, path: Path, progress: Any = None) -> Any:
    from corecrm.app.bus import CommandBus

    return await _pass_module().configure_tenant(
        CommandBus(database), slug=slug, checked=_checked(path), progress=progress
    )


async def test_a7a_a_run_stopped_after_two_parts_is_completed_by_the_repeat_without_doubling(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """A7 (а). Повтор после остановки: первые две части «уже было так», пять — применены;
    строк журнала ровно столько, сколько команд у прогона без остановки."""
    slug, contour_id = await _contour(database, laid)
    path = _sample_file(tmp_path / "layer", slug)
    before = _journal(owner, contour_id)

    def _stop(part: Any, *, state: str, line: str, logo_written: bool) -> None:
        if part.name == "theme":
            raise _Stopped(part.name)

    with _sample_in_process():
        with pytest.raises(_Stopped):
            await _configure(database, slug, path, _stop)
        assert _journal(owner, contour_id) - before == 2, "до остановки легли не две части"
        report = await _configure(database, slug, path)

    assert dict(report.states) == {
        "legal_class": "already",
        "theme": "already",
        "stages": "applied",
        "agent_policy": "applied",
        "layer": "applied",
        "telephony": "applied",
        "task_stages": "applied",
    }, report.states
    full = 1 + 1 + (len(STAGES) + len(DEFAULT_STAGE_NAMES)) + 1 + 1 + 1 + TASK_STAGE_STEPS
    assert _journal(owner, contour_id) - before == full


async def test_a7b_a_repeat_that_ran_while_the_stopped_run_waited_is_not_doubled_by_it(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """A7 (б). Прерванный прогон стоит после второй части, его повтор проходит ЦЕЛИКОМ, затем
    первый продолжает своими командами. Оба прочитали одно состояние — у них общие ключи
    поколения, и продолжение получает исход доставки повтора: ни одной лишней строки журнала,
    ни второй ревизии политики, ни отказа «стадия с таким названием уже есть».
    """
    slug, contour_id = await _contour(database, laid)
    path = _sample_file(tmp_path / "layer", slug)
    before = _journal(owner, contour_id)
    policies_before = _rows(owner, "app.agent_policy", contour_id)
    repeated: list[Any] = []

    from corecrm.app.bus import CommandBus

    with _sample_in_process():
        checked = _checked(path)
        configure = _pass_module().configure_tenant
        original_execute = CommandBus.execute
        armed = {"yes": True}

        # Прерванный прогон стоит между второй и третьей частью: его ПЕРВАЯ команда стадий
        # сначала пропускает вперёд повтор целиком, затем уходит сама — уже после повтора.
        async def _execute(self: Any, command: Any, actor: Any, **kwargs: Any) -> Any:
            if armed["yes"] and type(command).__name__ == "CreateStage":
                armed["yes"] = False
                repeated.append(await configure(CommandBus(database), slug=slug, checked=checked))
            return await original_execute(self, command, actor, **kwargs)

        CommandBus.execute = _execute
        try:
            report = await configure(CommandBus(database), slug=slug, checked=checked)
        finally:
            CommandBus.execute = original_execute

    assert len(repeated) == 1, "повтор не прошёл"
    assert dict(repeated[0].states)["stages"] == "applied", repeated[0].states
    assert dict(report.states) == {
        "legal_class": "applied",
        "theme": "applied",
        "stages": "already",
        "agent_policy": "already",
        "layer": "already",
        "telephony": "already",
        "task_stages": "already",
    }, report.states
    full = 1 + 1 + (len(STAGES) + len(DEFAULT_STAGE_NAMES)) + 1 + 1 + 1 + TASK_STAGE_STEPS
    assert _journal(owner, contour_id) - before == full, "продолжение удвоило строки журнала"
    assert _rows(owner, "app.agent_policy", contour_id) - policies_before == 1
    assert _live_stages(owner, contour_id) == list(STAGES)
    assert _task_stage_names(owner, contour_id) == list(TASK_STAGES)


# ---------------------------------------------------------------------------
# A8 — стадии заказчика
# ---------------------------------------------------------------------------


def test_a8_customer_stages_archive_the_defaults_without_a_receiver_and_a_rerun_is_already(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """A8 (блокер 1). Свежий контур, стадии только заказчика: шесть по умолчанию — в архив
    командой ``stage.archive`` без приёмника, порядок живых = файл; второй прогон «уже было так»."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    path = _file(tmp_path / "layer", "regulated_41fz = false\n\n" + _stages(STAGES))
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, path) == 0
    first = _lines(capsys.readouterr().out)
    archived = owner.execute(
        "select params from app.action_log where tenant_id = %s and command = 'stage.archive'"
        " and outcome = 'ok'",
        (contour_id,),
    ).fetchall()
    assert len(archived) == len(DEFAULT_STAGE_NAMES), archived
    assert all(row[0].get("move_deals_to") is None for row in archived), archived
    assert _live_stages(owner, contour_id) == list(STAGES)
    names = ", ".join(f"«{name}»" for name in DEFAULT_STAGE_NAMES)
    assert (
        f"  3. Стадии воронки — стадий: 3 в порядке файла, заведено: 3, в архив: {names} —"
        " применено этим прогоном"
    ) in first, first
    assert "  2. Тема — в файле нет — не тронуто" in first, first
    # Раздела `[tasks]` нет — этапы задач не тронуты (план 12.2-05): четыре по умолчанию.
    assert "  7. Этапы задач — в файле нет — не тронуто" in first, first
    assert _commands_of(owner, contour_id) == {"task_stage.init": 1}

    journal = _journal(owner, contour_id)
    assert _run(app_role_url, monkeypatch, slug, path) == 0
    second = _lines(capsys.readouterr().out)
    assert (
        "  3. Стадии воронки — стадий: 3 в порядке файла, заведено: 0, в архив: нет — уже было так"
    ) in second, second
    assert _journal(owner, contour_id) == journal


def test_a8b_kept_stages_and_a_new_one_are_put_in_file_order_by_reorder_steps(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A8б. «Договор», новая, «Первый контакт»: заведение встаёт последним, порядок — шагами."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    order = ("Договор", "Новая стадия", "Первый контакт")
    path = _file(tmp_path / "layer", "regulated_41fz = false\n\n" + _stages(order))
    assert _run(app_role_url, monkeypatch, slug, path) == 0
    assert _live_stages(owner, contour_id) == list(order)
    steps = owner.execute(
        "select count(*) from app.action_log where tenant_id = %s and command = 'stage.reorder'"
        " and outcome = 'ok'",
        (contour_id,),
    ).fetchone()
    assert steps is not None and int(steps[0]) == 2, steps


# ---------------------------------------------------------------------------
# A10–A13 — этапы задач файлом (план 12.2-05, решение B3)
# ---------------------------------------------------------------------------

#: Этапы заказчика A10 на свежем контуре («Новая · В работе · На проверке · Готово»): рабочие
#: «В работе», новый «Входящие», «Новая» — в этом порядке, финальный «Закрыто». Шаги: финальный
#: переименован (1), «Входящие» заведён перед финальным (1), «На проверке» убран (1); модель
#: после — «Новая, В работе, Входящие», цель — «В работе, Входящие, Новая»: два шага «выше».
CUSTOMER_TASK_STAGES: Final = ("В работе", "Входящие", "Новая", "Закрыто")


def test_a10_task_stages_from_the_file_rename_the_final_create_archive_reorder_and_rerun_is_already(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """A10. Последний элемент файла — ФИНАЛЬНЫЙ: другое имя — ``task_stage.rename`` того же этапа
    (а не заведение и уборка — закрытые задачи остались бы на убранном), недостающий рабочий —
    ``task_stage.create`` перед финальным, лишний без задач — ``task_stage.archive``, порядок —
    шагами ``task_stage.reorder``; финальный в пузырьке не двигается. Второй прогон — ноль строк."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    final_before = _live_task_stages(owner, contour_id)[-1]
    path = _file(tmp_path / "layer", "regulated_41fz = false\n\n" + _tasks(CUSTOMER_TASK_STAGES))
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, path) == 0
    first = _lines(capsys.readouterr().out)

    assert _task_stage_names(owner, contour_id) == list(CUSTOMER_TASK_STAGES)
    final_after = _live_task_stages(owner, contour_id)[-1]
    assert final_after[0] == final_before[0] and final_after[1] == "Закрыто", (
        f"финальный заведён заново, а не переименован: был {final_before}, стал {final_after}"
    )
    assert _commands_of(owner, contour_id) == {
        "task_stage.init": 1,
        "task_stage.rename": 1,
        "task_stage.create": 1,
        "task_stage.archive": 1,
        "task_stage.reorder": 2,
    }
    archived = owner.execute(
        "select name from app.task_stage where tenant_id = %s and archived_at is not null",
        (contour_id,),
    ).fetchall()
    assert archived == [("На проверке",)], archived
    assert (
        "  7. Этапы задач — этапов: 4 в порядке файла, финальный: «Закрыто», заведено: 1,"
        " убрано: «На проверке» — применено этим прогоном"
    ) in first, first
    assert "команд шины исполнено: 6 — по строке журнала действий на каждую" in first, first

    journal = _journal(owner, contour_id)
    assert _run(app_role_url, monkeypatch, slug, path) == 0
    second = _lines(capsys.readouterr().out)
    assert (
        "  7. Этапы задач — этапов: 4 в порядке файла, финальный: «Закрыто», заведено: 0,"
        " убрано: нет — уже было так"
    ) in second, second
    assert _journal(owner, contour_id) == journal, "повтор того же файла написал строки журнала"


def _tasks_on(
    owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID, stage: str, count: int
) -> None:
    """Открытые задачи на живом рабочем этапе ``stage`` — владельцем, мимо шины."""
    admin = owner.execute(
        "select u.id from app.app_user u join app.role r on r.id = u.role_id"
        " where u.tenant_id = %s and r.code = 'admin'",
        (contour_id,),
    ).fetchone()
    assert admin is not None
    stage_id = next(
        stage_id for stage_id, name, _ in _live_task_stages(owner, contour_id) if name == stage
    )
    client_id = uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, responsible_user_id)"
        " values (%s, %s, %s, %s, %s)",
        (client_id, contour_id, "ООО «Проверка»", "Проверка", admin[0]),
    )
    for rank in range(count):
        owner.execute(
            "insert into app.task"
            " (id, tenant_id, client_id, title, due_at, assignee_user_id, stage_id, rank)"
            " values (%s, %s, %s, %s, now() + interval '2 days', %s, %s, %s)",
            (uuid.uuid4(), contour_id, client_id, f"Задача {rank}", admin[0], stage_id, rank),
        )


#: Три файла A11 и строка отказа каждого — ДОСЛОВНО. Контур — четыре этапа по умолчанию и две
#: задачи на «На проверке».
A11_REFUSALS: Final[tuple[tuple[str, tuple[str, ...], str], ...]] = (
    (
        "tasks",
        ("Новая", "В работе", "Готово"),
        "tasks.stages: этапа «На проверке» в файле нет, а задач на нём: 2 — куда их перенести, "
        "решает человек: уберите этап на вкладке «Этапы задач», выбрав, куда перенести задачи, "
        "или назовите этап в файле",
    ),
    (
        "final",
        ("Новая", "На проверке", "В работе"),
        "tasks.stages[3]: «В работе» — рабочий этап контура, а последний в списке — финальный: "
        "рабочий этап финальным не становится — назовите финальный иначе или уберите рабочий "
        "этап на вкладке «Этапы задач»",
    ),
    (
        "case",
        ("новая", "В работе", "На проверке", "Готово"),
        "tasks.stages[1]: этап «новая» в контуре называется «Новая» — названия различаются только "
        "регистром букв; напишите в файле «Новая»",
    ),
)


@pytest.mark.parametrize(
    ("case", "names", "refusal"), A11_REFUSALS, ids=[r[0] for r in A11_REFUSALS]
)
def test_a11_a_task_stage_refusal_seen_only_in_the_database_changes_no_row(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    case: str,
    names: tuple[str, ...],
    refusal: str,
) -> None:
    """A11. Отказ проверки по базе — до первой команды: код 78, строка, итог, ни одной строки.

    Рабочий этап с задачами из файла не убирается: куда переносить задачи, решает человек на
    вкладке, где уборка спрашивает приёмник; число задач — ВСЕ задачи этапа (команда уборки
    считает так же). Рабочий этап финальным не становится: финальность неизменяема (``0055``).
    Регистр — как у стадий: файл, написавший имя иначе, вероятнее опечатка, чем переименование.
    """
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    _tasks_on(owner, contour_id, "На проверке", 2)
    path = _file(tmp_path / "layer", "regulated_41fz = false\n\n" + _tasks(names))
    before = _counts(owner, contour_id)
    stages_before = _live_task_stages(owner, contour_id)
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, path) == 78, case
    err = _lines(capsys.readouterr().err)

    assert refusal in err, err
    assert "ничего не применено — ошибок в файле: 1" in err, err
    assert _counts(owner, contour_id) == before, f"{case}: отказ изменил строки"
    assert _live_task_stages(owner, contour_id) == stages_before


async def test_a12_a_contour_without_task_stages_gets_them_by_one_task_stage_init(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """A12. Контур без этапов (положен до части онбординга) — часть кладёт их ОДНОЙ
    ``task_stage.init``: набор целиком одной транзакцией, полукомплекта нет."""
    from tests.task_stage_support import forget_task_stages

    slug, contour_id = await _contour(database, laid)
    forget_task_stages(owner, contour_id)
    path = _file(tmp_path / "layer", "regulated_41fz = false\n\n" + _tasks(CUSTOMER_TASK_STAGES))
    before = _journal(owner, contour_id)

    report = await _configure(database, slug, path)

    assert dict(report.states)["task_stages"] == "applied", report.states
    assert _task_stage_names(owner, contour_id) == list(CUSTOMER_TASK_STAGES)
    assert _commands_of(owner, contour_id) == {"task_stage.init": 2}
    # Класс по 41-ФЗ свежему контуру тоже ложится: две строки — класс и набор этапов.
    assert _journal(owner, contour_id) - before == 2


#: Ревизия ДО доски задач — откат ``0055`` (план ``12.2-05``, форма ``D-12-23``).
BEFORE_TASK_BOARD: Final = "0054_contour_liveness"


def test_a13_a_rerun_after_a_0055_rollback_and_upgrade_puts_the_file_stages_back_with_new_keys(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """A13 (форма ``D-12-23``). Откат ``0055`` снимает таблицу этапов, повторный подъём засевает
    каждому живому контуру четыре по умолчанию — этапы заказчика пропали. Повтор того же файла:
    часть «применено этим прогоном», этапы снова = файл, ключи части НОВЫЕ (с прежними шина
    вернула бы исход первой доставки, и этапы остались бы по умолчанию)."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    path = _file(tmp_path / "layer", "regulated_41fz = false\n\n" + _tasks(CUSTOMER_TASK_STAGES))
    capsys.readouterr()
    assert _run(app_role_url, monkeypatch, slug, path) == 0
    first_keys = _keys(owner, contour_id, "task_stages")
    assert len(first_keys) == 5, first_keys

    cfg = cli._alembic_config(migrated_db)
    try:
        alembic.downgrade(cfg, BEFORE_TASK_BOARD)
    finally:
        alembic.upgrade(cfg, "head")
    assert _task_stage_names(owner, contour_id) == ["Новая", "В работе", "На проверке", "Готово"]
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, path) == 0
    after = _lines(capsys.readouterr().out)

    assert any(
        line.startswith("  7. Этапы задач") and line.endswith("применено этим прогоном")
        for line in after
    ), after
    assert _task_stage_names(owner, contour_id) == list(CUSTOMER_TASK_STAGES)
    keys = _keys(owner, contour_id, "task_stages")
    assert len(keys) == 10 and not set(keys[:5]) & set(keys[5:]), keys


# ---------------------------------------------------------------------------
# A9 — свежий процесс с образцом как дистрибутивом
# ---------------------------------------------------------------------------


def test_configure_applies_the_layer_in_a_fresh_process(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A9 (ревизия 2). Свежий ``python -m corecrm.cli`` без предварительного ``load_all()``:
    образец ``.dist-info`` в ``PYTHONPATH`` — слой включён; без образца — код 78 и строка."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    path = _file(tmp_path / "file", "regulated_41fz = false\n\n" + _layer(SAMPLE_TOOL))
    argv = ["--database-url", app_role_url, "tenant", "configure", "--slug", slug]
    argv += ["--from", str(path)]

    control = _child_cli(tmp_path, argv)
    print("control stdout:", control.stdout, "control stderr:", control.stderr, sep="\n")
    assert control.returncode == 78, control.stderr[-3000:]
    assert f"{PREFIX}layer: слой заказчика не установлен — включать нечего" in _operator_lines(
        control
    )
    assert _config(owner, contour_id) is None

    root = tmp_path / "site"
    root.mkdir()
    install(root, Layer(files=sample_files()))
    result = _child_cli(tmp_path, argv, layer_path=str(root))
    print("child stdout:", result.stdout, "child stderr:", result.stderr, sep="\n")
    assert result.returncode == 0, result.stderr[-3000:]
    assert (
        f"{PREFIX}  5. Слой заказчика — инструментов включено: 1, канонизация идентичности:"
        " точная, как записано — применено этим прогоном"
    ) in _operator_lines(result), result.stdout
    config = _config(owner, contour_id)
    assert config is not None and list(config[6]) == [SAMPLE_TOOL], config


# ---------------------------------------------------------------------------
# D-12-23 — повтор после настоящего отката 0046 и upgrade
# ---------------------------------------------------------------------------


def test_d_12_23_a_rerun_after_a_0046_rollback_and_upgrade_recomputes_the_keys(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """``D-12-23``. Тот же файл после отката ``0046`` и ``upgrade``: ключи засеяны значением,
    имя реализации в конфигурации осталось — часть слоя НЕ «уже было так», а «применено», ключи
    канонические, ключ идемпотентности части новый (с прежним шина вернула бы исход первой
    доставки и ничего не пересчитала бы)."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    admin = owner.execute(
        "select u.id from app.app_user u join app.role r on r.id = u.role_id"
        " where u.tenant_id = %s and r.code = 'admin'",
        (contour_id,),
    ).fetchone()
    assert admin is not None
    client_id, contact_id, identity_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    owner.execute(
        "insert into public.client (id, tenant_id, legal_name, short_name, inn,"
        " responsible_user_id) values (%s, %s, %s, %s, %s, %s)",
        (client_id, contour_id, "ООО «Пример»", "Пример", "7707083893", admin[0]),
    )
    owner.execute(
        "insert into public.contact (id, tenant_id, client_id, full_name) values (%s, %s, %s, %s)",
        (contact_id, contour_id, client_id, "Пётр Закупкин"),
    )
    owner.execute(
        "insert into public.identity (id, tenant_id, contact_id, kind, value, match_key)"
        " values (%s, %s, %s, %s, %s, %s)",
        (identity_id, contour_id, contact_id, "phone", "8 (999) 123-45-67", "8 (999) 123-45-67"),
    )
    path = _file(
        tmp_path / "layer",
        "regulated_41fz = false\n\n" + _layer(canonicalize=SAMPLE_CANONICALIZER),
    )

    def _key() -> str:
        row = owner.execute(
            "select match_key from public.identity where id = %s", (identity_id,)
        ).fetchone()
        assert row is not None
        return str(row[0])

    capsys.readouterr()
    with _sample_in_process():
        assert _run(app_role_url, monkeypatch, slug, path) == 0
        assert _key() == "79991234567"
        assert _run(app_role_url, monkeypatch, slug, path) == 0
        quiet = _lines(capsys.readouterr().out)
        assert any(
            line.startswith("  5. Слой заказчика") and line.endswith("уже было так")
            for line in quiet
        ), quiet

        cfg = cli._alembic_config(migrated_db)
        try:
            alembic.downgrade(cfg, BEFORE_KEY)
        finally:
            alembic.upgrade(cfg, "head")
        assert _key() == "8 (999) 123-45-67", "откат и upgrade не засеяли ключ значением"

        assert _run(app_role_url, monkeypatch, slug, path) == 0
        after = _lines(capsys.readouterr().out)

    assert any(
        line.startswith("  5. Слой заказчика") and line.endswith("применено этим прогоном")
        for line in after
    ), after
    assert _key() == "79991234567", "повтор после отката не пересчитал ключ"
    keys = _keys(owner, contour_id, "layer")
    assert len(keys) == 2 and len(set(keys)) == 2, keys


#: Ревизия ДО ключа отправителя реплики — откат ``0051`` (критерий 20 § Phase 12.1).
BEFORE_SENDER_KEY: Final = "0050_transcription_claim_moment"


def test_a_rerun_after_a_0051_rollback_and_upgrade_recomputes_the_sender_keys(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Критерий 20 (``D-12-21``), форма ``D-12-23``. Откат ``0051`` и ``upgrade`` засевают ключ
    отправителя реплики значением; ключи идентичностей при этом целы. Тот же файл слоя обязан
    это увидеть — «применено этим прогоном», а не «уже было так», — и пересчитать ключ реплики.
    Иначе раздел RUNBOOK «Обновление версии и откат» обещал бы восстановление, которого нет:
    карточка канонизирующего контура молча теряла бы строки каналов мессенджера."""
    slug, contour_id = _lay(app_role_url, monkeypatch, laid)
    message_id = uuid.uuid4()
    owner.execute(
        "insert into app.messenger_message"
        " (id, tenant_id, channel, external_key, chat_key, direction, sender_key,"
        "  body_text, body_offset, raw, occurred_at, classification)"
        " values (%s, %s, 'telegram', '-100400:1', '-100400', 'in', '@Ivan_Petrov',"
        "  'Добрый день', 0, '{}'::jsonb, now(), 'triage')",
        (message_id, contour_id),
    )
    path = _file(
        tmp_path / "layer",
        "regulated_41fz = false\n\n" + _layer(canonicalize=SAMPLE_CANONICALIZER),
    )

    def _sender_key() -> str:
        row = owner.execute(
            "select sender_match_key from app.messenger_message where id = %s", (message_id,)
        ).fetchone()
        assert row is not None
        return str(row[0])

    capsys.readouterr()
    with _sample_in_process():
        assert _run(app_role_url, monkeypatch, slug, path) == 0
        assert _sender_key() == "ivan_petrov"
        assert _run(app_role_url, monkeypatch, slug, path) == 0
        quiet = _lines(capsys.readouterr().out)
        assert any(
            line.startswith("  5. Слой заказчика") and line.endswith("уже было так")
            for line in quiet
        ), quiet

        cfg = cli._alembic_config(migrated_db)
        try:
            alembic.downgrade(cfg, BEFORE_SENDER_KEY)
        finally:
            alembic.upgrade(cfg, "head")
        assert _sender_key() == "@Ivan_Petrov", "откат и upgrade не засеяли ключ значением"

        assert _run(app_role_url, monkeypatch, slug, path) == 0
        after = _lines(capsys.readouterr().out)

    assert any(
        line.startswith("  5. Слой заказчика") and line.endswith("применено этим прогоном")
        for line in after
    ), after
    assert _sender_key() == "ivan_petrov", "повтор после отката не пересчитал ключ реплики"


# ---------------------------------------------------------------------------
# WR-B05 — повтор файла RUNBOOK не снимает паузу оператора
# ---------------------------------------------------------------------------


#: Машинное имя контура в примере RUNBOOK: путь файла пароля АТС —
#: ``/run/secrets/ari/<машинное имя контура>`` (план ``12.1-12``).
RUNBOOK_SLUG: Final = "zavod"


def _runbook_file(directory: Path, slug: str) -> Path:
    """Пример файла из раздела RUNBOOK «Конфигурация контура файлом» — ДОСЛОВНО, с логотипом.

    Правки — те, которые делает оператор по самому RUNBOOK: машинное имя контура в пути
    файла пароля АТС (``/run/secrets/ari/<машинное имя контура>``) — своё, заглушки имён слоя
    (``IN-D05``, план ``12.1-24``) — именами установленного слоя (здесь — образца).
    """
    from tests.boundary.test_operator_strings import _section, with_sample_layer

    blocks = re.findall(r"```toml\n(.*?)```", _section(), flags=re.DOTALL)
    assert len(blocks) == 1, "в разделе RUNBOOK не один пример файла"
    example = f'"/run/secrets/ari/{RUNBOOK_SLUG}"'
    assert blocks[0].count(example) == 1, "в примере RUNBOOK нет пути файла пароля АТС"
    text = with_sample_layer(blocks[0]).replace(example, f'"/run/secrets/ari/{slug}"')
    return _file(directory, text)


async def _pause_from_the_screen(
    database: Database, owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID
) -> None:
    """Пауза так, как её ставит экран агента (``PauseRow``): живые пороги и ``paused = true``."""
    from corecrm.app.bus import CommandBus
    from corecrm.app.commands.agent_policy_set import SetAgentPolicy
    from corecrm.app.defaults import capabilities_of
    from corecrm.domain.access import Role
    from corecrm.domain.actor import Actor
    from corecrm.domain.ids import TenantId, UserId

    paused, default_mode, rules = _policy_now(owner, contour_id)
    assert paused is False, "контур уже на паузе — узел ничего не докажет"
    admin = owner.execute(
        "select u.id from app.app_user u join app.role r on r.id = u.role_id"
        " where u.tenant_id = %s and r.code = %s and u.is_active order by u.created_at limit 1",
        (contour_id, Role.ADMIN.value),
    ).fetchone()
    assert admin is not None
    actor = Actor(
        kind="human",
        id=UserId(uuid.UUID(str(admin[0]))),
        tenant=TenantId(contour_id),
        capabilities=frozenset(str(item) for item in capabilities_of(Role.ADMIN)),
    )
    outcome = await CommandBus(database).execute(
        SetAgentPolicy(policy_id=uuid.uuid4(), paused=True, rules=rules, default_mode=default_mode),
        actor,
        idempotency_key=f"pause-{uuid.uuid4()}",
    )
    assert outcome.outcome == "ok", outcome


async def test_wr_b05_a_rerun_of_the_runbook_file_keeps_the_operators_pause(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """WR-B05. Шаг RUNBOOK «повторить шаг 1 тем же файлом» не снимает паузу агента.

    Администратор поставил агента на паузу во время инцидента (экран агента шлёт
    ``agent.policy_set`` с ``paused = true`` и живыми порогами). Инженер поставки после
    обновления повторяет файл из RUNBOOK. Файл паузу не называет — пауза контура не
    трогается: часть политики «уже было так», ни одной строки журнала, агент на паузе.
    """
    slug, contour_id = await _contour(database, laid)
    path = _runbook_file(tmp_path / "layer", slug)
    with _sample_in_process():
        await _configure(database, slug, path)
        await _pause_from_the_screen(database, owner, contour_id)
        before = _journal(owner, contour_id)
        report = await _configure(database, slug, path)

    assert _policy_now(owner, contour_id)[0] is True, "повтор файла снял паузу оператора"
    assert dict(report.states)["agent_policy"] == "already", report.states
    assert _journal(owner, contour_id) == before, "повтор написал строки журнала"


# ---------------------------------------------------------------------------
# WR-B06 — части исполняет АКТИВНЫЙ администратор
# ---------------------------------------------------------------------------


def _admins(owner: psycopg.Connection[TupleRow], contour_id: uuid.UUID) -> list[uuid.UUID]:
    """Администраторы контура по порядку заведения (тот же порядок, что выбирает проход)."""
    return [
        uuid.UUID(str(row[0]))
        for row in owner.execute(
            "select u.id from app.app_user u join app.role r on r.id = u.role_id"
            " where u.tenant_id = %s and r.code = 'admin' order by u.created_at, u.id",
            (contour_id,),
        )
    ]


def _deactivate(owner: psycopg.Connection[TupleRow], user_id: uuid.UUID) -> None:
    """Учётка ушедшего человека — ``is_active = false`` (команды деактивации нет, D-11-13)."""
    owner.execute("update app.app_user set is_active = false where id = %s", (user_id,))


async def test_wr_b06_a_deactivated_founding_admin_does_not_act_another_active_one_does(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """WR-B06. Основатель контура ушёл (``is_active = false``): журнал называет активного.

    Иначе каждая часть — класс по 41-ФЗ, тема, слой, политика — легла бы в журнал от имени
    человека, который действовать не мог.
    """
    slug, contour_id = await _contour(database, laid)
    (founder,) = _admins(owner, contour_id)
    _deactivate(owner, founder)
    successor = uuid.uuid4()
    owner.execute(
        "insert into app.app_user (id, tenant_id, email, display_name, role_id)"
        " select %s, %s, %s, 'Преемник', r.id from app.role r"
        " where r.tenant_id = %s and r.code = 'admin'",
        (successor, contour_id, f"next-{slug}@example.test", contour_id),
    )
    path = _file(tmp_path / "layer", "regulated_41fz = true\n")

    await _configure(database, slug, path)

    actors = {
        uuid.UUID(str(row[0]))
        for row in owner.execute(
            "select actor_id from app.action_log where tenant_id = %s and command = %s",
            (contour_id, "tenant.set_legal_class"),
        )
    }
    assert actors == {successor}, f"часть исполнил не активный администратор: {actors}"


async def test_wr_b06_no_active_admin_refuses_with_an_operator_line(
    database: Database,
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    tmp_path: Path,
) -> None:
    """WR-B06. Активного администратора нет — отказ строкой оператора, ни одной команды."""
    slug, contour_id = await _contour(database, laid)
    for admin in _admins(owner, contour_id):
        _deactivate(owner, admin)
    path = _file(tmp_path / "layer", "regulated_41fz = true\n")
    before = _journal(owner, contour_id)

    with pytest.raises(_pass_module().ConfigureRefused) as refused:
        await _configure(database, slug, path)

    line = f"в контуре «{slug}» нет активного администратора"
    assert any(text.startswith(line) for text in refused.value.lines), refused.value.lines
    for text in refused.value.lines:
        text.encode("cp1251")
    assert _journal(owner, contour_id) == before, "отказ оставил строки журнала"


def test_the_isolation_census_names_the_pass() -> None:
    """Проход читает таблицы контура — он записан в переписи поверхностей изоляции."""
    from tests.boundary.test_isolation_surfaces import surface_modules

    assert "tenants/configure.py" in surface_modules()


def test_the_logo_rule_is_the_one_the_file_reader_calls() -> None:
    """Предел чтения логотипа — у читателя файла; правило — то же, что у команды темы."""
    files = importlib.import_module(FILE_MODULE)
    assert files.validate_logo is rules.validate_logo


# ---------------------------------------------------------------------------
# D-12-38 — контур, заложенный не командой tenant create (критерий 26 § Phase 12.1)
# ---------------------------------------------------------------------------

#: Строка отказа (решение CONTEXT § «Веса, остаток фазы 12»: «контур заложен не командой tenant
#: create — файл к нему не применяется»).
NOT_ONBOARDED: Final = (
    "контур «{slug}» заложен не командой tenant create — файл к нему не применяется"
)


def test_d_12_38_a_seeded_contour_is_refused_with_the_reason_and_nothing_changes(
    migrated_db: str,
    owner: psycopg.Connection[TupleRow],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Контур сида (тестовая идентичность, слаг ``demo``) — отказ, называющий причину, код 78.

    До плана ``12.1-23`` проход выводил идентификатор из слага пространством онбординга, не
    находил строки реестра и печатал «контура нет» — неправду о контуре, который есть и
    обслуживается. Ни одной строки в семи таблицах ни у контура сида, ни у выведенного
    идентификатора.
    """
    from corecrm.seed import loader
    from corecrm.seed.profiles import SEED_TENANT_SLUG
    from tests.seed_identity_support import TEST_TENANT_ID, small_test_dataset, wipe_seed_tenant

    dataset = small_test_dataset()
    assert dataset.tenant.id == TEST_TENANT_ID
    assert TEST_TENANT_ID != contour_id_for(SEED_TENANT_SLUG)
    loader.load(dataset, database_url=migrated_db, announce=lambda _line: None)
    try:
        good = _file(tmp_path / "seeded", "regulated_41fz = false\n")
        before = _counts(owner, TEST_TENANT_ID)
        capsys.readouterr()

        assert _run(app_role_url, monkeypatch, SEED_TENANT_SLUG, good) == 78
        lines = _lines(capsys.readouterr().err)
        assert lines[1:] == [
            NOT_ONBOARDED.format(slug=SEED_TENANT_SLUG),
            "ничего не применено — ошибок в файле: 1",
        ], lines
        assert _counts(owner, TEST_TENANT_ID) == before
        assert _counts(owner, contour_id_for(SEED_TENANT_SLUG)) == dict.fromkeys(TOUCHED, 0)
    finally:
        wipe_seed_tenant(migrated_db, TEST_TENANT_ID)


def test_d_12_38_a_derived_contour_without_a_tenant_create_row_is_refused_the_same(
    owner: psycopg.Connection[TupleRow],
    laid: list[uuid.UUID],
    app_role_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Строка реестра под ВЫВЕДЕННЫМ идентификатором, но без строки ``tenant.create``/``ok``.

    Второй признак того же факта (``12.1-PATTERNS`` § 0, факт 3: число воплощений 0): контур,
    положенный владельцем мимо прохода, файлом не настраивается — его части исполнял бы проход,
    поколения которого журнал не знает.
    """
    slug = f"s-{uuid.uuid4().hex[:12]}"
    contour_id = contour_id_for(slug)
    laid.append(contour_id)
    owner.execute(
        "insert into app.tenant (id, slug, display_name) values (%s, %s, %s)",
        (contour_id, slug, "Контур мимо прохода"),
    )
    good = _file(tmp_path / "derived", "regulated_41fz = false\n")
    capsys.readouterr()

    assert _run(app_role_url, monkeypatch, slug, good) == 78
    lines = _lines(capsys.readouterr().err)
    assert lines[1:] == [
        NOT_ONBOARDED.format(slug=slug),
        "ничего не применено — ошибок в файле: 1",
    ], lines
    assert _counts(owner, contour_id) == dict.fromkeys(TOUCHED, 0)


def test_d_12_38_the_runbook_names_the_limitation() -> None:
    """RUNBOOK «Конфигурация контура файлом» называет ограничение и строку отказа."""
    runbook = (Path(__file__).resolve().parents[3] / "docs" / "RUNBOOK.md").read_text(
        encoding="utf-8"
    )
    start = runbook.index("## Конфигурация контура файлом")
    section = runbook[start : runbook.index("\n## ", start + 1)]
    assert "только к контуру, заложенному `bin/corecrm tenant create`" in section, section[:400]
    assert "заложен не командой tenant create" in section
