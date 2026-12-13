"""CHAN-07: у заглушки канала ДВА дома, и гейт краснеет, когда дом остался один.

Локед-решение фазы: причина заглушки живёт в контракте (её видит человек) И в
строке лога (её читает эксплуатация). Дома два, потому что читатели разные:
**интерфейс не читает тот, кто чинит, а лог не читает тот, кто продаёт**. Дом,
отвалившийся молча, — это ровно та тихая заглушка, которую ограничение продукта
запрещает.

========================  ===============================================
дом                       кто читает и зачем
========================  ===============================================
значение наружу           человек: ОДНА причина по приоритету и «что дальше»
строка ``channel.stub``   эксплуатация: ВСЕ действующие причины и основание
========================  ===============================================

ЧТО ЭТОТ ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

**Этот гейт доказывает МОДУЛЬ, а не продукт, и говорит это вслух.** Он берёт
:func:`~corecrm.app.messenger.stub.stub_reason` и
:func:`~corecrm.app.messenger.stub.emit_channel_stub` и утверждает, что каждая
из пяти причин достижима в обоих домах ПРИ ВЫЗОВЕ ЭТИХ ФУНКЦИЙ. Он **не**
утверждает, что продукт их зовёт: сегодня ни одна из трёх точек эмиссии не
существует — команда отправки строится планом ``07-06``, цикл приёма и забор
очереди — планом ``07-11``.

**Продуктовый узел адресован, а не подразумевается:** узел, доказывающий, что
три названные точки (:data:`~corecrm.app.messenger.stub.STUB_EMISSION_SITES`)
действительно зовут ``emit_channel_stub``, живёт в
``tests/integration/test_channel_stub.py`` и заводится планом ``07-11``, когда
все три точки существуют. Без этой записи гейт модуля выдавал бы себя за гейт
продукта — случай №4 каталога холостых проб («проба адресована не тому дому»),
который фазе 6 стоил отдельного разбора. Граница объявлена здесь, потому что
гейт, честно называющий, чего он НЕ проверяет, стоит трёх, которые молчат; и
сама эта запись стоит под сторожем
:func:`test_the_gate_declares_the_boundary_of_its_own_proof` — иначе она была бы
прозой, а проза выпадает молча.

**Эндпоинты состояния точкой эмиссии НЕ являются, и довод записан:** чтение
состояния — не обращение к каналу, а строка на каждый рендер вкладки настроек
утопила бы лог тем самым событием, ради которого он ведётся.

**Гейт заведён RED-первым, до эмиссии** (правило ``05-18``): гейт, приезжающий
вслед за первым домом, не действует ровно в тот момент, когда дом пишут.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Final

import pytest

from corecrm.app.messenger.channels import CHANNELS, Channel
from corecrm.app.messenger.stub import (
    STUB_EMISSION_SITES,
    STUB_PRIORITY,
    STUB_RESOLUTIONS,
    STUB_SOURCES,
    ChannelStubReason,
    emit_channel_stub,
    resolution,
    source_of,
    stub_reason,
    stub_reasons,
)

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SOURCE_ROOT: Final[Path] = BACKEND_ROOT / "src" / "corecrm"
MESSENGER_ROOT: Final[Path] = SOURCE_ROOT / "app" / "messenger"

#: Ключ события второго дома. Событие — ключ, а не f-строка (правило
#: ``corecrm.logging``): склеенная строка не сканируется и не ищется.
STUB_EVENT: Final = "channel.stub"

#: Имена методов логгера. Список широкий намеренно: писатель, ушедший на
#: ``info`` вместо ``warning``, остаётся вторым писателем.
_LOG_METHODS: Final = frozenset(
    {"debug", "info", "warning", "error", "exception", "critical", "msg", "log"}
)

#: Признаки секрета в имени аргумента. Токен канала не является аргументом ни
#: одной функции модуля — это утверждение о СИГНАТУРАХ, а не о дисциплине
#: вызывающего: то, чего у функции нет, она не напишет в лог.
_SECRET_LIKE: Final = ("token", "secret", "password", "api_key", "apikey", "credential")


class Recorder:
    """Приёмник строк вместо ``structlog``.

    Логгер приезжает АРГУМЕНТОМ, а не берётся модулем: слой ``app`` не заводит
    себе инфраструктуру (контракт import-linter), а узел получает возможность
    прочитать поля, а не текст отрендеренной строки.
    """

    def __init__(self) -> None:
        self.lines: list[tuple[str, dict[str, Any]]] = []

    def warning(self, event: str, **fields: Any) -> None:
        self.lines.append((event, fields))


def _lone(reason: ChannelStubReason) -> Channel:
    """Обстановка, в которой действует РОВНО одна названная причина.

    Обстановка строится ИМЕНЕМ причины, а не выборкой из ``STUB_PRIORITY``: узел,
    собирающий вход из той же константы, которую проверяет, зелен по построению
    (случай №3 каталога холостых проб). Запись синтетическая намеренно — у
    ``whatsapp`` причины перекрывают друг друга, и на нём проверить достижимость
    каждой по отдельности нельзя (случай №1: рубеж держит другой механизм).
    """
    # ``label`` обязателен и умолчания не имеет (план 07-07): канал без подписи
    # вырождался бы в машинный ключ внутри ЗАМОРОЖЕННОГО заголовка сессии.
    return Channel(key="проба", label="Проба", out_of_perimeter=False, inherent_stub=(reason,))


def _live(reason: ChannelStubReason) -> tuple[ChannelStubReason, ...]:
    return stub_reasons(_lone(reason), enabled=True, forbidden_by_law=False, reachable=True)


# ---------------------------------------------------------------------------
# Граница доказательства — объявлена и стоит под сторожем
# ---------------------------------------------------------------------------


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Гейт обязан говорить, чего он НЕ доказывает, — и говорить адресом.

    Объявление, оставшееся прозой, выпадает молча вместе с первым рефакторингом
    докстроки; поэтому оно проверяемо. Три вещи обязаны быть названы: что
    доказывается модуль, где живёт продуктовый узел и какой план его заводит.
    """
    doc = (__doc__ or "").lower()
    assert "доказывает модуль, а не продукт" in doc
    assert "tests/integration/test_channel_stub.py" in doc
    assert "07-11" in doc
    assert "эндпоинты состояния точкой эмиссии не являются" in doc


