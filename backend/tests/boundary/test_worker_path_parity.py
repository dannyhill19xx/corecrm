"""Числа и литералы, объявленные ДВАЖДЫ — по разу в каждом дереве.

``backend`` и ``worker`` живут в разных окружениях и не импортируют друг друга
по построению (``D-16``: колесо движка пиннит ``fastapi``/``httpx`` против
версий бэкенда, отказ резолвера ``uv`` воспроизведён в ``worker/README.md``).
Поэтому всякий факт, нужный обоим, объявлен по разу с каждой стороны, а свести
объявления в одно место НЕЧЕМ. Прецедент и форма — ``nats_relay.py`` ↔
``worker/events.py``, узел
``tests/integration/test_outbox_relay.py::test_stream_config_parity_with_worker``.

ПОЧЕМУ У ЭТОЙ ПАРЫ ПРИБОР ОБЯЗАТЕЛЕН, А У ПАРЫ АГЕНТА — НЕТ
-----------------------------------------------------------

``DECIDE_PATH`` объявлен дважды и прибора не имеет намеренно: его докстрока
(``adapters/agent_worker.py``) говорит прямо — «расхождение не тихое, оно даёт
404 на первом же ходе». Ход агента идёт по событию письма и виден сразу.

**Разбор документа идёт фоном, и его отказ не видит НИКТО.** Консюмер
``docparse`` получает 404, документ остаётся в состоянии ``parsing``, и
навсегда: ни красной строки, ни пустой ленты, ни отказа человеку. Через неделю
это читается как «загрузка сломалась», и искать будут в загрузке. Ровно тот же
довод — у раскладки байтов: разошедшаяся раскладка даёт «байт нет в хранилище»,
и виноватым выглядит загрузчик.

ЧТО ЭТОТ ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ
---------------------------------------------

Доказывается СОГЛАСИЕ двух объявлений: путь ручки — сверкой литералов разбором
исходников, раскладка байтов — ЖИВЫМ вызовом бэкендовой функции против примера,
объявленного в воркере, соотношение таймаутов — импортом обеих величин.

НЕ доказывается, что ручка по этому пути существует и отвечает: это предмет
``worker/tests/test_parse_surface.py``, где она поднимается ``TestClient``'ом.
Здесь проверяется только то, что две стороны говорят об ОДНОМ пути.

**Канарейки ставятся на ПОДСАЖЕННЫХ строках, а не правкой рабочего дерева**
(правило ``08-02``): гейт, доказанный порчей дерева, доказывается ровно один
раз. Без канареек гейт был бы зелен и на дереве, где обеих констант нет вовсе,
— то есть в тот момент, когда он полезнее всего.
"""

from __future__ import annotations

import ast
import pathlib
import re
import uuid
from typing import Final

from corecrm.adapters.agent_worker import EXTRACT_PATH, TURN_TIMEOUT_SECONDS
from corecrm.adapters.document_worker import PARSE_PATH, PARSE_TIMEOUT_SECONDS
from corecrm.adapters.stt_worker import TRANSCRIBE_PATH, TRANSCRIBE_TIMEOUT_SECONDS
from corecrm.app.documents.storage import path_for

#: Корень репозитория. Гейт единственный в проекте, кому нужны ОБА дерева.
REPO: Final = pathlib.Path(__file__).resolve().parents[3]

WORKER_SURFACE: Final = REPO / "worker" / "src" / "corecrm_worker" / "http.py"
WORKER_PARSE: Final = REPO / "worker" / "src" / "corecrm_worker" / "parse.py"
BACKEND_CLIENT: Final = REPO / "backend" / "src" / "corecrm" / "adapters" / "document_worker.py"
BACKEND_AGENT_CLIENT: Final = REPO / "backend" / "src" / "corecrm" / "adapters" / "agent_worker.py"
BACKEND_STT_CLIENT: Final = REPO / "backend" / "src" / "corecrm" / "adapters" / "stt_worker.py"


