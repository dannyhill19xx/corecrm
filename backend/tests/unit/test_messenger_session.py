"""Граница сессии: число, довод, один дом (CHAN-06, P7-02).

Три предмета файла, и третий — гейт, а не узел поведения.

1. **Правило.** :func:`continues_session` проверяется В ТОЧКЕ границы, а не
   «примерно сутками»: правило, у которого не проверена точка, объявлено
   прозой.
2. **Ключ.** :func:`session_external_id` уезжает в частичный уникальный индекс
   ``interaction_tenant_channel_external_uq``; недетерминированный ключ породил
   бы вторую строку ленты на ту же сессию, не сломавшись (T-07-05-04).
3. **Один дом числа.** Гейт разбирает ДЕРЕВО БЭКЕНДА и краснеет на втором
   объявлении окна. Разбор идёт по AST, а не по тексту файла: гейт, ищущий
   подстроку, покраснел бы на докстроке, ОБЪЯСНЯЮЩЕЙ число, — а такой гейт
   сужают, потом выключают (урок фазы 6, дважды).

**Граница доказательства гейта объявлена, и под ней стоит узел.** Гейт ловит
второе объявление, если у него ЛИБО имя про время (``…WINDOW…``, ``…HOURS…``,
``…TTL…``), ЛИБО форма, однозначно временная (``timedelta(...)``,
``interval '24 hours'`` в SQL). Присваивание ``PAGE_SIZE = 24`` он пропускает
НАМЕРЕННО: гейт, краснеющий на любом числе 24 в дереве, ложно срабатывает на
вёрстке и пагинации — и его выключают раньше, чем он поймает настоящий второй
дом. Фронтенд гейтом не покрыт, потому что интерфейс числа не показывает
(P7-02): понадобится — форма берётся у ``test_ask_question_limit.py``.
"""

from __future__ import annotations

import ast
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Final

import pytest

from corecrm.app.mail.ingest import MAX_BODY_CHARS as MAIL_MAX_BODY_CHARS
from corecrm.app.messenger.channels import UnknownChannel
from corecrm.app.messenger.parse import MAX_BODY_CHARS as REPLY_MAX_BODY_CHARS
from corecrm.app.messenger.session import (
    MAX_REPLIES_PER_SESSION,
    SESSION_WINDOW,
    SESSION_WINDOW_HOURS,
    continues_session,
    session_external_id,
)
from tests.conftest import BACKEND_ROOT

SOURCE_ROOT = BACKEND_ROOT / "src" / "corecrm"
SESSION_MODULE = SOURCE_ROOT / "app" / "messenger" / "session.py"

#: Момент, от которого отсчитываются узлы правила.
NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Число: названо, объяснено, не выбрано
# ---------------------------------------------------------------------------


def test_the_window_is_declared_as_a_number_and_a_timedelta_of_it() -> None:
    """Окно — 24 часа, и производная величина считается ИЗ числа, а не рядом."""
    assert SESSION_WINDOW_HOURS == 24
    assert SESSION_WINDOW == timedelta(hours=SESSION_WINDOW_HOURS)


def test_the_docstring_names_both_external_windows_the_number_came_from() -> None:
    """Довод за число ПРОВЕРЯЕМ, а не проза (урок ``07-03``).

    Число не выбрано: 24 часа есть И окно обслуживания WhatsApp, И срок
    хранения апдейтов Telegram. Вычеркнули довод — узел покраснел; иначе
    константа через два плана читается как вкус и меняется как вкус.
    """
    import corecrm.app.messenger.session as module

    doc = module.__doc__ or ""

    assert "WhatsApp" in doc
    assert "Telegram" in doc
    assert "24" in doc


def test_both_prices_of_the_rule_are_written_down_in_advance() -> None:
    """Две цены названы ЗАРАНЕЕ — обе следствие «единица ленты есть сессия».

    ``history_event.occurred_at`` заморожен append-only-триггером ⇒ живая
    переписка не всплывает в ленте вверх. ``history_event.title`` заморожен
    тоже ⇒ заголовок не может быть последней репликой. Обе цены обязаны
    стоять в коде, а не быть обнаруженными на демонстрации (P7-02, P7-04).
    """
    import corecrm.app.messenger.session as module

    doc = module.__doc__ or ""

    assert "occurred_at" in doc
    assert "не всплывает" in doc
    assert "title" in doc
    assert "последняя реплика" in doc