def test_the_three_emission_sites_are_named_by_a_constant_and_not_verbally() -> None:
    """Три точки вызова объявлены поимённо КОНСТАНТОЙ.

    Устная договорённость о точках эмиссии не переживает план, который эти точки
    пишет. Каждая запись называет модуль и план, который его строит, — то есть
    адрес, по которому продуктовый узел ``07-11`` пойдёт проверять.
    """
    assert len(STUB_EMISSION_SITES) == 3
    assert len(set(STUB_EMISSION_SITES)) == 3
    for site in STUB_EMISSION_SITES:
        assert ".py" in site, f"точка эмиссии без адреса модуля: {site}"
        assert "07-" in site, f"точка эмиссии без плана-строителя: {site}"
    joined = " ".join(STUB_EMISSION_SITES)
    assert "telegram_send.py" in joined
    assert "cli.py" in joined


# ---------------------------------------------------------------------------
# Дом первый: значение, уезжающее человеку
# ---------------------------------------------------------------------------


def test_every_reason_reaches_the_contract_home() -> None:
    """Каждая из пяти причин уезжает НАРУЖУ и несёт исход.

    Проверка идёт ЧЕРЕЗ живую :func:`stub_reason`, а не через таблицу рядом:
    причина, отфильтрованная по дороге к человеку («правовую покажем только в
    логе»), выпала бы из контракта, оставшись в перечислении, — и таблица этого
    не заметила бы.
    """
    for reason in ChannelStubReason:
        handed_out = stub_reason(
            _lone(reason), enabled=True, forbidden_by_law=False, reachable=True
        )
        assert handed_out is reason, f"причина {reason} до человека не доезжает"
        assert handed_out.value == str(reason), "значение контракта разошлось с ключом"
        assert resolution(reason) in STUB_RESOLUTIONS
    assert set(STUB_PRIORITY) == set(ChannelStubReason)


# ---------------------------------------------------------------------------
# Дом второй: строка лога
# ---------------------------------------------------------------------------


def test_every_reason_reaches_the_log_home() -> None:
    """Каждая из пяти причин попадает в строку ``channel.stub``.

    Красный в эту сторону — это дом, отвалившийся молча: заглушка осталась на
    экране, а эксплуатация о ней не знает.
    """
    for reason in ChannelStubReason:
        log = Recorder()
        emit_channel_stub(_lone(reason), _live(reason), log=log)
        assert len(log.lines) == 1, f"причина {reason} не написала ни одной строки"
        event, fields = log.lines[0]
        assert event == STUB_EVENT
        assert fields["channel"] == "проба"
        assert fields["reason"] == reason.value
        assert reason.value in fields["reasons"]


def test_the_log_writes_all_the_reasons_while_the_contract_hands_out_one() -> None:
    """У эксплуатации полнота важнее краткости, у человека — определённость.

    Обстановка WhatsApp с тремя одновременными причинами: наружу уезжает
    ``forbidden_by_law``, в лог — все три, и порядок в логе тот же приоритетный.
    """
    whatsapp = CHANNELS["whatsapp"]
    live = stub_reasons(whatsapp, enabled=True, forbidden_by_law=True, reachable=False)
    assert len(live) == 3

    log = Recorder()
    emit_channel_stub(whatsapp, live, log=log)
    _, fields = log.lines[0]
    assert fields["reason"] == ChannelStubReason.FORBIDDEN_BY_LAW.value
    assert fields["reasons"] == [reason.value for reason in live]
    assert len(fields["reasons"]) == 3