def declared(source: str, name: str) -> str | None:
    """Правая часть объявления ``NAME: Final = ...`` или ``None``.

    ``None`` — отдельный исход, а не пустая строка: константа, ИСЧЕЗНУВШАЯ из
    одного дерева, обязана краснеть так же громко, как разошедшаяся. Сравнение
    двух ``""`` было бы зелёным ровно в этом случае.
    """
    found = re.search(rf"^{re.escape(name)}: Final = (.+)$", source, re.MULTILINE)
    return None if found is None else found.group(1).strip()


def literal(source: str, name: str) -> str | None:
    """Значение ГОЛОГО строкового литерала ``NAME: Final = ...`` верхнего уровня, или ``None``.

    Разбором, а не строкой исходника: пример раскладки с тенантом длиннее
    предела строки (100 знаков), и воркер законно пишет его неявной склейкой
    литералов в скобках — для ``ast`` это ОДИН ``Constant``. Выражение
    (``"a" + "b"``, вызов, f-строка) — уже не голый литерал, и вычислять его
    гейт не имеет права: такой пример читается как ``None``, то есть как
    отсутствующий.
    """
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            return None
    return None


def divergence(left: str, right: str, name: str) -> tuple[str | None, str | None] | None:
    """Пара значений, если они разошлись; ``None``, если согласны.

    Функция уровня модуля, а не выражение в ``assert``: правило сверки обязано
    быть прогоняемым на ПОДСАЖЕННОМ входе, иначе его правильность подтверждается
    только тем, что «на дереве всё зелено» (тот же довод, которым полоса эвала
    вынесла ``order_divergence`` из ассерта).
    """
    first, second = declared(left, name), declared(right, name)
    return None if (first is not None and first == second) else (first, second)


# ---------------------------------------------------------------------------
# 1. Путь ручки разбора
# ---------------------------------------------------------------------------


def test_the_parse_path_is_one_literal_declared_once_in_each_tree() -> None:
    """``PARSE_PATH`` воркера и бэкенда — одна строка, прочитанная из исходников.

    Импортировать чужое дерево нельзя, поэтому обе стороны читаются текстом. Со
    стороны бэкенда значение при этом ещё и ИМПОРТИРУЕТСЯ — так утверждается,
    что прочитанное объявление и есть то, которым ходит клиент, а не одноимённая
    константа где-то рядом.
    """
    worker_src = WORKER_SURFACE.read_text("utf-8")
    backend_src = BACKEND_CLIENT.read_text("utf-8")

    apart = divergence(worker_src, backend_src, "PARSE_PATH")
    assert apart is None, (
        f"PARSE_PATH разошёлся между деревьями: воркер {apart[0]!r}, "
        f"бэкенд {apart[1]!r}. Расхождение даёт документ, навсегда зависший в "
        f"состоянии parsing, — отказ, которого не видит никто"
    )
    assert declared(backend_src, "PARSE_PATH") == f'"{PARSE_PATH}"', (
        "прочитанное объявление — не то, которым ходит клиент"
    )
    assert PARSE_PATH.startswith("/internal/"), PARSE_PATH


def test_the_parity_rule_reddens_on_a_planted_divergence() -> None:
    """Канарейка: подсаженное расхождение находится, согласие — нет.

    Обе половины, потому что слепое правило (не находит ничего) и жадное
    (находит всегда) одинаково бесполезны.
    """
    same_a = 'PARSE_PATH: Final = "/internal/documents/parse"\n'
    same_b = 'PARSE_PATH: Final = "/internal/documents/parse"\n'
    moved = 'PARSE_PATH: Final = "/internal/documents/parse-v2"\n'
    absent = "PARSE_PATH = 'нет объявления Final'\n"

    assert divergence(same_a, same_b, "PARSE_PATH") is None
    assert divergence(same_a, moved, "PARSE_PATH") == (
        '"/internal/documents/parse"',
        '"/internal/documents/parse-v2"',
    )
    assert divergence(same_a, absent, "PARSE_PATH") == ('"/internal/documents/parse"', None), (
        "константа, ИСЧЕЗНУВШАЯ из одного дерева, обязана краснеть так же, как "
        "разошедшаяся: иначе переименование пройдёт молча"
    )
    assert divergence(absent, absent, "PARSE_PATH") == (None, None), (
        "два отсутствия — не согласие: гейт, зелёный на дереве без объявлений, "
        "молчит ровно тогда, когда он полезнее всего"
    )