def test_the_direction_of_a_session_is_declared_and_is_not_a_second_home() -> None:
    """``interaction.direction`` сессии объявлен здесь и вторым домом не стал."""
    import corecrm.app.messenger.session as module

    doc = module.__doc__ or ""

    assert "direction" in doc
    assert "первой реплики" in doc
    assert "провенанс" in doc


# ---------------------------------------------------------------------------
# Правило: граница проверена В ТОЧКЕ
# ---------------------------------------------------------------------------


def test_a_reply_inside_the_window_continues_the_session() -> None:
    """Реплика внутри окна продолжает сессию — иначе диалог рассыпался бы на строки."""
    assert continues_session(NOW - timedelta(hours=23, minutes=59), NOW, replies=1) is True


def test_the_boundary_is_inclusive_exactly_at_the_window() -> None:
    """Ровно окно — ещё продолжение. Граница объявлена ``<=`` и проверена в точке."""
    assert continues_session(NOW - SESSION_WINDOW, NOW, replies=1) is True


def test_one_microsecond_past_the_window_opens_a_new_session() -> None:
    """Вторая половина той же границы: на микросекунду позже — уже новая сессия."""
    assert (
        continues_session(NOW - SESSION_WINDOW - timedelta(microseconds=1), NOW, replies=1) is False
    )


def test_a_reply_long_after_the_window_opens_a_new_session() -> None:
    """Неделя молчания — новый разговор, а не продолжение прежнего."""
    assert continues_session(NOW - timedelta(days=7), NOW, replies=1) is False


def test_out_of_order_reply_continues_the_session() -> None:
    """Отрицательная разница — расхождение часов, а не «реплика из будущего».

    Long polling перевыдаёт апдейты, часы платформы и контура не
    синхронизированы. Открывать новую сессию на этом значило бы рвать диалог
    от смены часов на сервере.
    """
    assert continues_session(NOW + timedelta(minutes=1), NOW, replies=1) is True


@pytest.mark.parametrize("naive", ["last", "now"])
def test_naive_datetimes_are_refused(naive: str) -> None:
    """Наивный момент — отказ: вычитание молча соврало бы на величину зоны."""
    aware = NOW
    bare = datetime(2026, 9, 8, 12, 0)
    with pytest.raises(ValueError):
        continues_session(
            bare if naive == "last" else aware,
            bare if naive == "now" else aware,
            replies=1,
        )


# ---------------------------------------------------------------------------
# Ключ сессии: детерминирован и не зависит от представления времени
# ---------------------------------------------------------------------------


def test_session_key_is_deterministic() -> None:
    """Повторный вызов с теми же аргументами даёт тот же ключ (T-07-05-04)."""
    first = session_external_id("telegram", "501234567", NOW)
    second = session_external_id("telegram", "501234567", NOW)

    assert first == second


def test_session_key_does_not_depend_on_the_timezone_representation() -> None:
    """Один и тот же МОМЕНТ в разных зонах даёт один ключ.

    Ключ строится из epoch, а не из локальных часов: иначе тот же диалог,
    прочитанный процессом в другой зоне, получил бы вторую строку ленты.
    """
    moscow = NOW.astimezone(timezone(timedelta(hours=3)))

    assert session_external_id("telegram", "7", NOW) == session_external_id("telegram", "7", moscow)


def test_session_key_carries_channel_chat_and_epoch() -> None:
    """Форма ключа: канал, чат, момент открытия — три части и ни одной лишней."""
    key = session_external_id("telegram", "501234567", NOW)

    assert key == f"telegram:501234567:{int(NOW.timestamp())}"


def test_session_key_of_an_unknown_channel_is_refused() -> None:
    """Имя канала спрашивается у РЕЕСТРА: второй список имён разошёлся бы молча."""
    with pytest.raises(UnknownChannel):
        session_external_id("icq", "7", NOW)


def test_session_key_refuses_a_naive_opened_at() -> None:
    """Наивный момент открытия дал бы epoch по зоне МАШИНЫ — то есть разный ключ."""
    with pytest.raises(ValueError):
        session_external_id("telegram", "7", datetime(2026, 9, 8, 12, 0))