def test_the_basis_reaches_the_log_only_where_the_act_exists() -> None:
    """Основание в логе — обе половины.

    У двух причин адрес первоисточника непуст, у трёх поле отсутствует вовсе.
    Пустая строка вместо отсутствия была бы «основанием, которого нет», то есть
    тем же украшением, только в логе.
    """
    for reason in ChannelStubReason:
        log = Recorder()
        emit_channel_stub(_lone(reason), _live(reason), log=log)
        _, fields = log.lines[0]
        if reason in STUB_SOURCES:
            assert fields["source"] == source_of(reason)
            assert fields["source"]
        else:
            assert "source" not in fields, f"у {reason} в логе появилось основание"


def test_a_channel_that_works_writes_nothing() -> None:
    """Пустой список причин строки не пишет.

    Строка «заглушки нет» на каждое обращение к работающему каналу утопила бы лог
    тем самым событием, ради которого он ведётся, — тот же довод, по которому
    эндпоинты состояния не являются точкой эмиссии.
    """
    log = Recorder()
    emit_channel_stub(CHANNELS["telegram"], (), log=log)
    assert log.lines == []


# ---------------------------------------------------------------------------
# Писатель один, и токена у него нет
# ---------------------------------------------------------------------------


def _call_sites_of_the_event() -> list[str]:
    """Все места в продукте, где пишется событие ``channel.stub``."""
    sites: list[str] = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"))
        holders: dict[ast.AST, str] = {}
        for holder in ast.walk(tree):
            if isinstance(holder, ast.FunctionDef | ast.AsyncFunctionDef):
                for child in ast.walk(holder):
                    holders.setdefault(child, holder.name)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in _LOG_METHODS or not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and first.value == STUB_EVENT:
                where = holders.get(node, "<модуль>")
                sites.append(f"{path.relative_to(SOURCE_ROOT).as_posix()}::{where}")
    return sites


def test_the_second_home_has_exactly_one_writer() -> None:
    """Прямых ``log.warning("channel.stub", …)`` в продукте не бывает.

    Второй писатель означал бы, что поля разойдутся при первой же новой причине:
    один напишет ``reasons``, другой забудет, и лог станет неполным ровно там,
    где полнота — вся его работа. Утверждается РАЗБОРОМ исходников, а не грепом:
    объяснение этого правила, написанное рядом, не имеет права красить гейт.
    """
    assert _call_sites_of_the_event() == ["app/messenger/stub.py::emit_channel_stub"]


def test_no_token_is_an_argument_of_this_module() -> None:
    """Токен канала не попадает в лог ПО ПОСТРОЕНИЮ.

    Он не является аргументом ни одной функции модуля — значит написать его
    некому. Утверждается разбором сигнатур: дисциплина вызывающего не проверяется
    ничем, а отсутствующий параметр проверяется машиной.

    Секрет живёт ПУТЁМ, а не значением (``app.messenger_channel.token_file``,
    ревизия ``0026``), и читает его адаптер — этажом выше.
    """
    offenders: list[str] = []
    for path in sorted(MESSENGER_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            args = node.args
            names = [
                argument.arg
                for argument in (*args.posonlyargs, *args.args, *args.kwonlyargs)
                if argument is not None
            ]
            for extra in (args.vararg, args.kwarg):
                if extra is not None:
                    names.append(extra.arg)
            for name in names:
                if any(mark in name.lower() for mark in _SECRET_LIKE):
                    offenders.append(f"{path.name}::{node.name}({name})")
    assert not offenders, f"секрет стал аргументом модуля заглушки: {offenders}"


def test_the_writer_takes_the_logger_and_does_not_fetch_one() -> None:
    """Логгер приезжает аргументом: слой ``app`` не заводит инфраструктуру.

    Заодно это и есть то, что делает второй дом проверяемым: узел читает ПОЛЯ, а
    не отрендеренную строку, и потому краснеет на пропавшем поле, а не только на
    пропавшей строке.
    """
    tree = ast.parse((MESSENGER_ROOT / "stub.py").read_text("utf-8"))
    writer = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "emit_channel_stub"
    )
    assert [argument.arg for argument in writer.args.kwonlyargs] == ["log"]
    with pytest.raises(TypeError):
        emit_channel_stub(CHANNELS["telegram"], ())  # type: ignore[call-arg]


def test_the_module_of_the_second_home_does_not_import_structlog() -> None:
    """``structlog`` в модуль не импортируется — ни прямо, ни через ``logging``.

    Контракт слоёв держит это и без узла, но здесь у запрета своя работа:
    писатель, взявший логгер сам, перестал бы быть проверяемым — узел читал бы
    глобальную конфигурацию процесса вместо полей строки.
    """
    tree = ast.parse((MESSENGER_ROOT / "stub.py").read_text("utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    assert "structlog" not in imported
    assert "corecrm" not in imported or "corecrm.logging" not in imported