def test_the_extract_path_is_one_literal_declared_once_in_each_tree() -> None:
    """``EXTRACT_PATH`` воркера и канала агента — одна строка (план ``08-10``).

    **Третья пара, и прибор ей нужен по тому же доводу, что разбору, а не по
    доводу ``DECIDE_PATH``.** Расхождение пути решений даёт 404 на первом же
    ходе — громкий отказ. Расхождение ЭТОГО пути тоже даёт 404, но канал
    превращает его в ``AgentChannelUnavailable``, ход эскалирует с причиной
    ``model_down``, и человек читает «агенту нечем было думать» — симптом,
    указывающий на МОДЕЛЬ, при живой модели и разошедшемся пути. Искать будут
    там, где не сломано.
    """
    worker_src = WORKER_SURFACE.read_text("utf-8")
    backend_src = BACKEND_AGENT_CLIENT.read_text("utf-8")

    apart = divergence(worker_src, backend_src, "EXTRACT_PATH")
    assert apart is None, (
        f"EXTRACT_PATH разошёлся между деревьями: воркер {apart[0]!r}, "
        f"бэкенд {apart[1]!r}. Расхождение даёт ход, эскалирующий «модель "
        f"недоступна» при полностью живой модели"
    )
    assert declared(backend_src, "EXTRACT_PATH") == f'"{EXTRACT_PATH}"', (
        "прочитанное объявление — не то, которым ходит канал"
    )
    assert EXTRACT_PATH.startswith("/internal/"), EXTRACT_PATH
    assert EXTRACT_PATH != PARSE_PATH, (
        "извлечение и разбор поехали по одному адресу: у них разная физика и "
        "разные потребители, и слитый путь сделал бы их неразличимыми для роутера"
    )


# ---------------------------------------------------------------------------
# 2. Раскладка байтов в хранилище
# ---------------------------------------------------------------------------


def test_the_layout_the_worker_declares_is_the_layout_the_backend_computes() -> None:
    """Пример из воркера сверяется с ЖИВЫМ вызовом бэкендовой функции.

    Сверять регекспы двух реализаций было бы сверкой написания: формы записи у
    них законно разные. Сверяется ЗНАЧЕНИЕ — путь известного хэша известного
    ТЕНАНТА (план ``12.1-07``: каталог тенанта — первая ступень пути, ``D-09-20``).

    Расхождение здесь тише, чем у пути ручки: оно даёт «байт нет в хранилище»,
    то есть документ, зависший в ``parsing``, и виноватым будет выглядеть
    загрузчик, который свою работу сделал. Расхождение в ТЕНАНТЕ ещё тише: воркер,
    читающий старую раскладку, нашёл бы байты, которых у контура уже нет, — до
    переноса лежащих файлов (``12.1-08``) это выглядело бы как работа.
    """
    parse_src = WORKER_PARSE.read_text("utf-8")
    # Разбором, а не ``eval``: гейт читает ЧУЖОЕ дерево, и право вычислять его
    # код он брать не должен даже ради удобства сверки. Отсюда же требование к
    # воркеру объявлять все три значения голыми литералами (:func:`literal`).
    resolved_tenant = literal(parse_src, "SAMPLE_TENANT")
    resolved_hash = literal(parse_src, "SAMPLE_HASH")
    resolved_path = literal(parse_src, "SAMPLE_PATH")
    assert (
        resolved_tenant is not None and resolved_hash is not None and resolved_path is not None
    ), (
        "воркер перестал объявлять пример раскладки (тенант, хэш, путь) голыми литералами — "
        "сверять стало нечем без вычисления чужого кода"
    )

    computed = path_for(uuid.UUID(resolved_tenant), resolved_hash).as_posix()
    assert computed == resolved_path, (
        f"раскладка разошлась: бэкенд считает {computed!r}, воркер объявляет {resolved_path!r}"
    )
    assert resolved_path.startswith(f"{resolved_tenant}/"), (
        f"пример воркера не начинается каталогом тенанта: {resolved_path!r}"
    )