# ---------------------------------------------------------------------------
# Предел реплик: выведен из двух потолков, а не выбран
# ---------------------------------------------------------------------------


def test_the_reply_limit_keeps_a_session_below_the_body_ceiling_the_product_already_accepts() -> (
    None
):
    """Предел реплик ВЫВЕДЕН, и вывод проверяется машиной (T-07-05-02).

    Сессия без предела — бессрочно растущая ``interaction.body``. Число не
    выбрано: ``MAX_REPLIES_PER_SESSION`` × потолок одной реплики обязано
    остаться ниже потолка тела ОДНОГО взаимодействия, который продукт уже
    принимает (``app/mail/ingest.py``). Поднимут предел вслепую — узел
    покраснеет, и это единственный способ не обнаружить рост на проде.
    """
    assert MAX_REPLIES_PER_SESSION * REPLY_MAX_BODY_CHARS <= MAIL_MAX_BODY_CHARS


def test_reaching_the_reply_limit_closes_the_session_rather_than_refusing() -> None:
    """Достижение предела ЗАКРЫВАЕТ сессию: это не потеря и не отказ."""
    assert continues_session(NOW, NOW, replies=MAX_REPLIES_PER_SESSION - 1) is True
    assert continues_session(NOW, NOW, replies=MAX_REPLIES_PER_SESSION) is False


# ---------------------------------------------------------------------------
# Гейт: число живёт в ОДНОМ месте
# ---------------------------------------------------------------------------

#: Имена, по которым присваивание целого считается объявлением ОКНА. Литерал
#: ``24`` с именем не про время (``PAGE_SIZE``, отступ вёрстки) пропускается
#: намеренно — см. докстроку модуля про границу доказательства.
_TIME_NAME_RE: Final = re.compile(
    r"HOUR|WINDOW|SESSION|TTL|EXPIR|TIMEOUT|RETEN|INTERVAL|DAY|SECOND|MINUTE|СЕСС|ОКН|ЧАС",
    re.IGNORECASE,
)

#: SQL-интервал в строковой константе: форма однозначно временная, поэтому имя
#: не спрашивается.
_SQL_INTERVAL_RE: Final = re.compile(
    r"interval\s*'\s*(\d+)\s*(hour|day|minute|second)s?\s*'", re.IGNORECASE
)

_UNIT_HOURS: Final = {"hour": 1.0, "day": 24.0, "minute": 1 / 60, "second": 1 / 3600}
_TIMEDELTA_HOURS: Final = {
    "weeks": 168.0,
    "days": 24.0,
    "hours": 1.0,
    "minutes": 1 / 60,
    "seconds": 1 / 3600,
}


def _window_equivalents() -> frozenset[int]:
    """Одно и то же окно, записанное часами, минутами и секундами."""
    return frozenset({SESSION_WINDOW_HOURS, SESSION_WINDOW_HOURS * 60, SESSION_WINDOW_HOURS * 3600})


#: Временные литералы длиной ровно в окно, которые окном сессии НЕ являются.
#:
#: Список ЗАКРЫТЫЙ и сверяется на ТОЧНОЕ РАВЕНСТВО — форма взята у
#: ``tests/boundary/test_layering.py`` вместе с доводом: каждая запись здесь
#: ослабляет гейт, и ослабление обязано быть видно в диффе так же, как
#: нарушение. Молчаливое сужение прибора («уберём день из признака») стоило бы
#: ровно того второго дома, ради которого гейт заведён.
#:
#: Единственная запись найдена ПЕРВЫМ ЖЕ прогоном гейта: ``interval '1 day'`` в
#: границах СУТОК ТЕНАНТА (``_BOUNDS``, полночь в поясе тенанта для списка
#: задач). Совпадает по длительности и не совпадает по смыслу.
KNOWN_NOT_THE_SESSION_WINDOW: Final = frozenset(
    {
        ("src/corecrm/app/queries/tasks.py", "interval '1 day'"),
        # Фаза 10 (план 10-15): `PREVIEW_TTL = timedelta(hours=24)` — срок
        # ЖИЗНИ предпросмотра импорта, а не окно сессии мессенджера. Совпадение
        # ровно в форме записи (`timedelta` с числом часов) и ни в чём больше:
        # у окна сессии предмет — молчание собеседника, у этого срока — время,
        # после которого неприменённый разбор файла сметается. Запись ослабляет
        # гейт на одну пару и потому стоит здесь письменно, как требует его
        # собственная докстрока.
        ("src/corecrm/app/imports/sweep.py", "timedelta длиной в окно"),
        # Фаза 11 (план 11-10): `DONE_WINDOW = timedelta(hours=24)` — окно поля
        # `done_24h` вкладки «Здоровье» («14 ходов за сутки»), а не окно сессии
        # мессенджера. Совпадение ровно в величине: у окна сессии предмет —
        # молчание собеседника, у этого окна — сколько работы контур сделал для
        # тенанта за сутки. Запись ослабляет гейт на одну пару и потому стоит
        # здесь письменно.
        ("src/corecrm/app/queries/health.py", "timedelta длиной в окно"),
    }
)


