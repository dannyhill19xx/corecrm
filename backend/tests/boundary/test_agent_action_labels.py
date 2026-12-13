"""P5-14: полноту закрытого словаря подписей охраняет РЕЕСТР, а не аккуратность.

Два закрытых словаря фазы 5 живут в ``frontend/src/lib/copy.ts``, а правда о том,
каким они обязаны быть, живёт в бэкенде: набор agent-команд объявляет реестр
(:func:`~corecrm.app.tool_registry.model_facing_commands`), набор ключей
``blocker`` — ``CHECK`` ДЕЙСТВУЮЩЕЙ ревизии (``0014`` объявила его восемью
ключами, ``0015`` заменила ограничение девятью; какая из двух действует, решает
один общий читатель — ``tests.agent_blocker_support``). Гейт сводит их и
краснеет, когда они расходятся.

**Почему гейт живёт в бэкенде, а не рядом со словарём.** Источник правды о наборе
инструментов агента — реестр команд. Гейт на стороне фронтенда читал бы КОПИЮ
списка (фикстуру, снимок OpenAPI, свой перечень) и оставался бы зелёным на
устаревшей копии — то есть проверял бы согласие копии с копией. Здесь он
импортирует реестр и читает `copy.ts` как текст: ровно тот приём, которым
``test_layering`` читает ``pyproject.toml``, а ``test_openapi_contract`` — снимок
документа у потребителя.

**Красный в ОБЕ стороны, и это несущее свойство.**

* нет подписи у команды — строка ленты покажет человеку машинное имя
  (``client.update_fields``) либо исчезнет вовсе: обоснование без действия;
* есть подпись у несуществующей команды — словарь пережил сужение
  agent-поверхности молча. Ровно это сужение планирует ``05-17`` (вмешательство 3
  спайка S4): если оно случится, гейт покраснеет здесь, а не проявится мёртвой
  строкой в интерфейсе через два плана.

Поэтому сверка идёт **на точное равенство множеств**, а не на включение — та же
асимметрия, что у ``exhaustive_ignores`` в ``test_layering``: ослабление обязано
краснеть так же, как нарушение.

**Исключение ровно одно и оно объявлено реестром, а не здесь.** Канал вывода
агента (:data:`~corecrm.app.commands.base.AGENT_OUTPUT_COMMANDS`) не является
предлагаемым действием и подписи не требует — но вычитается он не списком в этом
файле, а тем, что :func:`model_facing_commands` его уже не отдаёт. Второе место,
где записано «что является инструментом агента», — это второе место, где оно
может разойтись с первым.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import pytest

from corecrm.app.agent.loop import ARG_LABELS
from corecrm.app.commands.base import AGENT_OUTPUT_COMMANDS
from corecrm.app.tool_registry import skeleton_model_facing_commands
from tests.agent_blocker_support import acting_blocker_declaration

BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
REPO_ROOT: Final[Path] = BACKEND_ROOT.parent

#: Словарь строк интерфейса. Живёт у потребителя контракта — там же, где
#: `openapi.json`, и по той же причине.
COPY_TS: Final[Path] = REPO_ROOT / "frontend" / "src" / "lib" / "copy.ts"

# Путь к ревизии словаря ``blocker`` здесь НЕ объявлен: с ревизии ``0015``
# словарь живёт в двух файлах, и «какой из них действует» — вопрос, на который
# отвечает один общий читатель (`tests.agent_blocker_support`). Второй путь к
# тому же предмету и есть способ разойтись: гейт, прибитый к ``0014``, был бы
# зелен на устаревшем наборе ровно с того дня, как ``0015`` изменила действующий.

#: Как чинить. Тест, который говорит «расходится», но не говорит «сделай так»,
#: чинят удалением.
FIX_ACTIONS: Final[str] = (
    "приведите AGENT_ACTIONS в frontend/src/lib/copy.ts в соответствие с реестром: "
    "у КАЖДОЙ agent-команды обязана быть русская подпись, и ни одной подписи "
    "у команды, которой в реестре нет (05-UI-SPEC § Действия, P5-14)"
)

FIX_BLOCKERS: Final[str] = (
    "приведите AGENT_BLOCKERS в frontend/src/lib/copy.ts в соответствие с CHECK "
    "ДЕЙСТВУЮЩЕЙ ревизии: словарь интерфейса и ограничение базы описывают ОДИН "
    "набор исходов, и первый же исход, который они опишут по-разному, станет "
    "невидимым"
)

#: Отсутствие фронтенда — НАЗВАННЫЙ пропуск, а не тихий проход. Пропущенный гейт
#: и зелёный гейт неразличимы в отчёте, если причина не напечатана.
needs_frontend = pytest.mark.skipif(
    not COPY_TS.exists(),
    reason=f"{COPY_TS} отсутствует — прогон вне репозитория, сверять нечего",
)


def _strip_comments(text: str) -> str:
    """Убрать комментарии, сохранив длину строк.

    Без этого гейт читал бы имена команд из ПОЯСНЕНИЯ к словарю — а пояснение
    рядом со словарём обязано называть команды, иначе оно ничего не объясняет.
    Тот же приём и та же причина, что у ``stripComments`` в
    ``frontend/src/test/design-lint.test.ts``.
    """
    without_blocks = re.sub(
        r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S
    )
    return re.sub(
        r"(^|[^:])//[^\n]*",
        lambda m: m.group(1) + " " * (len(m.group()) - len(m.group(1))),
        without_blocks,
    )


#: Пара «ключ: 'значение'» объектного литерала TS. Ключ бывает закавычен (имя
#: команды содержит точку и иначе невыразимо) и не закавычен — читаются оба, а не
#: одна форма: парсер, знающий половину синтаксиса, отдаёт УСЕЧЁННЫЙ словарь, и
#: гейт краснеет не о том.
_TS_PAIR = re.compile(
    r"^\s*(?:'(?P<quoted>[^']+)'|(?P<bare>[A-Za-z_]\w*))\s*:\s*'(?P<value>(?:[^'\\]|\\.)*)'",
    re.M,
)


def object_pairs(source: str, name: str) -> dict[str, str]:
    """Пары объектного литерала ``export const {name} = { … }`` из текста TS.

    Возвращает пустой словарь, если объявления нет, — и это отличается от
    «словарь пуст» ровно тем, что проверяет :func:`test_the_parser_is_not_blind`:
    парсер, промахнувшийся мимо объявления, сделал бы гейт зелёным на ПУСТОМ
    множестве, то есть выключил бы его молча.
    """
    body = re.search(
        rf"export const {re.escape(name)}\b[^=]*=\s*\{{(?P<body>.*?)^\}}",
        _strip_comments(source),
        flags=re.S | re.M,
    )
    if body is None:
        return {}
    return {
        (match.group("quoted") or match.group("bare")): match.group("value")
        for match in _TS_PAIR.finditer(body.group("body"))
    }


def object_keys(source: str, name: str) -> frozenset[str]:
    """Только ключи. Обёртка над :func:`object_pairs` — парсер один."""
    return frozenset(object_pairs(source, name))


def registry_commands() -> frozenset[str]:
    """Имена команд СКЕЛЕТА, которые модель видит в tool-блоке.

    **Скелета, а не всей установки — по ПРОИСХОЖДЕНИЮ** (план ``12-11``, UI-SPEC
    P12-19). В сборке заказчика рядом стоит слой, и его инструменты видны
    ``model_facing_commands()``. Подписи слоя в ``copy.ts`` нет и быть не может (имя
    заказчика в скелете — падающий тест): она приезжает ДАННЫМИ из ``Meta`` команды
    слоя, и её обязательность держит загрузчик на старте. Гейт, сверяющий словарь
    скелета со всей установкой, покраснел бы у заказчика на верном коде. Различие —
    по записи загрузчика (``skeleton_model_facing_commands``), а не по списку имён;
    узел ``tests/unit/test_layer_loader.py::test_g1_…`` прогоняет этот гейт в
    процессе с установленным образцом слоя.
    """
    return frozenset(name for name, _ in skeleton_model_facing_commands())


@needs_frontend
def test_every_agent_command_has_a_russian_label() -> None:
    """У каждой команды tool-блока есть подпись. Появится девятая — красный."""
    labels = object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_ACTIONS")
    missing = sorted(registry_commands() - labels)
    assert not missing, (
        f"agent-команды без русской подписи: {missing}. Такая команда попадёт в ленту "
        f"машинным именем либо исчезнет из обоснования вовсе. {FIX_ACTIONS}"
    )


@needs_frontend
def test_no_label_survives_a_command_that_left_the_surface() -> None:
    """Лишняя подпись — тоже красный: сужение поверхности не пройдёт молча."""
    labels = object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_ACTIONS")
    extra = sorted(labels - registry_commands())
    assert not extra, (
        f"подписи без команды в реестре: {extra}. Либо команду сняли с agent-поверхности "
        f"и словарь не заметил, либо подпись выдумана. {FIX_ACTIONS}"
    )


@needs_frontend
def test_the_output_channel_of_the_agent_needs_no_label() -> None:
    """``agent.propose`` — способ ЗАПИСАТЬ вывод хода, а не предлагаемое действие.

    Исключение проверяется отдельным узлом, потому что оно легко исчезает в обе
    стороны: подпись у канала вывода означала бы, что лента однажды покажет
    «Записать предложение» как ДЕЙСТВИЕ агента, а пропажа канала из
    ``AGENT_OUTPUT_COMMANDS`` вернула бы его в tool-блок и сделала бы подпись
    обязательной (K-6).
    """
    labels = object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_ACTIONS")
    assert AGENT_OUTPUT_COMMANDS, "канал вывода агента объявлен пустым — K-6 исчез"
    assert not (labels & AGENT_OUTPUT_COMMANDS), (
        f"канал вывода агента получил подпись предлагаемого действия: "
        f"{sorted(labels & AGENT_OUTPUT_COMMANDS)}. Это способ записать вывод хода, "
        f"а не ход по домену"
    )
    assert not (registry_commands() & AGENT_OUTPUT_COMMANDS), (
        "канал вывода вернулся в tool-блок — проверьте model_facing_commands()"
    )


@needs_frontend
def test_the_blocker_dictionaries_of_ui_and_database_agree() -> None:
    """Ключи ``AGENT_BLOCKERS`` равны перечню ``CHECK`` ДЕЙСТВУЮЩЕЙ ревизии.

    «Действующей», а не «первой»: ``0014`` объявила словарь восемью ключами,
    ``0015`` заменила ограничение девятью. Имя прочитанного файла печатается в
    отказе — иначе «разошлись» и «прочитали не ту ревизию» выглядят одинаково.
    """
    ui = object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_BLOCKERS")
    source, db = acting_blocker_declaration()
    assert ui == db, (
        f"словари причин остановки разошлись: только в интерфейсе {sorted(ui - db)}, "
        f"только в базе {sorted(db - ui)} (прочитано из {source.name}). {FIX_BLOCKERS}"
    )


@needs_frontend
def test_cooldown_is_in_both_dictionaries() -> None:
    """Шестой бюджет проверяется ИМЕНЕМ, потому что терялся молча.

    ``cooldown`` назван ``REQUIREMENTS.md``, ``PROJECT.md`` и ``ARCHITECTURE.md``,
    но выпал из ``CONTEXT``, из критерия 3 роадмапа и из первой редакции всех
    шестнадцати планов — при том что пять планов заявляли AGENT-09 закрытым.
    Узел равенства выше покраснел бы и на этой пропаже, но НЕ назвал бы её:
    «разошлись на одном ключе» и «потерян шестой бюджет хода» — разные сообщения,
    и второе останавливает повтор истории.

    Строки ленты cooldown-ход не порождает (решение ``05-07``), и ключ нужен
    именно поэтому: исход существует, а видно его только в журнале.
    """
    ui = object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_BLOCKERS")
    source, db = acting_blocker_declaration()
    assert "cooldown" in db, (
        f"ключ cooldown исчез из CHECK действующей ревизии ({source.name}) — "
        f"шестой бюджет нечем записать"
    )
    assert "cooldown" in ui, (
        "ключ cooldown исчез из AGENT_BLOCKERS — исход шестого бюджета (AGENT-09) "
        "станет неизвестным ключом, и строка причины пропадёт молча"
    )


def test_the_parser_is_not_blind() -> None:
    """Канарейка: парсер обязан отличать «словарь пуст» от «объявление не найдено».

    Без неё зелёный гейт неотличим от гейта, промахнувшегося мимо переименованной
    константы: пустое множество ключей вычитается из чего угодно без остатка
    ровно в одну сторону, а вторая проверка (лишние ключи) становится
    тавтологией. Тот же отказ уже наблюдался у гейта внешних доменов в ``01-01``.
    """
    probe = "\n".join(
        [
            "/** 'client.hidden_by_comment': 'подпись из пояснения' */",
            "export const AGENT_ACTIONS: Readonly<Record<string, string>> = {",
            "  'client.add_note': 'Записать заметку',",
            "  // 'client.commented_out': 'выключенная подпись',",
            "  'email.send': 'Отправить письмо',",
            "}",
            "",
            "export const OTHER: Readonly<Record<string, string>> = {",
            "  'not.mine': 'чужой словарь',",
            "}",
        ]
    )
    assert object_keys(probe, "AGENT_ACTIONS") == {"client.add_note", "email.send"}
    assert object_keys(probe, "AGENT_RENAMED") == frozenset()

    # Незакавыченный ключ читается тем же парсером: `REVERT_FIELD_LABELS`
    # объявлен именно так, и парсер, знающий половину синтаксиса, отдал бы по
    # нему пустой словарь — то есть выключил бы сверку подписей полей молча.
    bare = "\n".join(
        [
            "export const REVERT_FIELD_LABELS: Readonly<Record<string, string>> = {",
            "  inn: 'ИНН',",
            "  legal_name: 'Название юридического лица',",
            "}",
        ]
    )
    assert object_pairs(bare, "REVERT_FIELD_LABELS") == {
        "inn": "ИНН",
        "legal_name": "Название юридического лица",
    }


@needs_frontend
def test_field_labels_of_the_revert_diff_and_of_a_proposal_agree() -> None:
    """Одно поле — одна русская подпись, в диффе отката и в аргументе предложения.

    **Словари РАЗНЫЕ по роли, и это причина сверять пересечение, а не равенство.**
    ``REVERT_FIELD_LABELS`` перечисляет всё, что может оказаться в аудите, включая
    ``archived_at``, которого агент не предлагает никогда; ``ARG_LABELS``
    перечисляет аргументы предлагаемых команд, включая ``reason`` и
    ``interaction_id``, которых в диффе отката не бывает. Требовать равенства
    значило бы заставить каждый словарь нести чужие ключи.

    **Почему сверка вообще нужна.** Подпись аргумента едет в БЕССРОЧНУЮ ленту с
    сервера (``AgentArg``: «подпись приезжает готовой, а не собирается на
    клиенте»), а подпись колонки в диффе отката живёт на клиенте. Два места, один
    предмет: если ``inn`` однажды станет «ИНН организации» в одном из них,
    человек увидит два имени одного поля в одной и той же ленте — и решит, что
    это два разных поля. Гейт заведён здесь по адресу из ``deferred-items.md``
    (вход плана ``05-07``): рядом со словарями интерфейса, а не третьим местом,
    где живёт правило о подписях.
    """
    ui = object_pairs(COPY_TS.read_text(encoding="utf-8"), "REVERT_FIELD_LABELS")
    assert ui, "REVERT_FIELD_LABELS прочитан пустым — проверьте имя константы в copy.ts"
    shared = sorted(set(ui) & set(ARG_LABELS))
    assert len(shared) >= 5, (
        f"пересечение словарей подозрительно мало ({shared}) — вероятно, один из них "
        f"переименовали, и сверка перестала что-либо утверждать"
    )
    disagreed = {key: (ARG_LABELS[key], ui[key]) for key in shared if ARG_LABELS[key] != ui[key]}
    assert not disagreed, (
        f"одно поле названо по-разному в предложении агента и в диффе отката: {disagreed}. "
        f"Человек увидит два имени одного поля в одной ленте и решит, что полей два"
    )


@needs_frontend
def test_the_gate_reads_a_non_empty_registry_and_a_non_empty_dictionary() -> None:
    """Гейт, направленный в пустоту, зелен по той же причине, что выключенный."""
    assert len(registry_commands()) >= 5, "реестр отдал подозрительно мало agent-команд"
    assert len(object_keys(COPY_TS.read_text(encoding="utf-8"), "AGENT_ACTIONS")) >= 5, (
        "словарь подписей прочитан пустым — проверьте имя константы в copy.ts"
    )