def test_the_layout_canary_catches_a_planted_example() -> None:
    """Канарейка раскладки: подменённый пример находится.

    Без неё узел выше был бы зелен и на примере, разошедшемся с собственной
    функцией воркера, — то есть доказывал бы согласие с комментарием. Среди
    подсаженных — путь БЕЗ тенанта, то есть старая раскладка: ровно то, что
    вернула бы откатившаяся половина пары.
    """
    known = "0123456789abcdef" * 4
    tenant = "01234567-89ab-4cde-8f01-23456789abcd"
    computed = path_for(uuid.UUID(tenant), known).as_posix()
    assert computed == f"{tenant}/01/23/{known}"
    assert computed != f"01/23/{known}", "путь без тенанта не отличён от пути с тенантом"
    assert computed != f"{tenant}/0123/45/{known}"
    assert computed != f"{tenant.upper()}/01/23/{known}"
    assert computed != known


def test_the_literal_reader_takes_only_bare_literals() -> None:
    """Канарейка читателя примера: склейка в скобках — литерал, выражение — нет.

    Обе половины: слепой читатель (не находит склейку) сделал бы пару
    несверяемой, жадный (вычисляет выражение) взял бы право исполнять чужой код.
    """
    planted = (
        'SAMPLE_PATH: Final = (\n    "aa/"\n    "bb"\n)\n'
        'SAMPLE_SUM: Final = "aa/" + "bb"\n'
        "SAMPLE_CALL: Final = str(1)\n"
    )
    assert literal(planted, "SAMPLE_PATH") == "aa/bb"
    assert literal(planted, "SAMPLE_SUM") is None
    assert literal(planted, "SAMPLE_CALL") is None
    assert literal(planted, "SAMPLE_ABSENT") is None


# ---------------------------------------------------------------------------
# 3. Таймаут клиента против времени, которое ручка законно занимает
# ---------------------------------------------------------------------------


def test_the_parse_client_is_not_stricter_than_the_queue_it_calls() -> None:
    """Клиент разбора ждёт ДОЛЬШЕ, чем слот может законно держать чужой.

    Разбор берёт тот же единственный слот к модели, что вопрос человека и ход
    агента, и стоит НИЖЕ обоих. Значит документ может ждать ровно столько,
    сколько длится чужая работа: у хода агента собственный клиент ждёт
    :data:`~corecrm.adapters.agent_worker.TURN_TIMEOUT_SECONDS`. Клиент разбора,
    более строгий, обрывал бы соединение на документе, который просто стоит в
    очереди, — и симптом читался бы как «разбор не работает», а не «очередь
    занята».

    Узел импортирует ОБЕ величины, а не повторяет числа: вырастет таймаут хода —
    покраснеет он, а не контур.
    """
    assert PARSE_TIMEOUT_SECONDS > TURN_TIMEOUT_SECONDS, (
        f"клиент разбора ждёт {PARSE_TIMEOUT_SECONDS} с при таймауте хода "
        f"{TURN_TIMEOUT_SECONDS} с: разбор оборвётся раньше, чем освободится слот"
    )


def test_the_transcribe_path_is_one_literal_declared_once_in_each_tree() -> None:
    """``STT_PATH`` воркера и ``TRANSCRIBE_PATH`` бэкенда — одна строка (``09-09``).

    **ТРЕТЬЯ пара под прибором, и довод у неё тот же, что у разбора, только
    дороже.** Расшифровка идёт ФОНОМ по событию присоединения записи; её 404 не
    увидит никто, а звонок останется в состоянии ``queued`` навсегда — то есть
    человек будет читать «В очереди на расшифровку» у звонка, которого никто не
    расшифровывает. Через неделю это прочтут как «телефония не работает», и
    искать будут в телефонии.

    Имена констант РАЗНЫЕ (``STT_PATH`` против ``TRANSCRIBE_PATH``), поэтому
    :func:`divergence` здесь не применим: он сверяет объявления ОДНОГО имени.
    Сверяются значения, и со стороны бэкенда значение ещё и импортируется.
    """
    worker_side = declared(WORKER_SURFACE.read_text("utf-8"), "STT_PATH")
    backend_side = declared(BACKEND_STT_CLIENT.read_text("utf-8"), "TRANSCRIBE_PATH")

    assert worker_side is not None, "воркер перестал объявлять STT_PATH константой"
    assert backend_side is not None, "клиент перестал объявлять TRANSCRIBE_PATH константой"
    assert worker_side == backend_side, (
        f"путь расшифровки разошёлся между деревьями: воркер {worker_side!r}, "
        f"бэкенд {backend_side!r}. Расхождение даёт звонок, навсегда зависший в "
        f"состоянии queued, — отказ, которого не видит никто"
    )
    assert backend_side == f'"{TRANSCRIBE_PATH}"', (
        "прочитанное объявление — не то, которым ходит клиент"
    )
    assert TRANSCRIBE_PATH.startswith("/internal/"), TRANSCRIBE_PATH