def window_declarations(source: str, where: str) -> tuple[tuple[str, str], ...]:
    """Все объявления окна сессии в разобранном исходнике: ``(модуль, форма)``.

    Разбор по AST: докстрока, объясняющая число, объявлением не является, и
    гейт на ней краснеть не должен — иначе его сужают, потом выключают.

    Номер строки в результат НЕ входит: он меняется от любой правки соседей, а
    закрытый список исключений, переписываемый при каждом сдвиге строк,
    перестают читать. Найденное ищется в модуле грепом по форме.
    """
    found: list[tuple[str, str]] = []
    tree = ast.parse(source)
    equivalents = _window_equivalents()

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            value = node.value
            if (
                names
                and isinstance(value, ast.Constant)
                and isinstance(value.value, int)
                and not isinstance(value.value, bool)
                and value.value in equivalents
                and any(_TIME_NAME_RE.search(name) for name in names)
            ):
                found.append((where, f"{names[0]} = {value.value}"))
        if isinstance(node, ast.Call) and _is_timedelta(node):
            hours = _timedelta_hours(node)
            if hours is not None and abs(hours - SESSION_WINDOW_HOURS) < 1e-9:
                found.append((where, "timedelta длиной в окно"))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for amount, unit in _SQL_INTERVAL_RE.findall(node.value):
                if abs(int(amount) * _UNIT_HOURS[unit.lower()] - SESSION_WINDOW_HOURS) < 1e-9:
                    found.append((where, f"interval '{amount} {unit}'"))
    return tuple(found)


def _is_timedelta(node: ast.Call) -> bool:
    """``timedelta(...)`` или ``datetime.timedelta(...)``."""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "timedelta"
    return isinstance(func, ast.Attribute) and func.attr == "timedelta"


def _timedelta_hours(node: ast.Call) -> float | None:
    """Длительность вызова в часах; ``None``, если аргументы не литералы."""
    if node.args:
        return None
    total = 0.0
    for keyword in node.keywords:
        if keyword.arg not in _TIMEDELTA_HOURS:
            return None
        if not isinstance(keyword.value, ast.Constant) or not isinstance(
            keyword.value.value, int | float
        ):
            return None
        total += float(keyword.value.value) * _TIMEDELTA_HOURS[keyword.arg]
    return total


def test_the_detector_finds_the_declaration_it_is_supposed_to_find() -> None:
    """Канарейка гейта, ОБЕ половины, на синтетическом исходнике.

    Прибор, зелёный на пустом множестве, обязан нести обе половины в том же
    файле (урок ``07-03``): без этого гейт был бы зелен потому, что ничего не
    ищет, и покраснел бы впервые через три плана.
    """
    assert window_declarations("SESSION_WINDOW_HOURS = 24", "x") != ()
    assert window_declarations("WINDOW_MINUTES = 1440", "x") != ()
    assert window_declarations("from datetime import timedelta\nW = timedelta(days=1)", "x") != ()
    assert window_declarations("SQL = \"where t > now() - interval '24 hours'\"", "x") != ()

    # Законная половина: число не про время и время не про окно — молчит.
    assert window_declarations("PAGE_SIZE = 24", "x") == ()
    assert window_declarations("SESSION_WINDOW_HOURS = 12", "x") == ()
    assert (
        window_declarations("from datetime import timedelta\nS = timedelta(minutes=5)", "x") == ()
    )
    # И главное: докстрока, ОБЪЯСНЯЮЩАЯ число, объявлением не является.
    assert window_declarations('"""Окно 24 часа: SESSION_WINDOW_HOURS = 24."""', "x") == ()


def test_the_window_is_declared_in_the_session_module_itself() -> None:
    """Защита от вакуумности: тот же прибор ОБЯЗАН найти дом числа."""
    found = window_declarations(SESSION_MODULE.read_text(encoding="utf-8"), "session.py")

    assert len(found) == 1, found


def test_the_window_number_has_exactly_one_home_in_the_backend_tree() -> None:
    """Второе объявление окна — красный. Дом числа исключён, остальное дерево — нет.

    Сверка на ТОЧНОЕ РАВЕНСТВО с закрытым списком, а не на «нет лишнего»:
    добавление записи в :data:`KNOWN_NOT_THE_SESSION_WINDOW` ослабляет гейт и
    обязано быть видно в диффе, удаление — тоже (форма
    ``tests/boundary/test_layering.py``).
    """
    modules = sorted(SOURCE_ROOT.rglob("*.py"))
    assert len(modules) > 100, "гейт разобрал подозрительно мало модулей — проверь корень"

    found: set[tuple[str, str]] = set()
    for module in modules:
        if module == SESSION_MODULE:
            continue
        relative = module.relative_to(BACKEND_ROOT).as_posix()
        found.update(window_declarations(module.read_text(encoding="utf-8"), relative))

    assert found == set(KNOWN_NOT_THE_SESSION_WINDOW), sorted(
        found ^ set(KNOWN_NOT_THE_SESSION_WINDOW)
    )


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Граница доказательства гейта стоит ПОД УЗЛОМ, а не остаётся прозой.

    Проза выпадает молча вместе с первым рефакторингом докстроки; узел — нет
    (урок ``07-03``, повторённый здесь дословно).
    """
    doc = __doc__ or ""

    assert "PAGE_SIZE = 24" in doc
    assert "Фронтенд гейтом не покрыт" in doc
    assert "AST" in doc


def test_the_only_excluded_literal_is_the_tenant_day_and_it_is_still_there() -> None:
    """Единственное ослабление гейта названо ПОИМЁННО и проверяется на месте.

    Список исключений сверяется на точное равенство, поэтому запись, потерявшая
    свой исходник, покраснела бы вместе с гейтом и без объяснения. Здесь она
    объяснена: ``interval '1 day'`` — граница СУТОК ТЕНАНТА в списке задач,
    совпадает с окном по длительности и не совпадает по смыслу.
    """
    #: Каждое ослабление — строка здесь: адрес, форма и УЛИКА в исходнике,
    #: доказывающая, что запись не осиротела. Список сверяется на точное
    #: равенство, поэтому и рост, и усыхание видны в диффе.
    #:
    #: Обе записи — совпадение по ВЕЛИЧИНЕ при расхождении по СМЫСЛУ, и это
    #: единственный довод, которым запись сюда попадает:
    #:
    #: * сутки тенанта в списке задач — граница дня, а не молчание собеседника;
    #: * срок жизни предпросмотра импорта (план ``10-15``) — время, после
    #:   которого неприменённый разбор файла сметается. У окна сессии предмет —
    #:   молчание собеседника; общего между ними ровно 24 часа и ничего больше.
    #: * окно «сделано за сутки» вкладки «Здоровье» (план ``11-10``) — сколько
    #:   работы контур сделал для тенанта за сутки; общего с окном сессии снова
    #:   ровно 24 часа.
    named = {
        (
            "src/corecrm/app/queries/tasks.py",
            "interval '1 day'",
            "date_trunc('day'",
        ),
        (
            "src/corecrm/app/imports/sweep.py",
            "timedelta длиной в окно",
            "PREVIEW_TTL",
        ),
        (
            "src/corecrm/app/queries/health.py",
            "timedelta длиной в окно",
            "DONE_WINDOW",
        ),
    }

    assert KNOWN_NOT_THE_SESSION_WINDOW == {(w, f) for w, f, _ in named}, sorted(
        KNOWN_NOT_THE_SESSION_WINDOW ^ {(w, f) for w, f, _ in named}
    )
    for where, _form, evidence in named:
        source = (BACKEND_ROOT / where).read_text(encoding="utf-8")
        assert evidence in source, (where, evidence)