def test_the_transcribe_client_is_not_stricter_than_the_queue_it_calls() -> None:
    """Клиент расшифровки ждёт ДОЛЬШЕ клиента разбора, и это арифметика ранга.

    Класс ``stt`` стоит ПОСЛЕДНИМ в ``admission.DEFAULT_CLASSES`` (план
    ``09-05``), то есть ниже и вопроса человека, и хода агента, и разбора.
    Значит до начала собственной работы звонок ждёт чужую ЦЕЛИКОМ, включая
    разбор. Клиент, более строгий, обрывал бы звонок, который просто стоит в
    очереди.

    Узел импортирует ОБЕ величины, а не повторяет числа: вырастет таймаут
    разбора — покраснеет он, а не контур заказчика.
    """
    assert TRANSCRIBE_TIMEOUT_SECONDS > PARSE_TIMEOUT_SECONDS, (
        f"клиент расшифровки ждёт {TRANSCRIBE_TIMEOUT_SECONDS} с при таймауте разбора "
        f"{PARSE_TIMEOUT_SECONDS} с: расшифровка оборвётся раньше, чем освободится слот"
    )


# ---------------------------------------------------------------------------
# 4. Почему пары вообще существуют
# ---------------------------------------------------------------------------


def test_neither_tree_imports_the_other() -> None:
    """Причина обеих пар — под узлом, а не в прозе.

    В день, когда пакеты научатся импортировать друг друга, дублирование
    перестанет быть необходимым, и этот гейт обязан стать первым местом, где об
    этом скажут вслух: два объявления без необходимости — это просто два
    объявления.
    """
    backend_src = BACKEND_CLIENT.read_text("utf-8")
    worker_src = WORKER_SURFACE.read_text("utf-8") + WORKER_PARSE.read_text("utf-8")

    assert not re.search(r"^\s*(import|from)\s+corecrm_worker\b", backend_src, re.MULTILINE), (
        "бэкенд импортирует пакет воркера — тогда второе объявление лишнее"
    )
    assert not re.search(r"^\s*(import|from)\s+corecrm\b", worker_src, re.MULTILINE), (
        "воркер импортирует пакет бэкенда — тогда второе объявление лишнее"
    )


def test_the_gate_declares_the_boundary_of_its_own_proof() -> None:
    """Три утверждения раздела границы стоят под узлом, а не в прозе.

    Объявление, оставшееся прозой, выпадает молча вместе с первым
    рефакторингом докстроки (образец — ``test_span_source_kind.py``).
    """
    doc = __doc__ or ""
    _, _, why = doc.partition("ПОЧЕМУ У ЭТОЙ ПАРЫ ПРИБОР ОБЯЗАТЕЛЕН")
    assert "404 на первом же ходе" in why, "довод про громкий отказ агента исчез"
    assert "не видит НИКТО" in why, "довод про тихий отказ разбора исчез"

    _, _, boundary = doc.partition("ЧТО ЭТОТ ГЕЙТ ДОКАЗЫВАЕТ И ЧЕГО НЕ ДОКАЗЫВАЕТ")
    assert "test_parse_surface.py" in boundary, "чужой предмет назван не был"
    assert "ПОДСАЖЕННЫХ" in boundary, "правило постановки канареек исчезло"
